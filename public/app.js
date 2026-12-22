// Chess Coach front end. Flow: landing → summary (pick what to work on) → desk (board + coach).
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
async function api(path, body) {
  const r = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || data.message || `Request failed (${r.status})`);
  return data;
}
const GLYPH = { blunder: '??', mistake: '?', inaccuracy: '?!' };
const SAN_RE = /\b(?:O-O-O|O-O|[KQRBN][a-h]?[1-8]?x?[a-h][1-8]|[a-h]x[a-h][1-8](?:=[QRBN])?|[a-h][1-8](?:=[QRBN])?)[+#]?/g;
const clockText = s => s == null ? '–' : s >= 3600 ? `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}:${String(Math.floor(s % 60)).padStart(2, '0')}`
  : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const winPct = cp => 50 + 50 * (2 / (1 + Math.exp(-0.00368208 * Math.max(-1500, Math.min(1500, cp)))) - 1);

const S = {
  site: null, user: null, data: null, games: {}, gid: null, ply: 0, flip: false,
  focus: [], moments: [], mi: -1, tab: 'coach', drills: [], di: 0, variation: null, explain: {}, ex: null, lastPly: 0,
};
const board = new Board($('#board'), { interactive: true, onMove: uci => S.tab === 'drill' ? (S.sess?.step === 'check' ? checkMove(uci) : trainMove(uci)) : S.tab === 'explore' ? exMove(uci) : null });
const evalbar = new EvalBar($('#evalbar'));

function show(view) {
  ['landing', 'summary', 'app'].forEach(v => { $('#' + v).hidden = v !== view; });
  $('#bar-player').hidden = $('#bar-actions').hidden = view === 'landing';
  $('#to-summary').hidden = view !== 'app';
  window.scrollTo({ top: 0 });
}

// ================================================================ landing
const demo = new Board($('#demo-board'), { draw: false });
(async function demoLoop() {
  let plies;
  try { plies = await api('/api/demo'); } catch { return; }
  let i = 0;
  demo.set({ fen: plies[0].fen, animate: false });
  setInterval(() => {
    if ($('#landing').hidden) return;
    i = i >= plies.length - 1 ? 0 : i + 1;
    demo.set({ fen: plies[i].fen, lastMove: plies[i].uci, animate: i > 0 });
  }, 1300);
})();

$('#goal-chips').addEventListener('click', e => { const c = e.target.closest('.chip'); if (c) $('#goal').value = c.textContent; });
$('#start').addEventListener('submit', e => {
  e.preventDefault();
  start({ site: $('input[name=site]:checked').value, username: $('#username').value.trim(), goal: $('#goal').value.trim(), count: +$('#count').value });
});

async function start(opts) {
  if (!opts.username) return;
  show('landing'); $('#username').value = opts.username;
  const prog = $('#progress');
  prog.hidden = false; prog.classList.remove('error'); $('#go').disabled = true;
  try {
    const { job } = await api('/api/start', opts);
    for (;;) {
      const j = await api('/api/job?id=' + job);
      if (j.stage === 'error') throw new Error(j.message);
      const pct = j.stage === 'fetch' ? 4 : j.stage === 'analyse' ? 4 + 84 * (j.fraction || 0) : j.stage === 'done' ? 100 : 92;
      $('#progress-fill').style.width = pct + '%';
      $('#progress-text').textContent = { queued: 'Starting', fetch: 'Downloading games',
        analyse: j.total ? `Stockfish: game ${Math.min(j.done + 1, j.total)} of ${j.total}` : 'Already analysed',
        plan: 'Coach is writing your plan', checkin: 'Checking your progress', done: 'Ready' }[j.stage] || j.message;
      if (j.stage === 'done') break;
      await new Promise(r => setTimeout(r, 700));
    }
    prog.hidden = true;
    await openPlayer(opts.site, opts.username);
  } catch (err) {
    prog.classList.add('error'); $('#progress-text').textContent = err.message;
  } finally { $('#go').disabled = false; }
}
$('#refresh').onclick = () => start({ site: S.site, username: S.user, goal: '', count: +$('#count').value });
$('#to-summary').onclick = () => showSummary();

// ================================================================ open a player → summary
async function openPlayer(site, user, tab = 'drill') {
  const data = await api(`/api/player?site=${site}&user=${encodeURIComponent(user)}`);
  if (!data.profile) {
    $('#username').value = user; $('#progress').hidden = false; $('#progress-text').textContent = `Press Analyse to read ${user}'s games.`;
    return;
  }
  Object.assign(S, { site, user, data, explain: {}, games: {}, gid: null, L: null, T: null, event: null });
  history.replaceState(null, '', `?site=${site}&user=${encodeURIComponent(user)}`);
  $('#bar-who').innerHTML = `${esc(data.username)}<span class="rating">${data.profile.rating_now ?? ''}</span>`;
  $('#bar-goal').textContent = data.goal || 'Set a goal';
  renderPlanDialog(); renderTables(); renderChat();
  await enterDesk(null, tab);
}

async function loadPool() { S.pool = await api('/api/puzzles/themes').catch(() => ({})); }
function showSummary() {
  if (!S.pool) loadPool().then(() => { if (!$('#summary').hidden) showSummary(); });
  const { data } = S, p = data.profile, plan = data.plan || {};
  show('summary');
  $('#sum-headline').textContent = plan.headline || 'Here is what your games say.';
  const r = p.results, conv = p.conversion.winning_games ? `${p.conversion.converted}/${p.conversion.winning_games}` : '–';
  $('#stats').innerHTML = [[`${r.win}–${r.draw}–${r.loss}`, `last ${p.games} games`], [`${p.accuracy ?? '–'}%`, 'accuracy'],
    [p.blunders_per_game, 'blunders / game'], [conv, 'won when winning']]
    .map(([b, s]) => `<div class="stat"><b>${esc(b)}</b><span>${esc(s)}</span></div>`).join('');
  renderLevel(p.level);

  const picks = new Set((plan.focus || []).map(f => f.tag));
  const chosen = S.focus.length ? new Set(S.focus) : picks;
  const pats = [...p.patterns.filter(x => x.kind === 'cause'), ...p.patterns.filter(x => x.kind === 'context')];
  const max = Math.max(1, ...pats.map(x => x.cost));
  $('#cards').innerHTML = pats.map(x => `
    <button class="card ${x.kind === 'context' ? 'ctx' : ''}" type="button" data-tag="${x.tag}" aria-pressed="${chosen.has(x.tag)}">
      ${picks.has(x.tag) ? '<span class="pick">Coach’s pick</span>' : ''}<span class="tick" aria-hidden="true"></span>
      <div class="mini" data-mini="${x.tag}"></div>
      <span class="nm">${esc(x.name)}</span>
      <span class="meta">${x.count}×${peerNote(x.vs_peers)}${S.pool?.[x.tag] ? `<span class="pz" title="Puzzles on this from other games">+${S.pool[x.tag]}</span>` : ''}<span class="meter"><i style="width:${(100 * x.cost / max).toFixed(0)}%"></i></span></span>
    </button>`).join('');
  const used = new Set();
  for (const x of pats) {   // mini board: the worst example of each pattern not already shown on another card
    const exs = x.examples.filter(e => data.moments.some(mm => mm.game_id === e.game_id && mm.ply === e.ply));
    const ex = exs.find(e => !used.has(e.game_id + e.ply)) || exs[0];
    if (ex) used.add(ex.game_id + ex.ply);
    const m = ex && data.moments.find(mm => mm.game_id === ex.game_id && mm.ply === ex.ply);
    const el = $(`[data-mini="${x.tag}"]`);
    if (!m) { el.classList.add('none'); continue; }
    el.setAttribute("aria-hidden", "true");
    new Board(el, { coords: false, draw: false }).set({ fen: m.fen, flip: m.color === 'black', animate: false,
      arrows: [{ from: m.played_uci.slice(0, 2), to: m.played_uci.slice(2, 4), kind: 'played' }] });
  }
  updateSumCount();
}
// where they are on the ladder, and how each skill compares with players at their rating
const STAGES = ['Safety first', 'Blunder-check', 'Tactical vision', 'Calculation', 'Strategy', 'Precision'];
function renderLevel(lv) {
  if (!lv) { $('#ladder').innerHTML = $('#skills').innerHTML = ''; return; }
  const st = lv.stage, pe = lv.peers;
  $('#ladder').innerHTML = `
    <ol class="rungs" aria-label="Improvement stages">${STAGES.map((n, i) =>
      `<li class="${i + 1 < st.n ? 'past' : i + 1 === st.n ? 'now' : ''}" ${i + 1 === st.n ? 'aria-current="step"' : ''}><span>${esc(n)}</span></li>`).join('')}</ol>
    <p class="stage"><b>${esc(st.name)}.</b> ${esc(st.focus)}</p>`;
  const sk = lv.skills.filter(s => s.status);
  $('#skills').innerHTML = !pe ? '<p class="sk-none">Not enough analysed games near your rating to compare yet.</p>' : `
    <h2 class="pick-title">Against players rated ${pe.lo}–${pe.hi}</h2>
    <ul class="sk">${sk.map(s => `<li class="${s.status}" title="${esc(s.test)}"><span>${esc(s.name)}</span><b>${
      { behind: 'behind', level: 'level', ahead: 'ahead' }[s.status]}</b></li>`).join('')}</ul>`;
}
const peerNote = vs => vs == null ? '' : vs >= 1.2 ? `<span class="pv worse">${vs.toFixed(1)}× peers</span>`
  : vs <= .85 ? '<span class="pv better">below peers</span>' : '';

$('#cards').addEventListener('click', e => {
  const c = e.target.closest('.card'); if (!c) return;
  c.setAttribute('aria-pressed', c.getAttribute('aria-pressed') !== 'true');
  updateSumCount();
});
const selectedTags = () => $$('.card[aria-pressed=true]').map(c => c.dataset.tag);
function updateSumCount() {
  const tags = selectedTags();
  const n = S.data.moments.filter(m => m.tags.some(t => tags.includes(t))).length;
  $('#sum-count').textContent = tags.length ? `${n} positions` : '';
  $('#practise').disabled = !tags.length;
}
$('#practise').onclick = () => enterDesk(selectedTags());
$('#review-all').onclick = () => enterDesk(null, 'review');

// ================================================================ desk
// one guided place to learn: the coach picks the mode (fix mistakes → elevate your game) and when to move on
async function enterDesk(tags, tab = 'drill') {
  if (tags) {   // the summary picks become the leaks to fix; the coach's own picks mean "let the coach choose"
    const coachPicks = (S.data.plan?.focus || []).map(f => f.tag).sort().join();
    const mine = [...tags].sort().join();
    S.L = await api('/api/learn/focus', { site: S.site, user: S.user, tags: mine === coachPicks ? [] : tags }).catch(() => null);
  }
  S.focus = [];
  S.sess = { step: 'progress', done: [], checks: [], ci: 0, cst: null }; S.session = null; S.bcItems = null;
  api(`/api/blundercheck?site=${S.site}&user=${encodeURIComponent(S.user)}&n=5`).then(r => { S.bcItems = r.items; }).catch(() => { S.bcItems = []; });
  show('app');
  applyFocus(); sizeGraph();
  if (S.data.games[0]) await openGame(S.data.games[0].id, 0);
  S.T = null; S.drills = []; S.tab = null;
  setTab(tab);
  await loadDrills();
}
function applyFocus() {
  S.moments = S.focus.length ? S.data.moments.filter(m => m.tags.some(t => S.focus.includes(t))) : S.data.moments;
  S.mi = -1;
}
function renderFocusChips() { $('#focus-chips').innerHTML = ''; }
$('#focus-chips').addEventListener('click', e => {
  const c = e.target.closest('.fchip'); if (!c) return;
  S.focus = S.focus.filter(t => t !== c.dataset.tag);
  renderFocusChips(); applyFocus(); goMoment(0); loadDrills();
});

async function getGame(gid) {
  if (!S.games[gid]) S.games[gid] = await api('/api/game?id=' + encodeURIComponent(gid));
  return S.games[gid];
}
async function openGame(gid, ply) {
  const g = await getGame(gid);
  const changed = S.gid !== gid;
  S.gid = gid; S.flip = g.game.color === 'black';
  if (changed) { renderPlayers(); renderMoveList(); drawGraph(); markGameRow(); }
  showPly(ply, { animate: !changed });
}
const cur = () => S.games[S.gid];
const mistakeAt = ply => cur()?.analysis.mistakes.find(m => m.ply === ply);

function showPly(ply, { animate = true } = {}) {
  const g = cur(); if (!g) return;
  ply = Math.max(0, Math.min(g.plies.length - 1, ply));
  const step = Math.abs(ply - S.ply) === 1;
  S.ply = ply; S.variation = null;
  if (S.tab === 'drill' || S.tab === 'explore') return;
  if (S.tab === 'review') {
    const v = reviewShow(ply);
    board.set({ fen: v.fen, flip: S.flip, lastMove: g.plies[ply].uci, arrows: v.arrows, badge: v.badge, animate: animate && step });
    evalbar.set((S.rv?.gid === S.gid ? S.rv.review.curve : g.analysis.curve)[ply] ?? 50, S.flip);
    updateClocks(); updateGraphCursor(); updateMoveList(); updateNav(); renderReviewMove(v.m);
    return;
  }
  const m = mistakeAt(ply);
  const arrows = m ? [{ from: m.played_uci.slice(0, 2), to: m.played_uci.slice(2, 4), kind: 'played' },
    ...(m.best_uci ? [{ from: m.best_uci.slice(0, 2), to: m.best_uci.slice(2, 4), kind: 'best' }] : [])] : [];
  const p = g.plies[ply];
  board.inCheck = /[+#]$/.test(p.san || '');
  board.set({ fen: p.fen, flip: S.flip, lastMove: p.uci, arrows, animate: animate && step });
  evalbar.set(g.analysis.curve[ply] ?? 50, S.flip);
  updateClocks(); updateGraphCursor(); updateMoveList(); updateNav();
  const idx = m ? S.moments.findIndex(x => x.game_id === S.gid && x.ply === ply) : -1;
  if (idx >= 0) S.mi = idx;
  renderCoach(m);
}

function updateNav() {
  const g = cur(), n = g.plies.length - 1, p = g.plies[S.ply];
  $('#nav-pos').textContent = S.ply === 0 ? 'Start' : `${Math.ceil(S.ply / 2)}${S.ply % 2 ? '.' : '…'} ${p.san}`;
  $('#first').disabled = $('#back').disabled = S.ply === 0;
  $('#last').disabled = $('#fwd').disabled = S.ply === n;
}
$('#first').onclick = () => S.tab === 'explore' ? exTo(0) : showPly(0);
$('#back').onclick = () => S.tab === 'explore' ? exTo(S.ex.hist.length - 2) : S.variation ? exitVariation() : showPly(S.ply - 1);
$('#fwd').onclick = () => { if (S.variation) stepVariation(1); else if (S.tab !== 'explore') showPly(S.ply + 1); };
$('#last').onclick = () => { if (S.tab !== 'explore') showPly(1e9); };
$('#flip').onclick = () => {
  S.flip = !S.flip;
  if (S.tab === 'explore') { S.ex.flip = S.flip; board.set({ fen: board.fen, flip: S.flip, lastMove: board.lastMove, legal: board.legal, animate: false, keepDrawn: true }); return; }
  if (S.tab === 'drill') return;
  renderPlayers(); showPly(S.ply, { animate: false }); drawGraph();
};
$('#pen').onclick = () => { const on = !board.pen; board.setPen(on); $('#pen').setAttribute('aria-pressed', on); };
$('#explore-here').onclick = () => { if (S.tab === 'explore') return; rememberPly(); setTab('explore'); };
document.addEventListener('keydown', e => {
  if (e.target.closest('input, textarea, select, dialog') || $('#app').hidden || S.tab === 'drill') return;
  const k = { ArrowLeft: '#back', ArrowRight: '#fwd' }[e.key];
  if (k) { e.preventDefault(); $(k).click(); }
  if (S.tab === 'coach' && e.key === 'ArrowUp') { e.preventDefault(); goMoment(S.mi - 1); }
  if (S.tab === 'coach' && e.key === 'ArrowDown') { e.preventDefault(); goMoment(S.mi + 1); }
});

function renderPlayers() {
  const g = cur().game, imported = String(g.id).startsWith('import:');
  const you = !imported || (g.me || '').toLowerCase() === S.data.username.toLowerCase();
  const mine = { name: imported ? g.me : S.data.username, elo: g.my_rating, color: g.color, you };
  const theirs = { name: g.opponent, elo: g.opp_rating, color: g.color === 'white' ? 'black' : 'white' };
  const [bot, top] = mine.color === (S.flip ? 'black' : 'white') ? [mine, theirs] : [theirs, mine];
  const strip = p => `<span class="av ${p.color[0]}">${esc(p.name[0]?.toUpperCase())}</span>
    <span class="name">${esc(p.name)}</span><span class="elo">${p.elo ?? ''}</span>${p.you ? '<span class="you">you</span>' : ''}
    <span class="clock" data-color="${p.color}">–</span>`;
  $('#p-top').innerHTML = strip(top); $('#p-bottom').innerHTML = strip(bot);
}
function updateClocks() {
  const g = cur(), left = { white: null, black: null };
  for (let i = 1; i <= S.ply; i++) if (g.plies[i].clock != null) left[i % 2 ? 'white' : 'black'] = g.plies[i].clock;
  const tc = /^(\d+)/.exec(g.game.time_control || ''), base = tc && !String(g.game.time_control).includes('/') ? +tc[1] : null;
  const toMove = S.ply % 2 ? 'black' : 'white';
  $$('.clock').forEach(el => {
    const c = el.dataset.color, v = left[c];
    el.textContent = clockText(v ?? base);
    el.classList.toggle('active', c === toMove);
    el.classList.toggle('low', v != null && v < 20);
  });
}

function sizeGraph() { $('.graph-wrap').style.setProperty('--gw', Math.max(240, $('#board').getBoundingClientRect().width - 36) + 'px'); }
window.addEventListener('resize', sizeGraph);
function drawGraph() {
  const g = cur(); if (!g) return;
  const c = g.analysis.curve, n = c.length - 1 || 1, pov = v => g.game.color === 'white' ? v : 100 - v;
  const X = i => i / n * 1000, Y = v => 6 + (100 - pov(v)) * 1.08;
  const pts = c.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(' ');
  const marks = g.analysis.mistakes.map(m => {
    const i = Math.min(n, m.ply + 1);
    return `<circle cx="${X(i)}" cy="${Y(c[i])}" r="7" class="gm" data-ply="${m.ply}" fill="var(--${m.severity === 'inaccuracy' ? 'inacc' : m.severity})" stroke="var(--surface)" stroke-width="2.5"><title>${m.move_no}. ${esc(m.played)}${GLYPH[m.severity]}</title></circle>`;
  }).join('');
  $('#graph').innerHTML = `
    <line x1="0" x2="1000" y1="60" y2="60" stroke="var(--raised)" stroke-width="1" vector-effect="non-scaling-stroke"/>
    <polygon points="0,114 ${pts} 1000,114" fill="#eeeae0" fill-opacity=".07"/>
    <polyline points="${pts}" fill="none" stroke="#eeeae0" stroke-width="2" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>
    <line id="gcur" y1="0" y2="120" stroke="var(--accent)" stroke-width="2" vector-effect="non-scaling-stroke"/>${marks}`;
}
function updateGraphCursor() { const x = S.ply / (cur().plies.length - 1 || 1) * 1000; $('#gcur')?.setAttribute('x1', x); $('#gcur')?.setAttribute('x2', x); }
$('#graph').addEventListener('click', e => {
  if (S.tab === 'explore' || S.tab === 'drill') setTab('review');
  const dot = e.target.closest('.gm'); if (dot) return showPly(+dot.dataset.ply);
  const r = e.currentTarget.getBoundingClientRect();
  showPly(Math.round((e.clientX - r.left) / r.width * (cur().plies.length - 1)));
});

function renderMoveList() {
  const g = cur(), mm = {}, rv = S.rv?.gid === S.gid ? S.rv.review : null;
  if (rv) rv.moves.forEach(m => { if (NOTABLE.has(m.cls)) mm[m.ply] = m.cls; });
  else g.analysis.mistakes.forEach(m => { mm[m.ply + 1] = m.severity; });
  const mark = c => rv ? `<span class="rv-ic c-${c}">${CLS[c][0]}</span>` : `<span class="glyph g-${c}">${GLYPH[c]}</span>`;
  let html = '';
  for (let i = 1; i < g.plies.length; i += 2) {
    const cell = j => j < g.plies.length ? `<button class="ply" data-ply="${j}">${esc(g.plies[j].san)}${mm[j] ? mark(mm[j]) : ''}</button>` : '<span></span>';
    html += `<li><span class="no">${(i + 1) / 2}.</span>${cell(i)}${cell(i + 1)}</li>`;
  }
  $('#movelist').innerHTML = html;
}
function updateMoveList() {
  $$('.ply').forEach(b => b.classList.toggle('cur', +b.dataset.ply === S.ply));
  const c = $('.ply.cur'), box = $('#movelist');   // scroll only the list, never the page or panel
  if (c && S.tab === 'review') { const t = c.offsetTop; if (t < box.scrollTop || t > box.scrollTop + box.clientHeight - 30) box.scrollTop = t - box.clientHeight / 2; }
}
$('#movelist').addEventListener('click', e => { const b = e.target.closest('.ply'); if (b) showPly(+b.dataset.ply); });

// ================================================================ coach tab
async function goMoment(i) {
  if (!S.moments.length) { renderCoach(null); return; }
  i = Math.max(0, Math.min(S.moments.length - 1, i));
  S.mi = i;
  if (S.tab !== 'coach') setTab('coach');
  const m = S.moments[i];
  await openGame(m.game_id, m.ply);
}
$('#m-prev').onclick = () => goMoment(S.mi - 1);
$('#m-next').onclick = () => goMoment(S.mi + 1);

function renderCoach(m) {
  const inList = m && S.moments[S.mi]?.game_id === S.gid && S.moments[S.mi]?.ply === S.ply;
  $('#m-count').textContent = S.moments.length ? `${inList ? S.mi + 1 : '–'} / ${S.moments.length}` : '';
  $('#m-prev').disabled = S.mi <= 0; $('#m-next').disabled = S.mi >= S.moments.length - 1;
  const body = $('#coach-body');
  if (!m) {
    const list = cur()?.analysis.mistakes.filter(x => x.loss >= 10) || [];
    body.innerHTML = list.length ? `<div class="line-moves">${list.map(x =>
      `<button class="lm" data-jump="${x.ply}"><span class="n">${x.move_no}${x.color === 'white' ? '.' : '…'}</span>${esc(x.played)}<span class="glyph g-${x.severity}">${GLYPH[x.severity]}</span></button>`).join('')}</div>` : '<p class="empty">Clean game.</p>';
    return;
  }
  const dot = m.color === 'white' ? '.' : '…', lost = Math.round(m.win_before - m.win_after);
  body.innerHTML = `
    <div class="mv-head"><span class="mv-big">${m.move_no}${dot}${esc(m.played)}<span class="glyph g-${m.severity}">${GLYPH[m.severity]}</span></span></div>
    <div class="swing" title="Your winning chances"><span>${Math.round(m.win_before)}%</span>
      <span class="swing-bar"><i class="now" style="width:${m.win_after}%"></i><i class="lost" style="left:${m.win_after}%;width:${lost}%"></i></span>
      <span>${Math.round(m.win_after)}%</span></div>
    <div class="coach-say" id="say"><p class="thinking">Thinking</p></div>
    ${lineBlock('Best', m.best_line, 'best', m.move_no, m.color === 'white')}
    ${lineBlock('Punished by', m.refutation, 'ref', m.color === 'white' ? m.move_no : m.move_no + 1, m.color !== 'white')}`;
  loadExplanation(m);
}

function lineBlock(title, sans, kind, startNo, whiteFirst) {
  if (!sans?.length) return '';
  let no = startNo, white = whiteFirst;
  const chips = sans.map((s, k) => {
    const label = white ? `<span class="n">${no}.</span>` : (k === 0 ? `<span class="n">${no}…</span>` : '');
    if (!white) no++;
    white = !white;
    return `<button class="lm" data-line="${kind}" data-k="${k}">${label}${esc(s)}</button>`;
  }).join('');
  return `<div class="line"><h4 class="lh ${kind}">${title}</h4><div class="line-moves">${chips}</div></div>`;
}

async function loadExplanation(m) {
  const key = m.game_id + ':' + m.ply;
  try {
    const x = S.explain[key] || (S.explain[key] = await api('/api/explain', { site: S.site, user: S.user, game_id: m.game_id, ply: m.ply }));
    if (S.gid !== m.game_id || S.ply !== m.ply || S.variation || S.tab !== 'coach') return;
    $('#say').innerHTML = `<p>${linkMoves(x.what_happened, m)} ${linkMoves(x.better, m)}</p><div class="lesson">${linkMoves(x.lesson, m)}</div>`;
  } catch (err) { $('#say').innerHTML = `<p class="empty">${esc(err.message)}</p>`; }
}

function linkMoves(text, m) {
  return esc(text).replace(SAN_RE, san => {
    const bare = san.replace(/[+#]$/, '');
    const find = (sans, ucis, kind) => { const k = (sans || []).findIndex(x => x.replace(/[+#]$/, '') === bare); return k >= 0 ? { uci: ucis[k], kind, k } : null; };
    const hit = (bare === m.played.replace(/[+#]$/, '') && { uci: m.played_uci, kind: 'played' })
      || find(m.best_line, m.best_line_uci, 'best') || find(m.refutation, m.refutation_uci, 'ref');
    if (!hit?.uci) return san;
    return `<span class="mvref" tabindex="0" data-uci="${hit.uci}" data-kind="${hit.kind}"${hit.k != null ? ` data-k="${hit.k}"` : ''}>${san}</span>`;
  });
}

const panel = $('.panel');
panel.addEventListener('mouseover', e => {
  const r = e.target.closest('.mvref'); if (!r) return;
  const u = r.dataset.uci;
  board.showHover([{ from: u.slice(0, 2), to: u.slice(2, 4), kind: r.dataset.kind === 'played' ? 'played' : 'hint' }]);
});
panel.addEventListener('mouseout', e => { if (e.target.closest('.mvref, [data-ex], [data-plan]')) board.showHover(S.tab === 'explore' ? exBestHover() : []); });
panel.addEventListener('focusin', e => { const r = e.target.closest('.mvref'); if (r) r.dispatchEvent(new MouseEvent('mouseover', { bubbles: true })); });
panel.addEventListener('focusout', e => { if (e.target.closest('.mvref')) board.showHover([]); });
panel.addEventListener('click', e => {
  const jump = e.target.closest('[data-jump]'); if (jump) return showPly(+jump.dataset.jump);
  const lm = e.target.closest('[data-line]'); if (lm) return playVariation(lm.dataset.line, +lm.dataset.k);
  const ref = e.target.closest('.mvref[data-k]'); if (ref) return playVariation(ref.dataset.kind, +ref.dataset.k);
});

function playVariation(kind, k) {
  const m = mistakeAt(S.ply) || S.variation?.m; if (!m) return;
  const fens = kind === 'best' ? m.best_line_fens : m.refutation_fens, ucis = kind === 'best' ? m.best_line_uci : m.refutation_uci;
  if (!fens?.[k]) return;
  const prev = k === 0 ? (kind === 'best' ? m.fen : m.after_fen) : fens[k - 1];
  board.set({ fen: prev, flip: S.flip, lastMove: k === 0 && kind === 'ref' ? m.played_uci : ucis[k - 1], animate: false });
  board.set({ fen: fens[k], flip: S.flip, lastMove: ucis[k], animate: true });
  S.variation = { kind, k, m };
  $$('.lm[data-line]').forEach(b => b.classList.toggle('on', b.dataset.line === kind && +b.dataset.k <= k));
  $('#nav-pos').textContent = kind === 'best' ? 'Best line' : 'Punishment';
}
function stepVariation(d) {
  const v = S.variation, len = (v.kind === 'best' ? v.m.best_line_fens : v.m.refutation_fens).length;
  if (v.k + d < len) playVariation(v.kind, v.k + d);
}
function exitVariation() {
  const v = S.variation;
  if (v.k > 0) return playVariation(v.kind, v.k - 1);
  S.variation = null; const ply = v.m.ply; S.ply = -5; showPly(ply, { animate: false });
}

// ================================================================ tabs
function rememberPly() { if (S.tab !== 'drill' && S.tab !== 'explore' && S.ply >= 0) S.lastPly = S.ply; }
function setTab(t) {
  const was = S.tab;
  if (was === t) return;
  S.prevTab = was;
  S.tab = t;
  $('#desk').classList.toggle('drilling', t === 'drill');
  $('#desk').classList.toggle('exploring', t === 'explore');
  $$('.tab').forEach(b => b.setAttribute('aria-selected', b.dataset.tab === t));
  $('.panel').classList.toggle('quiet', !['coach', 'drill'].includes(t));
  ['coach', 'drill', 'review', 'explore', 'talk'].forEach(x => { $('#pane-' + x).hidden = x !== t; });
  if (t === 'drill') showDrill();
  else if (t === 'explore') startExplore();
  else if (t === 'review') enterReview();
  else if (t === 'coach' && (was === 'drill' || was === 'explore' || was === 'review')) { board.showHover([]); S.ply = -5; showPly(S.lastPly, { animate: false }); }
  if (t === 'talk') $('#thread').scrollTop = 1e9;
}
$('.tabs').addEventListener('click', e => { const b = e.target.closest('.tab'); if (b) { rememberPly(); setTab(b.dataset.tab); } });

// ================================================================ explore: free play + Stockfish lines
function startExplore() {
  S.ex = { hist: [{ fen: board.fen, san: null, uci: board.lastMove }], flip: board.flip, req: 0, lines: [] };
  exShow(true);
}
const exBestHover = () => { const u = S.ex?.lines?.[0]?.uci[0]; return u ? [{ from: u.slice(0, 2), to: u.slice(2, 4), kind: 'best' }] : []; };
async function exShow(first = false) {
  const h = S.ex.hist.at(-1), req = ++S.ex.req;
  $('#ex-eval').textContent = '…'; $('#ex-depth').textContent = '';
  $('#ex-lines').innerHTML = '<li class="empty thinking">Stockfish</li>';
  $('#ex-plan').innerHTML = '';
  board.showHover([]);
  renderTrail();
  $('#nav-pos').textContent = S.ex.hist.length > 1 ? `Explore: ${S.ex.hist.length - 1} move${S.ex.hist.length > 2 ? 's' : ''} in` : 'Explore';
  try {
    const r = await api('/api/explore', { fen: h.fen });
    if (req !== S.ex.req || S.tab !== 'explore') return;
    board.set({ fen: r.fen, flip: S.ex.flip, lastMove: h.uci, legal: r.legal, animate: false, keepDrawn: first });
    if (r.over) { $('#ex-eval').textContent = r.result; $('#ex-lines').innerHTML = ''; return; }
    const top = r.lines[0];
    $('#ex-eval').textContent = top.score;
    $('#ex-depth').textContent = 'Stockfish, depth 16';
    evalbar.set(top.mate != null ? (top.mate > 0 ? 100 : 0) : winPct(top.cp), S.ex.flip, top.score.replace('+', ''));
    $('#ex-lines').innerHTML = r.lines.map((l, i) => {
      let no = +r.fen.split(' ')[5], w = r.turn === 'w';
      const moves = l.san.map((s, k) => {
        const n = w ? `<span class="n">${no}.</span>` : k === 0 ? `<span class="n">${no}…</span>` : '';
        if (!w) no++; w = !w;
        return `<button class="lm" data-ex="${i}" data-k="${k}">${n}${esc(s)}</button>`;
      }).join('');
      const fav = l.mate != null ? l.mate > 0 : l.cp >= 0;
      return `<li><span class="ex-score ${fav ? 'w' : 'b'}">${esc(l.score)}</span><span class="ex-moves">${moves}</span></li>`;
    }).join('');
    S.ex.lines = r.lines;
    S.ex.plan = r.plan;
    renderPlan(r.plan);
    board.showHover(exBestHover());
  } catch (err) { $('#ex-lines').innerHTML = `<li class="empty">${esc(err.message)}</li>`; }
}
// the plan: Stockfish's top line, named in a coach's words (coach/plan.py). Each idea shows the engine's move.
function renderPlan(p) {
  const el = $('#ex-plan');
  if (!p || (!p.ideas.length && !p.stance)) { el.innerHTML = ''; return; }
  const side = p.side === 'white' ? 'White' : 'Black';
  el.innerHTML = `<h3 class="plan-h">${side}'s plan</h3>` +
    p.ideas.map((x, i) => `<p class="plan-i"><button class="lm" type="button" data-plan="${i}">${esc(x.san)}</button>${esc(x.text)}</p>`).join('') +
    (p.stance ? `<p class="plan-s">${esc(p.stance)}</p>` : '');
}
function renderTrail() {
  $('#ex-trail').innerHTML = S.ex.hist.length > 1 ? `<button class="lm" data-trail="0">Start</button>` +
    S.ex.hist.slice(1).map((h, i) => `<button class="lm ${i + 2 === S.ex.hist.length ? 'on' : ''}" data-trail="${i + 1}">${esc(h.san)}</button>`).join('') : '';
}
async function exMove(uci) {
  try {
    const r = await api('/api/move', { fen: S.ex.hist.at(-1).fen, uci });
    S.ex.hist.push({ fen: r.fen, san: r.san, uci });
    board.inCheck = r.check;
    exShow();
  } catch { board.locked = false; }
}
function exTo(i) { if (!S.ex || i < 0) return; S.ex.hist = S.ex.hist.slice(0, i + 1); exShow(); }
$('#pane-explore').addEventListener('click', e => {
  const pl = e.target.closest('[data-plan]');
  if (pl) {   // walk the engine line up to the plan's move
    const l = S.ex.lines[0], k = S.ex.plan.ideas[+pl.dataset.plan].at;
    for (let j = 0; j <= k; j++) S.ex.hist.push({ fen: l.fens[j], san: l.san[j], uci: l.uci[j] });
    return exShow();
  }
  const b = e.target.closest('[data-ex]');
  if (b) {
    const l = S.ex.lines[+b.dataset.ex], k = +b.dataset.k;
    for (let j = 0; j <= k; j++) S.ex.hist.push({ fen: l.fens[j], san: l.san[j], uci: l.uci[j] });
    return exShow();
  }
  const t = e.target.closest('[data-trail]'); if (t) exTo(+t.dataset.trail);
});
$('#pane-explore').addEventListener('mouseover', e => {
  const pl = e.target.closest('[data-plan]');
  if (pl) { const u = S.ex.plan.ideas[+pl.dataset.plan].uci; return board.showHover([{ from: u.slice(0, 2), to: u.slice(2, 4), kind: 'best' }]); }
  const b = e.target.closest('[data-ex]'); if (!b) return;
  const u = S.ex.lines[+b.dataset.ex].uci[+b.dataset.k];
  board.showHover([{ from: u.slice(0, 2), to: u.slice(2, 4), kind: 'hint' }]);
});
$('#ex-back').onclick = () => setTab(S.prevTab && S.prevTab !== 'explore' ? S.prevTab : 'review');

// ================================================================ train: you make every move, the coach steps in as you struggle
// Help ladder per move: 1 wrong → bounce + shake · 2 → circle the piece + nudge · 3 → coach says why your move fails
// (their answer drawn in red) · 4 → coach plays the move. Struggled puzzles come back soon; next puzzle stays on that weakness.
const HINT = {
  missed_mate: 'Forced mate.', missed_fork: 'Find the fork.', missed_pin: 'Find the pin.', missed_free_piece: 'Something is loose.',
  missed_tactic: 'Win material.', hung_piece: 'Find a safe move.', allowed_fork: 'Avoid the fork.', allowed_mate: 'Stop the mate.',
  ignored_threat: 'What do they threaten?', positional: 'Find the better plan.', back_rank: 'Back rank.',
  allowed_tactic: 'They have a combination. Stop it.', missed_forcing: 'Find the forcing move.', development: 'Develop with purpose.',
  king_safety: 'Keep your king covered.', pawn_structure: 'Mind the pawns.', passive_piece: 'Improve a piece.', endgame_technique: 'Endgame: find the plan.',
};
const NUDGE = {
  missed_mate: 'Start with checks.', missed_fork: 'One piece can hit two things.', missed_pin: 'Something is stuck in front of a bigger piece.',
  missed_free_piece: 'Count attackers and defenders.', positional: 'Which piece is doing least? Improve it.', missed_tactic: 'Checks, captures, threats.', hung_piece: 'What are they attacking?',
  ignored_threat: 'Look at their last move.', allowed_fork: 'Which squares hit two of yours?', allowed_mate: 'Check every check they get.',
  allowed_tactic: 'Look at their checks and captures after your move, two moves deep.', missed_forcing: 'Try every check and capture.',
  development: 'Which piece is still at home?', king_safety: 'Which of your king’s guards is under pressure?',
  pawn_structure: 'Which pawn move leaves nothing weak?', passive_piece: 'Which piece has the fewest squares?', endgame_technique: 'King active, pawns moving.',
};
const arrow = (u, kind) => u ? { from: u.slice(0, 2), to: u.slice(2, 4), kind } : null;

async function loadDrills() {
  if (!S.L || !S.session) {   // /api/learn also carries today's session (progress, leak, habit)
    S.L = await api(`/api/learn?site=${S.site}&user=${encodeURIComponent(S.user)}`).catch(() => null);
    S.session = S.L?.session || null;
    if (S.tab === 'drill' && S.sess?.step === 'progress') showDrill();   // the session start needs no puzzles yet
  }
  const tags = S.L?.unit ? [S.L.unit.tag] : S.focus;
  S.drillsReady = api(`/api/drills?site=${S.site}&user=${encodeURIComponent(S.user)}&tags=${tags.join(',')}`);
  S.drills = await S.drillsReady;
  S.di = 0;
  renderLearnHead();
  if (S.tab === 'drill' && !S.T) showDrill();
}

// the learning path header: which mode and how close the coach is to moving you on. It never says what the
// next puzzle is about (that would give the answer away); a topic is named only once it's done.
function renderLearnHead() {
  const L = S.L, el = $('#learn-head'); if (!L || !L.unit || !S.sess) { el.innerHTML = ''; return; }
  const u = L.unit, n = S.session?.n || 6, step = S.sess.step;
  const marks = Array.from({ length: u.need }, (_, i) => {
    const r = (u.recent || [])[i];
    return `<i class="${r == null ? '' : r === 1 ? 'ok' : r > 0 ? 'mid' : 'no'}"></i>`;
  }).join('');
  const order = ['progress', 'puzzles', 'check', 'habit'], at = step === 'more' ? 1 : order.indexOf(step);
  const cls = i => i < at ? 'done' : i === at ? 'now' : '';
  const count = step === 'puzzles' ? ` <span>${Math.min(S.sess.done.length + 1, n)}/${n}</span>` : step === 'more' ? ` <span>${S.sess.done.length}</span>` : '';
  const ccount = step === 'check' && S.bcItems?.length ? ` <span>${S.sess.ci + 1}/${S.bcItems.length}</span>` : '';
  el.innerHTML = `
    <div class="lp-top">
      <ol class="ss-steps" aria-label="Today's session">
        <li class="${cls(0)}">Progress</li><li class="${cls(1)}">Puzzles${count}</li><li class="${cls(2)}">Blunder check${ccount}</li><li class="${cls(3)}">Habit</li>
      </ol>
      <span class="lp-marks" title="Your last ${u.need} puzzles on this. The coach moves you on at 75%.">${marks}</span>
    </div>
    ${S.event ? `<p class="lp-event pop">${esc(S.event.text)}</p>` : ''}
    ${!S.event && step === 'progress' && L.games_event ? L.games_event.map(e => `<p class="lp-event ${e.kind === 'back' ? 'bad' : ''}">${esc(e.text)}</p>`).join('') : ''}`;
}
$('#learn-head').addEventListener('click', e => { if (e.target.closest('[data-check-games]')) $('#refresh').click(); });

// ================================================================ today's session: progress → puzzles → habit
const ago = t => {
  const d = (Date.now() / 1000 - t) / 86400;
  return d < 1 ? 'earlier today' : d < 2 ? 'yesterday' : d < 7 ? new Date(t * 1000).toLocaleDateString(undefined, { weekday: 'long' }) : `${Math.round(d)} days ago`;
};
const signed = d => d ? ` <b class="${d > 0 ? 'up' : 'down'}">${d > 0 ? '+' : '−'}${Math.abs(d)}</b>` : '';
function sessionMoment() {   // their most recent game where this leak cost them
  const tag = S.session?.leak?.tag; if (!tag) return null;
  return (S.data.moments || []).filter(m => m.tags.includes(tag)).sort((a, b) => (b.end_time || 0) - (a.end_time || 0))[0] || null;
}
function renderSessionStart() {
  if (!S.session) { $('#drill-body').innerHTML = ''; return; }   // still loading: say nothing rather than something wrong
  const s = S.session, k = s.leak, m = sessionMoment();
  renderLearnHead();
  if (m) board.set({ fen: m.fen, flip: m.color === 'black', legal: [], lastMove: null, animate: false,
    arrows: [arrow(m.played_uci, 'played')] });
  const since = s.since && (s.since.rating != null || s.since.puzzle != null)
    ? `<p class="ss-since"><span>Since ${esc(ago(s.since.at))}</span>
        ${s.since.rating != null ? `<span>Rating <b>${s.since.rating}</b>${signed(s.since.rating_delta)}</span>` : ''}
        ${s.since.puzzle != null ? `<span>Puzzles <b>${s.since.puzzle}</b>${signed(s.since.puzzle_delta)}</span>` : ''}</p>` : '';
  if (!k) {
    $('#drill-body').innerHTML = `${since}<h2 class="ss-leak">Nothing left to fix right now.</h2>
      <p class="ss-fact">Play a few games, then press New games.</p>`;
    return;
  }
  const fact = k.mode === 'fix' && k.count
    ? `${k.count} times in your last ${k.games} games${k.worse ? ', more than players at your rating' : ''}.`
    : k.mode === 'elevate' ? (S.L?.unit?.lesson || '') : '';
  const play = s.play ? `<p class="ss-fact">${s.play.games} of ${s.play.need} games played with your habit.</p>` : '';
  const dot = m && (m.color === 'white' ? '.' : '…');
  const cap = m ? `<p class="ss-cap">You vs ${esc(m.opponent)}: <span class="mv">${m.move_no}${dot}${esc(m.played)}<span class="glyph g-${m.severity}">${GLYPH[m.severity]}</span></span></p>` : '';
  $('#drill-body').innerHTML = `${since}
    <h2 class="ss-leak">${esc(k.name)}</h2>
    ${fact ? `<p class="ss-fact">${esc(fact)}</p>` : ''}${play}${cap}
    <div class="t-actions"><button class="btn big" id="ss-go" type="button">Start puzzles</button>
      ${m ? '<button class="btn ghost" id="ss-review" type="button">Review that game</button>' : ''}</div>`;
}
function renderSessionEnd() {
  const s = S.session || {}, d = S.sess.done;
  renderLearnHead();
  const clean = d.filter(x => x === 1).length, helped = d.filter(x => x === .5).length, shown = d.filter(x => x === 0).length;
  const tally = [[clean, 'clean'], [helped, 'with help'], [shown, 'shown']].filter(([n]) => n).map(([n, w]) => `${n} ${w}`).join(', ');
  const cs = S.sess.checks, checks = cs.length ? `Blunder check: ${cs.filter(Boolean).length} of ${cs.length} right.` : '';
  const habit = s.habit;
  $('#drill-body').innerHTML = `
    <h2 class="ss-leak">Session done</h2>
    <p class="ss-fact">${tally ? 'Puzzles: ' + esc(tally) + '.' : ''}</p>${checks ? `<p class="ss-fact">${esc(checks)}</p>` : ''}
    ${habit ? `<p class="ss-lead">Take this into your next games:</p><p class="ss-habit">${esc(habit)}</p>` : ''}
    ${s.play ? `<p class="ss-fact">${s.play.games} of ${s.play.need} games played with it.</p>` : ''}
    <div class="t-actions">
      ${s.play ? '<button class="btn big" type="button" data-check-games>Check my new games</button>' : ''}
      <button class="btn ${s.play ? 'ghost' : 'big'}" id="ss-more" type="button">Keep practising</button>
      <button class="btn ghost" id="ss-last" type="button">Review your last game</button>
    </div>`;
}
$('#drill-body').addEventListener('click', async e => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.id === 'ss-go') { b.disabled = true; await S.drillsReady?.catch(() => {}); S.sess.step = 'puzzles'; renderLearnHead(); showDrill(); }
  else if (b.id === 'ss-more') { S.sess.step = 'more'; renderLearnHead(); showDrill(); }
  else if (b.dataset.checkGames != null) $('#refresh').click();
  else if (b.id === 'ss-review' || b.id === 'ss-last') {
    const m = b.id === 'ss-review' ? sessionMoment() : null, gid = m ? m.game_id : S.data.games[0]?.id;
    if (!gid) return;
    await openGame(gid, m ? m.ply : 0); S.lastPly = m ? m.ply : 0;
    setTab('review');
  }
});

// ================================================================ blunder check: your own move, safe or blunder?
// Built from your games (coach/blundercheck.py). Call it right; if it's a blunder, play their punishing reply.
function renderCheck() {
  const it = S.bcItems?.[S.sess.ci];
  if (!it) { S.sess.step = 'habit'; return renderSessionEnd(); }
  const st = S.sess.cst || (S.sess.cst = { phase: 'ask', miss: 0 });
  S.T = null;
  renderLearnHead();
  const flip = it.color === 'black', mv = `${it.move_no}${it.color === 'white' ? '.' : '…'}${it.san}`;
  const reply = it.verdict === 'blunder' ? `<p class="ss-fact"><b class="mv">${esc(it.reply_san)}</b> ${esc(it.why)}.</p>` : '';
  let body;
  if (st.phase === 'ask') {
    board.set({ fen: it.fen, flip, legal: [], lastMove: null, arrows: [arrow(it.uci, 'hint')], animate: false });
    body = `<h2 class="ss-leak">${esc(mv)}: safe?</h2>
      <p class="ss-fact">You vs ${esc(it.opponent || 'them')}. Look at their checks and captures after it.</p>
      <div class="t-actions"><button class="btn" type="button" data-bc="safe">Safe</button><button class="btn" type="button" data-bc="blunder">Blunder</button></div>`;
  } else if (st.phase === 'find') {
    board.set({ fen: it.after_fen, flip, legal: it.legal_after, lastMove: it.uci, animate: !st.miss,
      arrows: st.miss >= 2 ? [arrow(it.reply_uci, 'hint')] : [] });
    body = `<h2 class="ss-leak">Right. Now play their reply.</h2>
      <p class="ss-fact">${st.miss ? 'Not that one. ' : ''}You're moving for ${esc(it.opponent || 'them')}.</p>
      <div class="t-actions"><button class="btn ghost" type="button" data-bc="show">Show me</button></div>`;
  } else {
    const showReply = it.verdict === 'blunder';
    board.set({ fen: showReply ? it.after_fen : it.fen, flip, legal: [], lastMove: showReply ? it.uci : null, animate: false,
      arrows: showReply ? [arrow(it.reply_uci, 'bad')] : [arrow(it.uci, 'best')] });
    const head = it.verdict === 'safe' ? (st.right ? 'Right: safe.' : 'It was safe.')
      : !st.right ? 'Blunder.' : st.found ? 'Found it.' : 'Right, it was a blunder.';
    body = `<h2 class="ss-leak ${st.right ? 'ok' : 'no'}">${head}</h2>
      ${it.verdict === 'safe' ? '<p class="ss-fact">Stockfish finds nothing for them after it.</p>' : reply}
      ${it.verdict === 'blunder' && !st.found ? `<p class="ss-habit-s">${esc('Before you move, look at every check and capture they have after it.')}</p>` : ''}
      <div class="t-actions"><button class="btn big" type="button" data-bc="next">Next</button></div>`;
  }
  $('#drill-body').innerHTML = body;
}
function checkDone(right, found = false) {
  const it = S.bcItems[S.sess.ci];
  Object.assign(S.sess.cst, { phase: 'done', right, found });
  S.sess.checks.push(right);
  api('/api/blundercheck/result', { site: S.site, user: S.user, key: it.key, right }).catch(() => {});
  renderCheck();
}
async function checkMove(uci) {
  const it = S.bcItems?.[S.sess.ci], st = S.sess.cst;
  if (!it || st?.phase !== 'find' || st.busy) return;
  let ok = uci === it.reply_uci;
  if (!ok) {   // another reply counts if Stockfish rates it as good for them
    st.busy = true;
    try { ok = (await api('/api/train/judge', { fen: it.after_fen, uci, threshold: 6 })).ok; } catch { ok = false; }
    st.busy = false;
  }
  if (ok) return checkDone(true, true);
  st.miss++;
  board.bounce(it.after_fen, { legal: it.legal_after });
  if (st.miss >= 3) return checkDone(true, false);
  if (st.miss === 2) return setTimeout(renderCheck, 450);   // after the bounce: show the hint arrow
  const f = $('#drill-body .ss-fact'); if (f) f.textContent = `Not that one. You're moving for ${it.opponent || 'them'}.`;
}
$('#drill-body').addEventListener('click', e => {
  const b = e.target.closest('[data-bc]'); if (!b) return;
  const it = S.bcItems?.[S.sess.ci], st = S.sess.cst, a = b.dataset.bc;
  if (a === 'next') { S.sess.ci++; S.sess.cst = null; return showDrill(); }
  if (a === 'show') return checkDone(true, false);
  if (a === 'safe') return checkDone(it.verdict === 'safe');
  if (a === 'blunder') { if (it.verdict === 'blunder') { st.phase = 'find'; return renderCheck(); } return checkDone(false); }
});

function showDrill() {
  if (S.T && (S.T.mode === 'play' || S.T.d === S.drills[S.di])) { trainBoard(); return renderTrain(); }   // resume
  if (S.sess?.step === 'progress') return renderSessionStart();
  if (S.sess?.step === 'check') return renderCheck();
  if (S.sess?.step === 'habit') return renderSessionEnd();
  const d = S.drills[S.di];
  if (!d) { S.T = null; $('#drill-body').innerHTML = '<p class="drill-q">All caught up.</p><p class="drill-hint">Play more games, then press New games.</p>'; return; }
  S.T = { mode: 'puzzle', d, start: d.fen, moves: [], fen: d.fen, legal: d.legal, color: d.color, kind: d.kind,
          line: d.line || [], step: 0, onLine: true, tag: null, need: d.need, got: 0,
          fails: 0, help: 0, hinted: false, revealed: false, busy: false, say: '', done: false, circles: [], arrows: [] };
  board.set({ fen: d.fen, flip: d.color === 'black', legal: d.legal, animate: false });
  renderTrain();
}

async function startPlay(fen, legal, color = fen.split(' ')[1] === 'w' ? 'white' : 'black') {
  const T = S.T = { mode: 'play', fen, legal, color, tag: null, need: Infinity, got: 0, fails: 0, help: 0, hinted: false,
          busy: false, say: 'Your move. I’ll stop you if you throw it away.', done: false, circles: [], arrows: [] };
  S.flip = color === 'black';
  const toMove = fen.split(' ')[1] === 'w' ? 'white' : 'black';
  board.set({ fen, flip: S.flip, legal: toMove === color ? legal : [], animate: false });
  if (toMove !== color) {   // their move first
    T.busy = true; renderTrain();
    const r = await api('/api/train/reply', { fen });
    if (S.T !== T) return;
    Object.assign(T, { fen: r.fen, legal: r.legal, last: r.uci, busy: false, say: `${esc(r.san)}. Your move.` });
    board.set({ fen: r.fen, flip: S.flip, lastMove: r.uci, legal: r.legal, animate: true });
  }
  renderTrain();
}

function renderTrain() {
  const T = S.T; if (!T) return;
  const side = T.color === 'white' ? 'White' : 'Black';
  const dots = T.mode === 'puzzle' && T.need > 1 && T.need < 6
    ? `<span class="t-dots">${Array.from({ length: T.need }, (_, i) => `<i class="${i < T.got ? 'on' : ''}"></i>`).join('')}</span>` : '';
  const head = T.mode === 'play' ? `<p class="drill-q"><span class="turn ${T.color[0]}"></span>You vs Stockfish</p>`
    : `<p class="drill-q"><span class="turn ${T.color[0]}"></span>${side} to play ${dots}</p><p class="drill-hint">Find the best move${T.need > 1 && T.need < 6 ? ` (${T.need} moves)` : ''}.</p>`;
  const say = T.say ? `<div class="t-say ${T.tone || ''} pop">${T.say}</div>` : '';
  const themes = T.done && T.mode === 'puzzle' ? (T.d.themes_shown || []).join(' · ') : '';
  const lesson = T.done && T.kind === 'quiet' && S.L?.mode === 'elevate' && S.L.unit?.lesson ? `<p class="t-lesson">${esc(S.L.unit.lesson)}</p>` : '';
  const why = !T.why ? '' : T.why.loading ? `<div class="t-why"><h4>${esc(themes || 'Why it works')}</h4><p class="thinking">Coach</p></div>`
    : `<div class="t-why pop"><h4>${esc(themes || 'Why it works')}</h4><p>${linkSay(T.why.why)}</p>${lesson}<p class="t-rule">${esc(T.why.rule)}</p></div>`;
  const rate = T.delta != null ? `<span class="t-rate">Puzzle rating ${S.trainRating} <b class="${T.delta >= 0 ? 'up' : 'down'}">${T.delta >= 0 ? '+' : '−'}${Math.abs(T.delta)}</b></span>` : '';
  let actions;
  if (T.done) {
    actions = `<button class="btn" id="t-next" type="button">Next puzzle</button>
      ${T.over ? '' : '<button class="btn ghost" id="t-play" type="button">Play it out</button>'}`;
  } else {
    actions = `<button class="btn ghost" id="t-hint" type="button" ${T.busy ? 'disabled' : ''}>${T.help >= 2 ? 'Show me' : 'Hint'}</button>
      ${T.mode === 'play' ? '<button class="btn ghost" id="t-stop" type="button">Stop</button>' : '<button class="btn ghost" id="t-skip" type="button">Skip</button>'}`;
  }
  const src = T.d?.source, from = !src || src.mine ? 'Your game' : src.kind === 'lichess' ? 'lichess puzzle' : `From a ${src.rating || '?'} game`;
  const meta = T.mode === 'puzzle' ? `<span>${from}</span>` : '';
  $('#drill-body').innerHTML = `${head}${say}${why}<div class="t-actions">${actions}${meta}</div>${rate}`;
}
function trainBoard(extra = {}) {
  const T = S.T;
  board.set({ fen: T.fen, flip: S.flip = T.color === 'black', legal: T.busy || T.done ? [] : T.legal, lastMove: T.last,
    circles: T.circles, arrows: T.arrows, animate: false, keepDrawn: true, ...extra });
}

$('#drill-body').addEventListener('click', e => {
  const id = e.target.closest('button')?.id; if (!id) return;
  if (id === 't-hint') return giveHelp();
  if (id === 't-skip' || id === 't-next') return nextPuzzle();
  if (id === 't-play') return startPlay(S.T.fen, S.T.legal, S.T.color);
  if (id === 't-stop') { S.T = null; showDrill(); }
});

async function trainMove(uci) {
  const T = S.T; if (!T || T.busy || T.done) return;
  T.busy = true;
  let j;
  try { j = await api('/api/train/judge', { fen: T.fen, uci, threshold: T.mode === 'play' ? 10 : 6 }); }
  catch (err) { T.busy = false; T.say = esc(err.message); board.bounce(T.fen, { legal: T.legal }); return renderTrain(); }
  if (T.mode === 'puzzle') {
    const expected = T.onLine ? T.line[T.step] : null;
    const mates = j.over && j.result !== '1/2-1/2';
    // the line's move is right by definition; another move only if it's just as good (a second mate always is)
    const ok = uci === expected || mates || (T.kind !== 'mate' && j.ok);
    if (ok) { if (uci !== expected) T.onLine = false; return goodMove(j); }
  } else if (j.ok) return goodMove(j);
  T.busy = false;
  T.fails++;
  T.help++;   // every miss climbs one step
  if (T.mode === 'puzzle') T.hinted = true;   // a miss means it wasn't a clean solve (rating + the coach's progress)
  await ladder(j);
}

async function ladder(j) {
  const T = S.T;
  if (j?.best_uci) T.bestUci = j.best_uci;
  if (T.mode === 'puzzle' && T.onLine && T.line[T.step]) T.bestUci = T.line[T.step];   // the puzzle's move, not a re-search
  const best = T.bestUci;
  T.circles = []; T.arrows = [];
  if (T.help <= 1) {
    T.say = T.mode === 'play' ? `${esc(j.your_san)} lets it slip. Try again.` : 'Not that. Try again.'; T.tone = 'no';
    board.bounce(T.fen, { legal: T.legal, lastMove: T.last });
  } else if (T.help === 2) {
    T.hinted = true;
    T.circles = best ? [{ sq: best.slice(0, 2), kind: 'yellow' }] : [];
    T.say = 'Look at the circled piece.'; T.tone = 'hint';
    board.bounce(T.fen, { legal: T.legal, lastMove: T.last, circles: T.circles });
  } else if (T.help === 3 && j) {
    T.hinted = true; T.tone = 'no';
    T.circles = best ? [{ sq: best.slice(0, 2), kind: 'yellow' }] : [];
    T.arrows = [arrow(j.uci, 'played'), arrow(j.reply_uci, 'red')].filter(Boolean);
    board.bounce(T.fen, { legal: T.legal, lastMove: T.last, circles: T.circles, arrows: T.arrows });
    T.say = '<span class="thinking">Coach</span>'; renderTrain();
    const c = await api('/api/train/coach', { site: S.site, user: S.user, fen: T.fen, uci: j.uci, tag: T.tag }).catch(() => null);
    if (S.T !== T) return;
    T.say = c ? linkSay(c.say) : `${esc(j.your_san)} allows ${esc(j.reply_line[0] || '')}.`;
  } else {
    return revealMove(j);
  }
  renderTrain();
}

async function bestFor(T) {
  if (T.mode === 'puzzle' && T.onLine && T.line[T.step]) return (T.bestUci = T.line[T.step]);
  if (T.bestUci) return T.bestUci;
  if (T.mode === 'puzzle' && T.fen === T.d.fen && T.d.best_uci) return (T.bestUci = T.d.best_uci);
  const r = await api('/api/train/reply', { fen: T.fen }).catch(() => null);
  return (T.bestUci = r?.uci || null);
}
async function giveHelp() {
  const T = S.T; if (!T || T.busy) return;
  T.hinted = true;
  T.help = Math.max(T.help + 1, 2);
  await bestFor(T);
  if (S.T !== T) return;
  if (T.help === 3) {   // hint button at step 3: show the move as an arrow, let them play it
    T.circles = [];
    T.arrows = [arrow(T.bestUci, 'best')];
    T.say = 'Play the arrow.'; T.tone = 'hint';
    trainBoard();
    return renderTrain();
  }
  if (T.help >= 4) return revealMove(null);
  ladder(null);
}

async function revealMove(j) {
  const T = S.T;
  T.busy = true; T.revealed = true; T.hinted = true; T.circles = []; T.arrows = [];
  let say = '';
  if (j) {
    T.say = '<span class="thinking">Coach</span>'; renderTrain();
    const c = await api('/api/train/coach', { site: S.site, user: S.user, fen: T.fen, uci: j.uci, tag: T.tag, reveal: true }).catch(() => null);
    say = c ? linkSay(c.say) : `The move was ${esc(j.best_san)}.`;
  }
  if (S.T !== T) return;
  const best = (T.mode === 'puzzle' && T.onLine && T.line[T.step]) || j?.best_uci || T.bestUci ||
    (await api('/api/explore', { fen: T.fen }).then(r => r.lines[0]?.uci[0]).catch(() => null));
  if (!best) { T.busy = false; return renderTrain(); }
  const g = await api('/api/train/judge', { fen: T.fen, uci: best });
  board.set({ fen: T.fen, flip: T.color === 'black', lastMove: T.last, animate: false, keepDrawn: true });
  T.say = say || `It was ${esc(g.your_san)}.`; T.tone = 'hint';
  goodMove(g, true);
}

function linkSay(text) {
  return esc(text).replace(SAN_RE, s => `<b class="mvref-plain">${s}</b>`);
}

async function goodMove(j, coachPlayed = false) {
  const T = S.T;
  T.fails = 0; T.help = 0; T.circles = []; T.arrows = []; T.bestUci = null;
  T.fen = j.fen_after; T.last = j.uci; T.got++; T.moves?.push(j.uci); T.step++;
  board.inCheck = j.check;
  board.set({ fen: T.fen, flip: T.color === 'black', lastMove: j.uci, legal: [], animate: coachPlayed, keepDrawn: true });   // your piece is already there
  if (!coachPlayed) { T.say = j.exact ? `${esc(j.your_san)} ✓` : `${esc(j.your_san)} ✓ works too.`; T.tone = 'ok'; }
  const finished = j.over || (T.mode === 'puzzle' && T.got >= T.need);
  if (finished) return finishPuzzle(j);
  renderTrain();
  await new Promise(r => setTimeout(r, 250));
  const r = await api('/api/train/reply', { fen: T.fen, uci: T.mode === 'puzzle' && T.onLine ? T.line[T.step] : null });
  if (S.T !== T) return;
  T.fen = r.fen; T.legal = r.legal; T.last = r.uci; T.busy = false; T.moves?.push(r.uci); T.step++;
  board.inCheck = r.check;
  board.set({ fen: r.fen, flip: T.color === 'black', lastMove: r.uci, legal: r.legal, animate: true, keepDrawn: true });
  if (r.over) { T.over = true; return finishPuzzle({ over: true, result: r.result }); }
  if (T.mode === 'puzzle' && !coachPlayed) T.say += ` They answer ${esc(r.san)}. Keep going.`;
  if (T.mode === 'play' && !coachPlayed) T.say = `${esc(r.san)}. Your move.`;
  renderTrain();
}

async function finishPuzzle(j) {
  const T = S.T;
  T.done = true; T.busy = false; T.over = !!j.over;
  board.set({ fen: T.fen, flip: T.color === 'black', lastMove: T.last, legal: [], animate: false, keepDrawn: true });
  if (T.mode === 'play') {
    T.say = j.result === '1/2-1/2' ? 'Draw.' : 'Game over.'; T.tone = 'ok';
    return renderTrain();
  }
  const solved = !T.revealed;
  S.sess?.done.push(T.revealed ? 0 : T.hinted ? .5 : 1);
  if (!T.revealed) { T.say = T.hinted ? 'Solved, with help. It comes back tomorrow.' : 'Solved ✓'; T.tone = 'ok'; }
  else T.say += ' <span class="t-later">You’ll see this again in a few puzzles.</span>';
  const unit = S.L?.unit?.tag;
  api('/api/train/result', { site: S.site, user: S.user, key: T.d.key, solved, hinted: T.hinted, difficulty: T.d.difficulty, unit })
    .then(r => {
      S.trainRating = r.rating; T.delta = r.delta;
      if (r.learn) {
        const moved = r.learn.unit?.tag !== unit;
        S.L = r.learn;
        S.event = r.event || null;
        if (moved) S.unitChanged = true;
      }
      renderLearnHead();
      if (S.T === T) renderTrain();
    }).catch(() => {});
  T.why = { loading: true };
  api('/api/train/why', { fen: T.start, line: T.onLine ? T.line : T.moves, themes: T.d.tags, played_uci: T.d.played_uci })
    .then(r => { T.why = r; if (S.T === T) renderTrain(); }).catch(() => { T.why = null; if (S.T === T) renderTrain(); });
  if (T.hinted || T.revealed) {
    // adaptive queue: struggled → it returns 3 puzzles later, and the next one stays on this weakness
    const again = { ...T.d };
    S.drills.splice(Math.min(S.drills.length, S.di + 4), 0, again);
    const k = S.drills.findIndex((d, i) => i > S.di && d.kind === T.kind && d.key !== T.d.key);
    if (k > S.di + 1) S.drills.splice(S.di + 1, 0, S.drills.splice(k, 1)[0]);
  }
  renderTrain();
}

function nextPuzzle() {
  S.T = null; S.di++;
  if (S.sess?.step === 'puzzles' && S.sess.done.length >= (S.session?.n || 6)) {   // set done: hand over the habit
    S.sess.step = S.bcItems?.length ? 'check' : 'habit'; S.event = null;
    if (S.unitChanged) { S.unitChanged = false; loadDrills(); }
    return showDrill();
  }
  if (S.unitChanged || S.di >= S.drills.length) {   // the coach moved you on (or the queue ran out): new set for the new unit
    S.unitChanged = false;
    return loadDrills().then(() => { showDrill(); setTimeout(() => { S.event = null; }, 0); });
  }
  S.event = null; renderLearnHead();
  showDrill();
}

$('#ex-play').onclick = () => { if (S.ex) { const h = S.ex.hist.at(-1); rememberPly(); setTab('drill'); startPlay(h.fen, board.legal); } };

// ================================================================ review: every move of one game, both players, classified
const CLS = {
  brilliant: ['!!', 'Brilliant'], great: ['!', 'Great'], best: ['★', 'Best'], excellent: ['✓', 'Excellent'], good: ['✓', 'Good'],
  book: ['≡', 'Book'], forced: ['□', 'Forced'], inaccuracy: ['?!', 'Inaccuracy'], mistake: ['?', 'Mistake'], miss: ['✕', 'Miss'], blunder: ['??', 'Blunder'],
};
const NOTABLE = new Set(['brilliant', 'great', 'inaccuracy', 'mistake', 'miss', 'blunder']);
const BAD = new Set(['inaccuracy', 'mistake', 'miss', 'blunder']);
S.rv = null; S.imports = [];

function renderGamePicker() {
  const opts = [...S.imports, ...S.data.games].map(g => {
    const res = { win: 'W', loss: 'L', draw: 'D' }[g.result] || '';
    return `<option value="${esc(g.id)}">${res ? res + ' · ' : ''}${esc(g.label || `vs ${g.opponent}`)}${g.opening ? ' · ' + esc(g.opening) : ''}</option>`;
  });
  $('#rv-game').innerHTML = opts.join('');
  if (S.rv) $('#rv-game').value = S.rv.gid;
}
$('#rv-game').onchange = e => reviewGame(e.target.value);
$('#rv-paste').onclick = () => { const f = $('#rv-form'); f.hidden = !f.hidden; $('#rv-paste').setAttribute('aria-expanded', !f.hidden); if (!f.hidden) $('#rv-text').focus(); };
$('#rv-form').addEventListener('submit', async e => {
  e.preventDefault();
  const text = $('#rv-text').value.trim(); if (!text) return;
  $('#rv-head').innerHTML = '<p class="thinking">Loading the game</p>';
  try {
    const { id } = await api('/api/review/import', { text, site: S.site, user: S.user });
    $('#rv-text').value = ''; $('#rv-form').hidden = true;
    await reviewGame(id, true);
  } catch (err) { $('#rv-head').innerHTML = `<p class="empty">${esc(err.message)}</p>`; }
});

async function reviewGame(gid, imported = false) {
  $('#rv-head').innerHTML = '<p class="thinking">Stockfish is reviewing every move</p>'; $('#rv-move').innerHTML = ''; $('#movelist').innerHTML = '';
  const r = await api('/api/review?id=' + encodeURIComponent(gid));
  S.rv = { gid, ...r };
  if (!S.games[gid] && !gid.startsWith('import:')) await getGame(gid).catch(() => null);
  if (!S.games[gid]) S.games[gid] = { game: r.game, plies: r.plies, analysis: { curve: r.review.curve, mistakes: [] } };
  if (imported && !S.imports.some(g => g.id === gid)) {
    const h = r.review.headers;
    S.imports.unshift({ id: gid, label: `${h.White || '?'} vs ${h.Black || '?'}`, opening: h.Opening || '' });
  }
  renderGamePicker();
  renderReviewHead();
  S.gid = null;   // force a full redraw of players, graph, move list
  await openGame(gid, S.ply > 0 && S.ply < r.plies.length && S.rvKeepPly ? S.ply : 1);
}

function renderReviewHead() {
  const { review: rv, game: g } = S.rv, h = rv.headers;
  const name = c => c === g.color ? (g.me || S.data.username) : g.opponent;
  const names = { white: h.White || name('white'), black: h.Black || name('black') };
  const rows = rv.order.filter(c => rv.summary.white.counts[c] + rv.summary.black.counts[c] > 0).map(c => `
    <button class="rv-row" type="button" data-cls="${c}">
      <span class="rv-n" data-color="white">${rv.summary.white.counts[c] || ''}</span>
      <span class="rv-c"><span class="rv-ic c-${c}">${CLS[c][0]}</span>${CLS[c][1]}</span>
      <span class="rv-n" data-color="black">${rv.summary.black.counts[c] || ''}</span>
    </button>`).join('');
  $('#rv-head').innerHTML = `
    <div class="rv-acc">
      <div><span class="side w"></span><span class="rv-name">${esc(names.white)}</span><b>${rv.summary.white.accuracy ?? '–'}</b></div>
      <span class="rv-acc-l">accuracy</span>
      <div class="r"><b>${rv.summary.black.accuracy ?? '–'}</b><span class="rv-name">${esc(names.black)}</span><span class="side b"></span></div>
    </div>
    <div class="rv-rows">${rows}</div>`;
}
// click a count: jump to the next move of that class for that side
$('#rv-head').addEventListener('click', e => {
  const n = e.target.closest('.rv-n'), row = e.target.closest('.rv-row'); if (!row) return;
  const cls = row.dataset.cls, color = n?.dataset.color;
  const list = S.rv.review.moves.filter(m => m.cls === cls && (!color || m.color === color));
  if (!list.length) return;
  const next = list.find(m => m.ply > S.ply) || list[0];
  showPly(next.ply);
});

function reviewShow(ply) {
  const g = cur(), rv = S.rv?.gid === S.gid ? S.rv.review : null, p = g.plies[ply];
  const m = rv && ply > 0 ? rv.moves[ply - 1] : null;
  const arrows = m && BAD.has(m.cls) && m.best_uci ? [{ from: m.best_uci.slice(0, 2), to: m.best_uci.slice(2, 4), kind: 'best' }] : [];
  board.inCheck = /[+#]$/.test(p.san || '');
  return { fen: p.fen, arrows, badge: m ? { sq: m.uci.slice(2, 4), cls: m.cls, glyph: CLS[m.cls][0] } : null, m };
}
function renderReviewMove(m) {
  const box = $('#rv-move');
  if (!m) { box.innerHTML = ''; return; }
  const no = `${Math.ceil(m.ply / 2)}${m.color === 'white' ? '.' : '…'}`;
  const best = BAD.has(m.cls) && m.best_line?.length ? `<div class="line-moves rv-best"><span class="lh best">Best</span>${m.best_line.map((s, k) =>
    `<button class="lm" data-rvline="${k}">${esc(s)}</button>`).join('')}</div>` : '';
  box.innerHTML = `<div class="rv-card c-${m.cls}">
      <span class="rv-ic big c-${m.cls}">${CLS[m.cls][0]}</span>
      <div><p class="rv-title">${no}${esc(m.san)} <span>${CLS[m.cls][1].toLowerCase()}</span></p><p class="rv-say" id="rv-say"></p></div>
    </div>${best}`;
  const key = S.gid + ':' + m.ply;
  S.rvSay = S.rvSay || {};
  const fill = t => { if ($('#rv-say') && S.ply === m.ply) $('#rv-say').innerHTML = linkSay(t); };
  if (S.rvSay[key]) return fill(S.rvSay[key]);
  $('#rv-say').innerHTML = BAD.has(m.cls) ? '<span class="thinking">Coach</span>' : '';
  api('/api/review/comment', { id: S.gid, ply: m.ply }).then(r => { S.rvSay[key] = r.say; fill(r.say); }).catch(() => {});
}
$('#rv-move').addEventListener('click', e => {
  const b = e.target.closest('[data-rvline]'); if (!b) return;
  const m = S.rv.review.moves[S.ply - 1], k = +b.dataset.rvline;
  const prev = k === 0 ? cur().plies[S.ply - 1].fen : m.best_line_fens[k - 1];
  board.set({ fen: prev, flip: S.flip, lastMove: k ? m.best_line_uci[k - 1] : null, animate: false });
  board.set({ fen: m.best_line_fens[k], flip: S.flip, lastMove: m.best_line_uci[k], animate: true });
  $$('[data-rvline]').forEach(x => x.classList.toggle('on', +x.dataset.rvline <= k));
  $('#nav-pos').textContent = 'Best line';
});
$('#rv-move').addEventListener('mouseover', e => {
  const b = e.target.closest('[data-rvline]'); if (!b) return;
  const u = S.rv.review.moves[S.ply - 1].best_line_uci[+b.dataset.rvline];
  if (+b.dataset.rvline === 0) board.showHover([{ from: u.slice(0, 2), to: u.slice(2, 4), kind: 'hint' }]);
});
$('#rv-move').addEventListener('mouseout', e => { if (e.target.closest('[data-rvline]')) board.showHover([]); });

async function enterReview() {
  if (!S.data) return;
  renderGamePicker();
  const gid = S.rv?.gid || S.gid || S.data.games[0]?.id;
  if (!gid) return;
  S.rvKeepPly = gid === S.gid;
  if (S.rv?.gid === gid) { S.gid = null; await openGame(gid, S.lastPly ?? 1); return; }
  await reviewGame(gid);
  S.rvKeepPly = false;
}

// ================================================================ talk
function renderChat() {
  const msgs = S.data.chat || [];
  $('#thread').innerHTML = msgs.length ? msgs.map(m => `<div class="msg ${m.role}">${esc(m.content).split(/\n{2,}/).map(p => `<p>${p.replace(/\n/g, '<br>').replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')}</p>`).join('')}</div>`).join('')
    : '<p class="empty">Ask anything about your games.</p>';
  $('#thread').scrollTop = 1e9;
}
$('#chat').addEventListener('submit', async e => {
  e.preventDefault();
  const text = $('#msg').value.trim(); if (!text) return;
  $('#msg').value = '';
  S.data.chat.push({ role: 'user', content: text }); renderChat();
  $('#thread').insertAdjacentHTML('beforeend', '<p class="thinking">Typing</p>'); $('#thread').scrollTop = 1e9;
  try { const r = await api('/api/chat', { site: S.site, user: S.user, message: text }); S.data.chat.push({ role: 'assistant', content: r.reply }); }
  catch (err) { S.data.chat.push({ role: 'assistant', content: err.message }); }
  renderChat();
});
$('#msg').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('#chat').requestSubmit(); } });

// ================================================================ tables + plan dialog
function renderTables() {
  $('#games').innerHTML = '<tbody>' + S.data.games.map(g => `<tr data-gid="${esc(g.id)}">
      <td><span class="res ${g.result}">${{ win: 'W', loss: 'L', draw: 'D' }[g.result]}</span></td>
      <td>${esc(g.opponent)} <span class="empty">${g.opp_rating ?? ''}</span></td>
      <td class="op-name">${esc(g.opening)}</td>
      <td class="num">${g.accuracy ?? '–'}%</td><td class="num">${g.blunders ? `<span class="glyph g-blunder">${g.blunders}??</span>` : ''}</td></tr>`).join('') + '</tbody>';
  $('#openings').innerHTML = '<tbody>' + S.data.profile.openings.map(o => `<tr><td><span class="side ${o.color[0]}"></span>${esc(o.name)}</td>
      <td class="num score"><span class="w">+${o.win}</span> <span class="d">=${o.draw}</span> <span class="l">−${o.loss}</span></td></tr>`).join('') + '</tbody>';
}
$('#games').addEventListener('click', async e => {
  const tr = e.target.closest('tr[data-gid]'); if (!tr) return;
  setTab('coach');
  const g = await getGame(tr.dataset.gid);
  const worst = g.analysis.mistakes.slice().sort((a, b) => b.loss - a.loss)[0];
  await openGame(tr.dataset.gid, worst ? worst.ply : 0);
  window.scrollTo({ top: 0, behavior: 'smooth' });
});
function markGameRow() { $$('#games tr[data-gid]').forEach(tr => tr.classList.toggle('cur', tr.dataset.gid === S.gid)); }

function renderPlanDialog() {
  const plan = S.data.plan || {};
  $('#pd-title').textContent = S.data.goal ? `Plan: ${S.data.goal}` : 'Your plan';
  $('#pd-read').textContent = plan.goal_outlook || '';
  $('#focus').innerHTML = (plan.focus || []).map(f => `<li><h3>${esc(f.title)}</h3><p class="habit">“${esc(f.habit)}”</p>
      <p>${esc(f.practice)}</p><p class="target">${esc(f.target)}</p></li>`).join('');
  $('#week').innerHTML = (plan.week || []).map(d => `<li>${esc(d)}</li>`).join('');
  $('#week-wrap').hidden = !(plan.week || []).length;
  $('#goal-input').value = S.data.goal || '';
}
$('#open-plan').onclick = () => $('#plan-dialog').showModal();
$('#bar-goal').onclick = () => $('#plan-dialog').showModal();
$('#save-goal').onclick = async () => {
  const goal = $('#goal-input').value.trim(); if (!goal) return;
  $('#save-goal').disabled = true; $('#save-goal').textContent = 'Rewriting…';
  try { await api('/api/goal', { site: S.site, user: S.user, goal }); $('#plan-dialog').close(); S.focus = []; await openPlayer(S.site, S.user); }
  finally { $('#save-goal').disabled = false; $('#save-goal').textContent = 'Rewrite plan'; }
};

// ================================================================ AI status + boot
async function aiStatus() {
  const { llm, pool, crawl } = await api('/api/status');
  $('#pool-line').textContent = pool ? `${pool} puzzles in the pool${crawl?.running ? `, adding more (${crawl.games} games)` : ''}` : '';
  if (crawl?.running) setTimeout(aiStatus, 15000);
  const parts = [];
  if (llm.groq) parts.push(llm.groq_cooling_down ? 'Groq (resting)' : 'Groq');
  if (llm.ollama) parts.push(llm.ollama_model_ready ? `Ollama ${llm.ollama_model}` : 'Ollama (no model)');
  $('#ai-line').textContent = parts.length ? `Coach voice: ${parts.join(' + ')}` : 'Coach voice off: using built-in text.';
  if (!parts.length) $('#ai-setup').open = true;
}
$('#key-form').addEventListener('submit', async e => {
  e.preventDefault(); const key = $('#groq-key').value.trim(); if (!key) return;
  await api('/api/settings', { groq_key: key }); $('#groq-key').value = ''; aiStatus();
});
(async () => {
  aiStatus();
  const q = new URLSearchParams(location.search);
  if (q.get('user')) {
    try {
      await openPlayer(q.get('site') || 'chesscom', q.get('user'), q.get('go') === 'review' ? 'review' : 'drill');   // deep link
      return;
    } catch {}
  }
  const players = await api('/api/players').catch(() => []);
  if (players.length) {
    $('#recent').hidden = false;
    $('#recent').innerHTML = players.slice(0, 6).map(p => `<button type="button" data-open="${esc(p.site)}|${esc(p.username)}">${esc(p.username)}</button>`).join('');
    $('#recent').onclick = e => { const b = e.target.closest('[data-open]'); if (b) { const [s, u] = b.dataset.open.split('|'); openPlayer(s, u); } };
  }
})();
