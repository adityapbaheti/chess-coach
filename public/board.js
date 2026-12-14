// Chess board: SVG pieces (cburnett), wood frame, highlights, arrows, sliding moves,
// click-to-move, and user drawing (right-drag arrows, right-click circles, pen mode).
// No chess rules here: legal moves come from the server.
const FILES = 'abcdefgh';
const PIECE_NAME = { k: 'king', q: 'queen', r: 'rook', b: 'bishop', n: 'knight', p: 'pawn' };

function parseFen(fen) {
  const out = {};
  fen.split(' ')[0].split('/').forEach((row, ri) => {
    let f = 0;
    for (const ch of row) {
      if (/\d/.test(ch)) { f += +ch; continue; }
      out[FILES[f] + (8 - ri)] = ch;
      f++;
    }
  });
  return out;
}

// Arrow geometry, in board units (1 = one square).
// - straight arrows (files, ranks, diagonals, any distance): one shaft + head, constant size
// - knight jumps: an L. Long leg first, then the one-square turn, so it reads as a knight move
// The whole arrow is one <g> with group opacity, so overlaps never darken.
const SHAFT = 0.18, HEAD_LEN = 0.44, HEAD_W = 0.5, START = 0.0, TIP_INSET = 0.12;
function arrowShape(x1, y1, x2, y2) {
  const dx = x2 - x1, dy = y2 - y1;
  const knight = (Math.abs(dx) === 1 && Math.abs(dy) === 2) || (Math.abs(dx) === 2 && Math.abs(dy) === 1);
  const cx = x1 + .5, cy = y1 + .5, ex = x2 + .5, ey = y2 + .5;
  let pts;
  if (knight) {
    // long leg first
    const corner = Math.abs(dy) === 2 ? [cx, ey] : [ex, cy];
    pts = [[cx, cy], corner, [ex, ey]];
  } else {
    pts = [[cx, cy], [ex, ey]];
  }
  // pull the start off the centre a touch and stop the tip just short of the centre
  const [ax, ay] = pts[0], [bx, by] = pts[1];
  const l0 = Math.hypot(bx - ax, by - ay);
  pts[0] = [ax + (bx - ax) / l0 * START, ay + (by - ay) / l0 * START];
  const [px, py] = pts[pts.length - 2], [tx, ty] = pts[pts.length - 1];
  const l1 = Math.hypot(tx - px, ty - py), ux = (tx - px) / l1, uy = (ty - py) / l1;
  const tip = [tx - ux * TIP_INSET, ty - uy * TIP_INSET];
  const base = [tip[0] - ux * HEAD_LEN, tip[1] - uy * HEAD_LEN];
  const shaft = [...pts.slice(0, -1), base];
  const nx = -uy, ny = ux;
  const head = [[base[0] + nx * HEAD_W / 2, base[1] + ny * HEAD_W / 2], tip, [base[0] - nx * HEAD_W / 2, base[1] - ny * HEAD_W / 2]];
  return { shaft, head };
}

const ARROW_COLORS = {
  best: 'var(--arrow-best)', played: 'var(--arrow-bad)', hint: 'var(--arrow-hint)',
  green: 'var(--draw-green)', red: 'var(--draw-red)', blue: 'var(--draw-blue)', yellow: 'var(--draw-yellow)',
};

class Board {
  constructor(root, { interactive = false, onMove = null, coords = true, draw = true } = {}) {
    this.root = root;
    this.interactive = interactive;
    this.onMove = onMove;
    this.flip = false;
    this.legal = [];
    this.sel = null;
    this.locked = false;
    this.hover = [];
    this.drawn = { arrows: [], circles: [] };   // user's own marks, cleared on left click
    this.pen = false;
    root.classList.add('cb');
    root.innerHTML = `
      <div class="cb-frame">
        ${coords ? '<div class="cb-ranks" aria-hidden="true"></div><div class="cb-files" aria-hidden="true"></div>' : ''}
        <div class="cb-board">
          <div class="cb-squares"></div>
          <div class="cb-pieces"></div>
          <svg class="cb-arrows" viewBox="0 0 8 8" aria-hidden="true"></svg>
          <div class="cb-badge" hidden></div>
        </div>
      </div>`;
    this.sqEl = root.querySelector('.cb-squares');
    this.pcEl = root.querySelector('.cb-pieces');
    this.arEl = root.querySelector('.cb-arrows');
    this.boardEl = root.querySelector('.cb-board');
    this.buildSquares();
    if (interactive || draw) this.bindPointer(draw);
  }

  // ---------------------------------------------------------------- geometry
  sqAt(col, row) {
    if (col < 0 || col > 7 || row < 0 || row > 7) return null;
    const file = this.flip ? 7 - col : col, rank = this.flip ? row + 1 : 8 - row;
    return FILES[file] + rank;
  }
  xy(sq) {
    const f = FILES.indexOf(sq[0]), r = +sq[1];
    return this.flip ? [7 - f, r - 1] : [f, 8 - r];
  }
  sqFromEvent(e) {
    const r = this.boardEl.getBoundingClientRect();
    return this.sqAt(Math.floor((e.clientX - r.left) / r.width * 8), Math.floor((e.clientY - r.top) / r.height * 8));
  }

  buildSquares() {
    let html = '';
    for (let row = 0; row < 8; row++) for (let col = 0; col < 8; col++) {
      const sq = this.sqAt(col, row);
      const dark = (FILES.indexOf(sq[0]) + +sq[1]) % 2 === 1;
      html += `<div class="cb-sq ${dark ? 'd' : 'l'}" data-sq="${sq}"></div>`;
    }
    this.sqEl.innerHTML = html;
    const ranks = this.root.querySelector('.cb-ranks'), files = this.root.querySelector('.cb-files');
    if (ranks) {
      const rs = this.flip ? [1, 2, 3, 4, 5, 6, 7, 8] : [8, 7, 6, 5, 4, 3, 2, 1];
      ranks.innerHTML = rs.map(r => `<span>${r}</span>`).join('');
      files.innerHTML = (this.flip ? [...FILES].reverse() : [...FILES]).map(f => `<span>${f}</span>`).join('');
    }
  }

  // ---------------------------------------------------------------- state
  // fen, flip, lastMove (uci), arrows [{from,to,kind}], marks [sq], legal [uci], animate
  set({ fen, flip = false, lastMove = null, arrows = [], marks = [], circles = [], legal = [], animate = true, keepDrawn = false, badge = null }) {
    this.circles = circles; this.badge = badge;
    const flipped = flip !== this.flip;
    this.flip = flip;
    if (flipped) this.buildSquares();
    const prev = this.fen;
    this.fen = fen; this.lastMove = lastMove; this.arrows = arrows; this.marks = marks;
    this.legal = legal; this.sel = null; this.locked = false;
    if (!keepDrawn && prev !== fen) this.drawn = { arrows: [], circles: [] };
    this.renderPieces(animate && !flipped && prev ? lastMove : null);
    this.renderMarks();
    this.renderArrows();
    this.renderBadge();
  }

  // review badge {sq, cls, glyph}: a disc on the destination square's top-right corner
  renderBadge() {
    const el = this.root.querySelector('.cb-badge');
    if (!this.badge) { el.hidden = true; return; }
    const [x, y] = this.xy(this.badge.sq);
    el.hidden = false;
    el.className = 'cb-badge c-' + this.badge.cls;
    el.textContent = this.badge.glyph;
    el.style.left = `${(Math.min(x + 1, 7.82)) * 12.5}%`;
    el.style.top = `${Math.max(y, 0.18) * 12.5}%`;
    el.classList.remove('pop'); void el.offsetWidth; el.classList.add('pop');
  }

  // Keyed renderer: reuse piece elements so only pieces that actually move slide (castling rook too),
  // captured pieces fade, and re-setting the same position does nothing. `slide` (uci) = animate.
  renderPieces(slide) {
    const pcs = parseFen(this.fen);
    let animate = !!slide && !matchMedia('(prefers-reduced-motion: reduce)').matches;
    const old = [...this.pcEl.children].filter(el => !el.classList.contains('gone'));
    const free = new Set(old);
    const place = (el, sq, p) => {
      const [x, y] = this.xy(sq), color = p === p.toUpperCase() ? 'w' : 'b';
      if (!animate) el.style.transition = 'none';
      el.style.transform = `translate(${x * 100}%,${y * 100}%)`;
      el.dataset.sq = sq;
      el.alt = `${color === 'w' ? 'White' : 'Black'} ${PIECE_NAME[p.toLowerCase()]} on ${sq}`;
    };
    const todo = [];
    // 1. pieces that didn't move
    for (const [sq, p] of Object.entries(pcs)) {
      const el = old.find(e => free.has(e) && e.dataset.sq === sq && e.dataset.p === p);
      if (el) { free.delete(el); if (!animate) el.style.transition = 'none'; place(el, sq, p); }   // re-place: the board may have flipped
      else todo.push([sq, p]);
    }
    // a different position (new puzzle, jump in the game), not one move: cut, don't fly pieces around
    if (todo.length > 4) { animate = false; slide = null; for (const el of old) el.style.transition = 'none'; }
    // 2. moved pieces: the slide's own piece first, then the nearest same piece (castling rook, variations)
    const from = slide?.slice(0, 2), to = slide?.slice(2, 4);
    todo.sort((a, b2) => (b2[0] === to) - (a[0] === to));
    const fresh = [];
    for (const [sq, p] of todo) {
      // the mover may change type (promotion) but never colour: a black king can't become a white king
      const same = e => (e.dataset.p === e.dataset.p.toUpperCase()) === (p === p.toUpperCase());
      const cands = [...free].filter(e => e.dataset.p === p || (sq === to && e.dataset.sq === from && same(e)));
      const [tx, ty] = this.xy(sq);
      cands.sort((a, b2) => {
        if (sq === to) { if (a.dataset.sq === from) return -1; if (b2.dataset.sq === from) return 1; }
        const [ax, ay] = this.xy(a.dataset.sq), [bx, by] = this.xy(b2.dataset.sq);
        return Math.hypot(ax - tx, ay - ty) - Math.hypot(bx - tx, by - ty);
      });
      const el = cands[0];
      if (el && Math.hypot(...this.xy(el.dataset.sq).map((v, i) => v - [tx, ty][i])) < 8) {
        free.delete(el);
        if (el.dataset.p !== p) {   // promotion: swap the image after it lands
          const c = p === p.toUpperCase() ? 'w' : 'b';
          el.dataset.p = p;
          // swap the image after it lands, unless a newer render already gave this element another piece
          const swap = () => { if (el.dataset.p === p) el.src = `/pieces/${c}${p.toUpperCase()}.svg`; };
          animate ? setTimeout(swap, 180) : swap();
        }
        place(el, sq, p);
      } else fresh.push([sq, p]);
    }
    // 3. captured / vanished pieces fade out
    for (const el of free) {
      if (!animate) { el.remove(); continue; }
      el.classList.add('gone');
      setTimeout(() => el.remove(), 200);
    }
    // 4. new pieces (first render, a different position)
    for (const [sq, p] of fresh) {
      const el = document.createElement('img');
      const c = p === p.toUpperCase() ? 'w' : 'b';
      el.className = 'cb-pc'; el.draggable = false; el.dataset.p = p;
      el.src = `/pieces/${c}${p.toUpperCase()}.svg`;
      el.style.transition = 'none';
      place(el, sq, p);
      this.pcEl.appendChild(el);
    }
    // apply the new positions with transitions off (force a style flush), THEN re-enable them.
    // (Re-enabling in requestAnimationFrame ran before the browser applied the jump, so pieces glided.)
    if (!animate || fresh.length) {
      void this.pcEl.offsetWidth;
      for (const e of this.pcEl.children) if (e.style.transition === 'none') e.style.transition = '';
    }
  }

  renderMarks() {
    const lm = this.lastMove ? [this.lastMove.slice(0, 2), this.lastMove.slice(2, 4)] : [];
    const targets = this.sel ? this.legal.filter(m => m.startsWith(this.sel)).map(m => m.slice(2, 4)) : [];
    const pcs = parseFen(this.fen);
    const turn = this.fen.split(' ')[1];
    for (const el of this.sqEl.children) {
      const sq = el.dataset.sq;
      el.classList.toggle('last', lm.includes(sq));
      el.classList.toggle('mark', this.marks.includes(sq));
      el.classList.toggle('sel', this.sel === sq);
      el.classList.toggle('dot', targets.includes(sq) && !pcs[sq]);
      el.classList.toggle('cap', targets.includes(sq) && !!pcs[sq]);
      el.classList.toggle('check', !!this.inCheck && pcs[sq] === (turn === 'w' ? 'K' : 'k'));
    }
  }

  arrowSvg(a, preview = false) {
    if (a.from === a.to) return '';
    const [x1, y1] = this.xy(a.from), [x2, y2] = this.xy(a.to);
    const { shaft, head } = arrowShape(x1, y1, x2, y2);
    const c = ARROW_COLORS[a.kind] || ARROW_COLORS.hint;
    const d = shaft.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(3)},${p[1].toFixed(3)}`).join(' ');
    const h = head.map(p => p.map(v => v.toFixed(3)).join(',')).join(' ');
    return `<g opacity="${preview ? .55 : a.kind === 'hint' ? .8 : .85}">
      <path d="${d}" fill="none" stroke="${c}" stroke-width="${SHAFT}" stroke-linejoin="round" stroke-linecap="butt"/>
      <polygon points="${h}" fill="${c}"/></g>`;
  }

  renderArrows() {
    const circles = [...(this.circles || []), ...this.drawn.circles].map(c => {
      const [x, y] = this.xy(c.sq);
      return `<circle cx="${x + .5}" cy="${y + .5}" r=".44" fill="none" stroke="${ARROW_COLORS[c.kind]}" stroke-width=".07" opacity=".9"/>`;
    }).join('');
    const arrows = [...(this.arrows || []), ...this.hover, ...this.drawn.arrows].map(a => this.arrowSvg(a)).join('');
    const preview = this.drag && this.drag.to && this.drag.to !== this.drag.from ? this.arrowSvg({ ...this.drag, kind: this.drag.kind }, true) : '';
    this.arEl.innerHTML = circles + arrows + preview;
  }

  showHover(moves) { this.hover = moves; this.renderArrows(); }
  clearDrawn() { if (this.drawn.arrows.length || this.drawn.circles.length) { this.drawn = { arrows: [], circles: [] }; this.renderArrows(); } }
  // wrong move: slide the piece back to `fen` and shake the board
  bounce(fen, opts = {}) {
    this.set({ fen, flip: this.flip, lastMove: opts.lastMove ?? null, legal: opts.legal ?? this.legal, arrows: opts.arrows ?? [],
      circles: opts.circles ?? [], animate: true, keepDrawn: true });
    this.root.classList.remove('shake'); void this.root.offsetWidth; this.root.classList.add('shake');
  }
  setPen(on) { this.pen = on; this.root.classList.toggle('pen', on); }

  // ---------------------------------------------------------------- pointer: moves + drawing
  bindPointer(draw) {
    const el = this.boardEl;
    el.addEventListener('contextmenu', e => e.preventDefault());
    el.addEventListener('pointerdown', e => {
      const sq = this.sqFromEvent(e);
      if (!sq) return;
      const drawing = draw && (e.button === 2 || (this.pen && e.button === 0));
      if (drawing) {
        e.preventDefault();
        const kind = e.shiftKey ? 'red' : e.altKey ? 'blue' : (e.ctrlKey || e.metaKey) ? 'yellow' : 'green';
        this.drag = { from: sq, to: sq, kind };
        el.setPointerCapture(e.pointerId);
        return;
      }
      if (e.button === 0) {
        this.clearDrawn();
        if (this.interactive) this.pick(sq);
      }
    });
    el.addEventListener('pointermove', e => {
      if (!this.drag) return;
      const sq = this.sqFromEvent(e);
      if (sq && sq !== this.drag.to) { this.drag.to = sq; this.renderArrows(); }
    });
    const end = e => {
      if (!this.drag) return;
      const { from, to, kind } = this.drag;
      this.drag = null;
      if (to === from) {
        const i = this.drawn.circles.findIndex(c => c.sq === from);
        if (i >= 0 && this.drawn.circles[i].kind === kind) this.drawn.circles.splice(i, 1);
        else { if (i >= 0) this.drawn.circles.splice(i, 1); this.drawn.circles.push({ sq: from, kind }); }
      } else if (to) {
        const i = this.drawn.arrows.findIndex(a => a.from === from && a.to === to);
        if (i >= 0 && this.drawn.arrows[i].kind === kind) this.drawn.arrows.splice(i, 1);
        else { if (i >= 0) this.drawn.arrows.splice(i, 1); this.drawn.arrows.push({ from, to, kind }); }
      }
      this.renderArrows();
    };
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', () => { this.drag = null; this.renderArrows(); });
  }

  pick(sq) {
    if (this.locked || !sq || !this.legal.length) return;
    const pcs = parseFen(this.fen);
    const turn = this.fen.split(' ')[1];
    const mine = p => p && (turn === 'w' ? p === p.toUpperCase() : p === p.toLowerCase());
    if (this.sel) {
      const cands = this.legal.filter(m => m.startsWith(this.sel + sq));
      if (cands.length) {
        const mv = cands.find(m => m.length === 4 || m.endsWith('q')) || cands[0];
        const from = this.sel;
        this.sel = null;
        this.locked = true;
        const next = { ...pcs };
        next[sq] = mv.length > 4 ? (turn === 'w' ? mv[4].toUpperCase() : mv[4]) : pcs[from];
        delete next[from];
        // castling: move the rook too so the instant preview looks right
        const p = pcs[from]?.toLowerCase();
        if (p === 'k' && Math.abs(FILES.indexOf(sq[0]) - FILES.indexOf(from[0])) === 2) {
          const r = sq[1], kingside = sq[0] === 'g';
          next[(kingside ? 'f' : 'd') + r] = next[(kingside ? 'h' : 'a') + r];
          delete next[(kingside ? 'h' : 'a') + r];
        }
        this.fen = this.toFen(next) + ' ' + this.fen.split(' ').slice(1).join(' ');
        this.lastMove = mv;
        this.renderPieces(mv); this.renderMarks();
        this.onMove?.(mv);
        return;
      }
    }
    this.sel = mine(pcs[sq]) && this.sel !== sq ? sq : null;
    this.renderMarks();
  }

  toFen(pcs) {
    let fen = '';
    for (let r = 8; r >= 1; r--) {
      let empty = 0;
      for (let f = 0; f < 8; f++) {
        const p = pcs[FILES[f] + r];
        if (p) { if (empty) fen += empty; empty = 0; fen += p; } else empty++;
      }
      if (empty) fen += empty;
      if (r > 1) fen += '/';
    }
    return fen;
  }
}

// Vertical eval bar: white's share (0-100), flipped with the board; optional label.
class EvalBar {
  constructor(el) { this.el = el; el.classList.add('evalbar'); el.innerHTML = '<div class="eb-white"></div><span class="eb-num"></span>'; }
  set(whitePct, flip, label) {
    const w = Math.max(2, Math.min(98, whitePct));
    this.el.classList.toggle('flip', flip);
    this.el.querySelector('.eb-white').style.height = w + '%';
    const n = this.el.querySelector('.eb-num');
    n.textContent = label ?? '';
    // label sits at the bottom (or top when flipped): white's end when white leads
    n.classList.toggle('on-white', w >= 50);
    n.classList.toggle('at-top', w < 50 !== flip);
  }
}

window.Board = Board;
window.EvalBar = EvalBar;
window.arrowShape = arrowShape;
