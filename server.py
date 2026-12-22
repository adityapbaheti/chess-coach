"""Chess Coach local server: http://localhost:4242"""
import json
import re
import mimetypes
import sqlite3
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import io

import chess
import chess.engine
from coach import review as review_mod
from coach import puzzles as pool
import chess.pgn

from coach import coach, llm
from coach.engine import DB, Engine, score_win_pct
from coach.fetch import puzzle_rating, FetchError, fetch_games
from coach import levels, path as learn_path, plan as plan_mod, blundercheck
from coach.motifs import TAGS, VERSION as ANALYSIS_VERSION, analyze_game
from coach.profile import build_profile

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
PORT = 4242

# ---------------------------------------------------------------- storage

_lock = threading.Lock()
con = sqlite3.connect(DB, check_same_thread=False)
con.execute("create table if not exists games (id text primary key, owner text, data text)")
con.execute("create table if not exists analyses (game_id text primary key, data text)")
con.commit()


def owner_key(site, user):
    return f"{site}:{user.lower()}"


def save_game(owner, g):
    with _lock:
        con.execute("insert or replace into games values (?,?,?)", (g["id"], owner, json.dumps(g)))
        con.commit()


def get_game(gid):
    with _lock:
        row = con.execute("select data from games where id=?", (gid,)).fetchone()
    return json.loads(row[0]) if row else None


def get_analysis(gid):
    with _lock:
        row = con.execute("select data from analyses where game_id=?", (gid,)).fetchone()
    return json.loads(row[0]) if row else None


def save_analysis(gid, a):
    with _lock:
        con.execute("insert or replace into analyses values (?,?)", (gid, json.dumps(a)))
        con.commit()


def fresh(a):
    return bool(a) and a.get("version") == ANALYSIS_VERSION


def seed_puzzle_rating(player, site, username):
    """Puzzles are pitched at the player's PUZZLE rating (usually far above their game rating), not their
    game rating. Seed it from the site once; after that our own Elo updates take over. Re-seed while the
    player has done fewer than 15 puzzles here (the site's number is better than our early guesses)."""
    done = sum(1 for k in player.get("drills", {}) if k.startswith("pz:"))
    if player.get("train_rating_source") == "site" and done >= 15:
        return
    r, note = puzzle_rating(site, username)
    if r:
        player["train_rating"] = r
        player["train_rating_source"] = "site"
        player["train_rating_note"] = note


def peer_fn(username):
    """Peer norms for build_profile: analysed sides nearest the player's rating, not their own."""
    return lambda rating: levels.peers(con, _lock, rating, username)


def load_set(player):
    """The player's current game set + analyses (only games in player['game_ids'])."""
    games, analyses = [], {}
    for gid in player.get("game_ids", []):
        g, a = get_game(gid), get_analysis(gid)
        if g and a:
            games.append(g)
            analyses[gid] = a
    return games, analyses


# ---------------------------------------------------------------- jobs

JOBS = {}
_player_locks = {}


def player_lock(site, user):
    with _lock:
        return _player_locks.setdefault(owner_key(site, user), threading.Lock())


def run_job(job, site, username, goal, count, time_classes, replan):
    def upd(**kw):
        job.update(kw)

    try:
        with player_lock(site, username):
            player = coach.load_player(site, username)
            goal_changed = bool(goal) and goal.strip() != player.get("goal", "")
            if goal:
                player["goal"] = goal.strip()

            upd(stage="fetch", message="Downloading games")
            games = fetch_games(site, username, count, time_classes or None)
            owner = owner_key(site, username)
            for g in games:
                save_game(owner, g)

            todo = [g for g in games if not fresh(get_analysis(g["id"]))]
            upd(stage="analyse", total=len(todo), done=0,
                message=f"Analysing {len(todo)} new games" if todo else "All games already analysed")
            if todo:
                with Engine() as eng:
                    for i, g in enumerate(todo):
                        def prog(a, b, i=i):
                            job["fraction"] = (i + a / b) / len(todo)
                        a = analyze_game(g, eng, prog)
                        if a:
                            save_analysis(g["id"], a)
                        upd(done=i + 1, message=f"Analysed game {i + 1} of {len(todo)}")

            threading.Thread(target=harvest_pending, daemon=True).start()   # feed the shared puzzle pool
            threading.Thread(target=crawl, args=(site, username), daemon=True).start()   # + opponents' games, bounded
            ids = [g["id"] for g in games]
            player["game_ids"] = ids
            games, analyses = load_set(player)
            profile = build_profile(games, analyses, peer_fn(username))
            player["profile"] = profile
            player["profile_at"] = time.time()
            # leaks in the "play" stage are judged on the games played since; proven ones re-checked
            learn_path.check_games(player, games, {g["id"]: analyses.get(g["id"]) for g in games})
            seed_puzzle_rating(player, site, username)

            plan = player.get("plan")
            if not plan or goal_changed or replan:
                upd(stage="plan", message="Writing your plan")
                player["plan"] = coach.make_plan(player, profile)
                player["plan_game_ids"] = ids
            else:
                new_ids = [i for i in ids if i not in set(player.get("plan_game_ids", []))]
                if new_ids:
                    upd(stage="checkin", message=f"Checking {len(new_ids)} new games against your plan")
                    since = build_profile([g for g in games if g["id"] in new_ids], analyses, peer_fn(username))
                    ci = coach.check_in(player, since, len(new_ids))
                    player["checkins"].append(ci)
                    player["plan_game_ids"] = sorted(set(player.get("plan_game_ids", [])) | set(new_ids))
                    if ci.get("replan") and len(new_ids) >= 5:
                        upd(stage="plan", message="Rebuilding your plan")
                        player["plan"] = coach.make_plan(player, profile)
                        player["plan_game_ids"] = ids
            coach.save_player(player)
        upd(stage="done", message="Done")
    except FetchError as e:
        upd(stage="error", message=str(e))
    except Exception as e:  # keep the server alive; show something useful
        traceback.print_exc()
        upd(stage="error", message=f"Something broke while analysing: {e}")


# ---------------------------------------------------------------- drill engine

_drill_engine = None
_drill_lock = threading.Lock()


def drill_engine():
    global _drill_engine
    if _drill_engine is None:
        _drill_engine = Engine(depth=14)
    return _drill_engine


def fmt_score(score, turn):
    s = score.pov(chess.WHITE)
    if s.is_mate():
        m = s.mate()
        return ("#" if m > 0 else "#-") + str(abs(m)), None, m
    cp = s.score()
    return f"{cp / 100:+.1f}", cp, None


# ---------------------------------------------------------------- crawl: opponents' games for puzzle variety
# Bounded on purpose: depth 2, a few players per level, a few games each, a hard game budget per run,
# a 7-day memory of who was visited (no loops), politeness delays, and it yields to real analysis jobs.
CRAWL = {"opponents": 6, "games": 5, "deep_opponents": 3, "deep_games": 3, "budget": 40, "revisit_days": 7}
con.execute("create table if not exists crawled (who text primary key, at real)")
con.commit()
_crawl_lock = threading.Lock()
CRAWL_STATUS = {"running": False, "games": 0}


def _busy():
    return any(j.get("stage") not in ("done", "error") for j in JOBS.values())


def _visited(site, user):
    with _lock:
        row = con.execute("select at from crawled where who=?", (f"{site}:{user.lower()}",)).fetchone()
    return row and time.time() - row[0] < CRAWL["revisit_days"] * 86400


def _opponents(games, rating, k):
    seen, out = set(), []
    for g in sorted(games, key=lambda g: abs((g.get("opp_rating") or 0) - (rating or 0))):
        o = (g.get("opponent") or "").strip()
        if o and o.lower() not in seen and o != "?":
            seen.add(o.lower())
            out.append(o)
    return out[:k]


def crawl(site, seed_user):
    if not _crawl_lock.acquire(blocking=False):
        return
    CRAWL_STATUS.update(running=True, games=0)
    budget = CRAWL["budget"]
    try:
        with _lock:
            rows = con.execute("select data from games where owner=?", (owner_key(site, seed_user),)).fetchall()
        seed_games = [json.loads(r[0]) for r in rows]
        rating = next((g.get("my_rating") for g in seed_games if g.get("my_rating")), None)
        visited = {seed_user.lower()}
        level = [(o, CRAWL["games"]) for o in _opponents(seed_games, rating, CRAWL["opponents"])]
        for depth in (1, 2):
            nxt = []
            for user, n in level:
                if budget <= 0:
                    return
                if user.lower() in visited or _visited(site, user):
                    continue
                visited.add(user.lower())
                while _busy():
                    time.sleep(5)
                time.sleep(1.0)   # be polite to the site
                try:
                    games = fetch_games(site, user, n)[:n]
                except Exception:
                    continue
                with _lock:
                    con.execute("insert or replace into crawled values (?,?)", (f"{site}:{user.lower()}", time.time()))
                    con.commit()
                owner = f"crawl:{site}:{user.lower()}"
                todo = []
                for g in games:
                    with _lock:   # never overwrite a game a real player owns
                        con.execute("insert or ignore into games values (?,?,?)", (g["id"], owner, json.dumps(g)))
                        con.commit()
                    if not fresh(get_analysis(g["id"])):
                        todo.append(g)
                todo = todo[:budget]
                if todo:
                    with Engine(depth=12) as eng:
                        for g in todo:
                            while _busy():
                                time.sleep(5)
                            a = analyze_game(g, eng)
                            if a:
                                save_analysis(g["id"], a)
                            budget -= 1
                            CRAWL_STATUS["games"] += 1
                if depth == 1:
                    nxt += [(o, CRAWL["deep_games"]) for o in _opponents(games, rating, CRAWL["deep_opponents"])]
            level = nxt
    finally:
        CRAWL_STATUS["running"] = False
        _crawl_lock.release()
        print(f"crawl from {seed_user}: analysed {CRAWL_STATUS['games']} games", flush=True)
        harvest_pending()


_harvest_lock = threading.Lock()


def harvest_pending():
    """Turn every analysed game (both sides' mistakes) into pool puzzles. Evals are cached, so this is quick."""
    if not _harvest_lock.acquire(blocking=False):
        return
    try:
        with _lock:
            rows = con.execute("select id, owner, data from games where owner != 'import'").fetchall()
        todo = []
        for gid, owner, d in rows:
            mine = get_analysis(gid)
            if mine and (not pool.is_harvested(gid) or not fresh(mine) or not fresh(get_analysis(gid + "#opp"))):
                todo.append((gid, owner, json.loads(d)))
        if not todo:
            return
        todo.sort(key=lambda t: t[1].startswith("crawl:"))   # real players' games first, crawled ones after
        print(f"analysis refresh: {len(todo)} games", flush=True)
        with Engine(depth=12) as eng:   # ≤ the depth everything was analysed at, so evals come from cache
            for gid, owner, g in todo:
                mine = get_analysis(gid)
                if not fresh(mine):     # tagging changed: re-tag from cached evals
                    mine = analyze_game(g, eng) or mine
                    save_analysis(gid, mine)
                theirs = get_analysis(gid + "#opp")
                if not fresh(theirs):   # the opponent's side, kept for peer norms (rates by rating)
                    flipped = dict(g, color="black" if g["color"] == "white" else "white")
                    try:
                        theirs = analyze_game(flipped, eng)
                        if theirs:
                            save_analysis(gid + "#opp", theirs)
                    except Exception:
                        theirs = None
                if not pool.is_harvested(gid):
                    me = owner.split(":")[-1]
                    w = g["color"] == "white"
                    users = {chess.WHITE: me if w else g.get("opponent"), chess.BLACK: g.get("opponent") if w else me}
                    ratings = {chess.WHITE: g.get("my_rating") if w else g.get("opp_rating"),
                               chess.BLACK: g.get("opp_rating") if w else g.get("my_rating")}
                    try:
                        pool.harvest_game(g, owner, eng, users, ratings)
                    except Exception:
                        traceback.print_exc()
        print(f"puzzle pool: harvested {len(todo)} games, themes {pool.theme_counts()}", flush=True)
    finally:
        _harvest_lock.release()


def pool_size():
    with _lock:
        return con.execute("select count(*) from puzzles").fetchone()[0]


def pool_view(p, user=None):
    """A puzzle as the trainer gets it. Themes travel along but the UI shows them only after solving."""
    b = chess.Board(p["fen"])
    return {"key": "pz:" + p["id"], "fen": p["fen"], "color": p["color"], "kind": p["kind"], "line": p["line"],
            "tags": p["themes"], "themes_shown": pool.shown_themes(p["themes"]), "need": p["need"],
            "best_uci": p["line"][0], "legal": [m.uci() for m in b.legal_moves],
            "played_uci": p.get("played") if p["kind"] == "quiet" else None, "difficulty": p["difficulty"],
            "source": {"kind": "lichess" if p["id"].startswith("li:") else "pool", "rating": p["rating"],
                       "plays": p.get("plays"), "mine": bool(user) and p.get("who") == user.lower()}}


_review_engine = None
_review_lock = threading.Lock()
_comments = {}


def review_game(gid):
    global _review_engine
    g = get_game(gid)
    if not g:
        return None
    with _review_lock:
        if _review_engine is None:
            _review_engine = Engine(depth=review_mod.DEPTH)
        r = review_mod.review(gid, g["pgn"], _review_engine)
    return {"game": {k: v for k, v in g.items() if k != "pgn"}, "plies": game_plies(g), "review": r}


def import_game(text, site=None, user=None):
    """A lichess link, chess.com link to an already-fetched game, or raw PGN → stored game id."""
    import hashlib
    import urllib.request
    text = text.strip()
    m = re.search(r"lichess\.org/([A-Za-z0-9]{8})", text)
    if m:
        req = urllib.request.Request(f"https://lichess.org/game/export/{m.group(1)}?clocks=true&evals=false",
                                     headers={"User-Agent": "chess-coach/0.1 (local study tool)"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            text = resp.read().decode()
    elif "chess.com" in text:
        gid = re.search(r"/(\d{6,})", text)
        if gid:
            with _lock:
                row = con.execute("select id from games where id like ?", (f"%{gid.group(1)}%",)).fetchone()
            if row:
                return row[0]
        raise ValueError("Only chess.com games already loaded here can be opened by link. Paste the PGN instead "
                         "(on chess.com: Share, then PGN).")
    pgn = chess.pgn.read_game(io.StringIO(text))
    if pgn is None or not list(pgn.mainline_moves()):
        raise ValueError("That doesn't look like a game. Paste a lichess link or a PGN.")
    h = pgn.headers
    for side in ("White", "Black"):
        if h.get(side, "?") in ("?", ""):
            h[side] = side
    me = (user or "").lower()
    color = "black" if me and h.get("Black", "").lower() == me else "white"
    gid = "import:" + hashlib.sha1(text.encode()).hexdigest()[:12]
    res = h.get("Result", "*")
    result = "draw" if res == "1/2-1/2" else "win" if (res == "1-0") == (color == "white") and res != "*" else "loss"
    g = {"id": gid, "site": "lichess" if "lichess" in h.get("Site", "") else "pgn", "url": h.get("Site", ""), "pgn": text,
         "color": color, "opponent": h.get("Black" if color == "white" else "White", "?"),
         "me": h.get(color.capitalize(), "?"),
         "my_rating": int(h.get(f"{color.capitalize()}Elo", 0) or 0) or None,
         "opp_rating": int(h.get(f"{'Black' if color == 'white' else 'White'}Elo", 0) or 0) or None,
         "result": result, "how": h.get("Termination", ""), "time_class": "", "time_control": h.get("TimeControl", ""),
         "end_time": 0, "opening": h.get("Opening", "")}
    with _lock:
        con.execute("insert or replace into games values (?,?,?)", (gid, "import", json.dumps(g)))
        con.commit()
    return gid


def explore(fen, multipv=3, depth=16):
    """Top engine lines from a position, for the Explore tab. White-POV scores."""
    board = chess.Board(fen)
    out = {"fen": board.fen(), "turn": "w" if board.turn else "b", "legal": [m.uci() for m in board.legal_moves],
           "over": board.is_game_over(), "lines": []}
    if board.is_game_over():
        out["result"] = board.result()
        return out
    with _drill_lock:
        infos = drill_engine().engine.analyse(board, chess.engine.Limit(depth=depth), multipv=multipv)
    for info in infos:
        pv = info.get("pv", [])[:10]
        text, cp, mate = fmt_score(info["score"], board.turn)
        b, sans, fens = board.copy(), [], []
        for mv in pv:
            sans.append(b.san(mv))
            b.push(mv)
            fens.append(b.fen())
        out["lines"].append({"score": text, "cp": cp, "mate": mate, "san": sans, "uci": [m.uci() for m in pv], "fens": fens})
    if infos and infos[0].get("pv"):   # the plan reads the top line: no extra engine time
        s = infos[0]["score"].pov(board.turn)
        out["plan"] = plan_mod.ideas(board, out["lines"][0]["uci"], score_win_pct({"cp": s.score(), "mate": s.mate()}))
    return out


def find_mistake(gid, ply):
    a = get_analysis(gid)
    if not a:
        return None
    return next((m for m in a["mistakes"] if m["ply"] == ply), None)


# ---------------------------------------------------------------- views

def sans_to_ucis(fen, sans, fens=False):
    b = chess.Board(fen)
    out, fs = [], []
    for san in sans:
        try:
            mv = b.parse_san(san)
        except ValueError:
            break
        out.append(mv.uci())
        b.push(mv)
        fs.append(b.fen())
    return (out, fs) if fens else out


def enrich(m):
    """Add UCI versions of the engine lines so the board can draw them."""
    after = chess.Board(m["fen"])
    after.push_uci(m["played_uci"])
    bu, bf = sans_to_ucis(m["fen"], m["best_line"], fens=True)
    ru, rf = sans_to_ucis(after.fen(), m["refutation"], fens=True)
    return dict(m, best_line_uci=bu, best_line_fens=bf, refutation_uci=ru, refutation_fens=rf, after_fen=after.fen())


def game_plies(g):
    pgn = chess.pgn.read_game(io.StringIO(g["pgn"]))
    b = pgn.board()
    out = [{"fen": b.fen(), "san": None, "uci": None}]
    for node in pgn.mainline():
        san = b.san(node.move)
        b.push(node.move)
        out.append({"fen": b.fen(), "san": san, "uci": node.move.uci(), "clock": node.clock()})
    return out


def game_summary(g, a):
    return {"id": g["id"], "url": g["url"], "opponent": g["opponent"], "opp_rating": g["opp_rating"],
            "my_rating": g["my_rating"], "color": g["color"], "result": g["result"], "opening": g["opening"],
            "time_class": g["time_class"], "end_time": g["end_time"], **a["stats"]}


def player_view(site, user):
    player = coach.load_player(site, user)
    games, analyses = load_set(player)
    summaries = sorted([game_summary(g, analyses[g["id"]]) for g in games], key=lambda s: -(s["end_time"] or 0))
    drills = coach.next_drills(player, analyses, 1)
    gmap = {g["id"]: g for g in games}
    moments = [dict(enrich(m), opponent=gmap[gid]["opponent"], opening=gmap[gid]["opening"], end_time=gmap[gid]["end_time"])
               for gid, a in analyses.items() for m in a["mistakes"] if m["loss"] >= 15]
    moments.sort(key=lambda m: -m["loss"])
    return {
        "moments": moments[:80],
        "site": site, "username": user, "goal": player["goal"], "plan": player.get("plan"),
        "checkins": player["checkins"], "chat": player["chat"][-20:], "profile": player.get("profile"),
        "profile_at": player.get("profile_at"), "games": summaries, "tags": TAGS,
        "drill_stats": {"seen": len(player["drills"]), "solved": sum(1 for h in player["drills"].values() if h["streak"] > 0),
                        "available": len(coach.drill_candidates(analyses, player.get("plan"))),
                        "next": bool(drills)},
    }


def judge(fen, uci, threshold=6):
    """Is `uci` good enough here? Engine-judged, for puzzles and play-on."""
    b = chess.Board(fen)
    mv = chess.Move.from_uci(uci)
    if mv not in b.legal_moves:
        raise ValueError("That move isn't legal here.")
    with _drill_lock:
        eng = drill_engine()
        ev_b = eng.evaluate(b)
        after = b.copy()
        after.push(mv)
        ev_a = eng.evaluate(after)
    wb = score_win_pct(ev_b)
    wa = 100 - score_win_pct(ev_a)
    best = chess.Move.from_uci(ev_b["pv"][0]) if ev_b["pv"] else None
    loss = max(0.0, wb - wa)
    ok = after.is_checkmate() or mv == best or loss <= threshold
    reply_line = []
    bb = after.copy()
    for u in ev_a["pv"][:4]:
        m2 = chess.Move.from_uci(u)
        if m2 not in bb.legal_moves:
            break
        reply_line.append(bb.san(m2))
        bb.push(m2)
    rep = chess.Move.from_uci(ev_a["pv"][0]) if ev_a["pv"] else None
    captured = None
    if rep and after.is_capture(rep) and after.piece_at(rep.to_square):
        from coach.motifs import NAME
        captured = NAME[after.piece_at(rep.to_square).piece_type]
    best_line, bl = [], b.copy()
    for u in ev_b["pv"][:6]:
        m3 = chess.Move.from_uci(u)
        if m3 not in bl.legal_moves:
            break
        best_line.append(bl.san(m3))
        bl.push(m3)
    # material change for the mover after their move + the punishing line (pawns), so the coach can't call a trade a win
    VAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
    me = b.turn
    mat = lambda bd: sum(v * (len(bd.pieces(p, me)) - len(bd.pieces(p, not me))) for p, v in VAL.items())
    end = after.copy()
    for u in ev_a["pv"][:4]:
        m4 = chess.Move.from_uci(u)
        if m4 not in end.legal_moves:
            break
        end.push(m4)
    return {
        "material_change": mat(end) - mat(b),
        "ok": ok, "fen": b.fen(), "turn": "w" if b.turn else "b", "your_san": b.san(mv), "uci": uci,
        "fen_after": after.fen(), "legal_after": [m.uci() for m in after.legal_moves],
        "over": after.is_game_over(), "result": after.result() if after.is_game_over() else None,
        "check": after.is_check(), "win_before": round(wb, 1), "win_after": round(wa, 1), "loss": round(loss, 1),
        "best_uci": best.uci() if best else None, "best_san": b.san(best) if best else None, "best_line": best_line,
        "reply_uci": rep.uci() if rep else None, "reply_line": reply_line, "reply_captures": captured,
        "reply_mates": ev_a["mate"] is not None and ev_a["mate"] > 0 and ev_a["mate"] <= 2,
        "exact": mv == best,
    }


def engine_reply(fen, uci=None):
    """The defender's move: the puzzle's own line when the solver is on it (uci), else Stockfish."""
    b = chess.Board(fen)
    if b.is_game_over():
        return {"over": True, "result": b.result(), "fen": b.fen(), "legal": []}
    mv = chess.Move.from_uci(uci) if uci else None
    if mv is None or mv not in b.legal_moves:
        with _drill_lock:
            ev = drill_engine().evaluate(b)
        mv = chess.Move.from_uci(ev["pv"][0])
    san = b.san(mv)
    b.push(mv)
    if not b.is_game_over():   # warm the cache while the player thinks, so judging their move is quick
        def warm(fen=b.fen()):
            with _drill_lock:
                drill_engine().evaluate(chess.Board(fen))
        threading.Thread(target=warm, daemon=True).start()
    return {"uci": mv.uci(), "san": san, "fen": b.fen(), "legal": [m.uci() for m in b.legal_moves],
            "check": b.is_check(), "over": b.is_game_over(), "result": b.result() if b.is_game_over() else None}


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    server_version = "ChessCoach/0.1"

    def log_message(self, fmt, *args):
        if "/api/job" not in str(args[0] if args else ""):
            super().log_message(fmt, *args)

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/api/demo":
                # The Opera Game, Morphy vs Duke Karl / Count Isouard, Paris 1858 (public domain)
                pgn = "1.e4 e5 2.Nf3 d6 3.d4 Bg4 4.dxe5 Bxf3 5.Qxf3 dxe5 6.Bc4 Nf6 7.Qb3 Qe7 8.Nc3 c6 9.Bg5 b5 " \
                      "10.Nxb5 cxb5 11.Bxb5+ Nbd7 12.O-O-O Rd8 13.Rxd7 Rxd7 14.Rd1 Qe6 15.Bxd7+ Nxd7 16.Qb8+ Nxb8 17.Rd8# 1-0"
                return self.send_json(game_plies({"pgn": pgn}))
            if u.path == "/api/status":
                return self.send_json({"llm": llm.status(), "pool": pool_size(),
                                       "crawl": CRAWL_STATUS})
            if u.path == "/api/job":
                job = JOBS.get(q.get("id"))
                return self.send_json(job or {"stage": "error", "message": "Unknown job"}, 200 if job else 404)
            if u.path == "/api/player":
                return self.send_json(player_view(q["site"], q["user"]))
            if u.path == "/api/players":
                out = []
                for p in sorted(coach.PLAYERS.glob("*.json"), key=lambda p: -p.stat().st_mtime):
                    d = json.loads(p.read_text())
                    out.append({"site": d["site"], "username": d["username"], "goal": d.get("goal", "")})
                return self.send_json(out)
            if u.path == "/api/review":
                r = review_game(q["id"])
                return self.send_json(r) if r else self.send_json({"error": "Game not found"}, 404)
            if u.path == "/api/game":
                g, a = get_game(q["id"]), get_analysis(q["id"])
                if not g or not a:
                    return self.send_json({"error": "Game not found"}, 404)
                a = dict(a, mistakes=[enrich(m) for m in a["mistakes"]])
                return self.send_json({"game": {k: v for k, v in g.items() if k != "pgn"}, "analysis": a,
                                       "plies": game_plies(g)})
            if u.path == "/api/puzzles/themes":
                return self.send_json(pool.theme_counts())
            if u.path == "/api/learn":
                with player_lock(q["site"], q["user"]):
                    player = coach.load_player(q["site"], q["user"])
                    n = len(learn_path._proof(player))
                    v = learn_path.view(player)
                    k = len(player.get("sessions", []))
                    v["session"] = learn_path.session(player, v)
                    if len(learn_path._proof(player)) != n or len(player["sessions"]) != k:   # new game target / new session
                        coach.save_player(player)
                return self.send_json(v)
            if u.path == "/api/blundercheck":
                player = coach.load_player(q["site"], q["user"])
                games, analyses = load_set(player)
                seen = (player.get("blundercheck") or {}).get("seen", [])
                return self.send_json({"items": blundercheck.pick(games, analyses, int(q.get("n", 5)), seen),
                                       "habit": blundercheck.HABIT})
            if u.path == "/api/drills":
                player = coach.load_player(q["site"], q["user"])
                tags = [t for t in q.get("tags", "").split(",") if t]
                rating = player.get("train_rating") or (player.get("profile") or {}).get("rating_now")
                picked = pool.pick(tags, rating, player["drills"], 12, user=q["user"])
                if len(picked) < 4 and tags:   # thin theme: fill with other puzzles that train the same skill family
                    more = pool.pick(["missed_tactic"], rating, player["drills"], 12 - len(picked), user=q["user"])
                    picked += [p for p in more if p["id"] not in {x["id"] for x in picked}]
                return self.send_json([pool_view(p, q["user"]) for p in picked])
            return self.static(u.path)
        except KeyError as e:
            return self.send_json({"error": f"Missing parameter {e}"}, 400)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({"error": str(e)}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        try:
            d = self.body()
            if u.path == "/api/start":
                user = (d.get("username") or "").strip()
                if not user:
                    return self.send_json({"error": "Type a username first."}, 400)
                site = d.get("site") if d.get("site") in ("chesscom", "lichess") else "chesscom"
                count = max(5, min(100, int(d.get("count") or 30)))
                jid = uuid.uuid4().hex[:10]
                JOBS[jid] = {"id": jid, "stage": "queued", "message": "Starting", "site": site, "username": user,
                             "done": 0, "total": 0, "fraction": 0}
                threading.Thread(target=run_job, daemon=True,
                                 args=(JOBS[jid], site, user, d.get("goal", ""), count, d.get("time_classes"),
                                       bool(d.get("replan")))).start()
                return self.send_json({"job": jid})
            if u.path == "/api/explain":
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                    m = find_mistake(d["game_id"], int(d["ply"]))
                    if not m:
                        return self.send_json({"error": "That move isn't in the analysis."}, 404)
                    out = coach.explain(player, get_game(d["game_id"]) or {}, m)
                    coach.save_player(player)
                return self.send_json(out)
            if u.path == "/api/drill":
                gid, ply = d["key"].rsplit(":", 1)
                m = find_mistake(gid, int(ply))
                if not m:
                    return self.send_json({"error": "Drill not found"}, 404)
                board = chess.Board(m["fen"])
                mv = chess.Move.from_uci(d["move"])
                if mv not in board.legal_moves:
                    return self.send_json({"error": "That move isn't legal here."}, 400)
                your_san = board.san(mv)
                if mv.uci() == m["best_uci"]:
                    solved, close = True, False
                else:
                    board.push(mv)
                    with _drill_lock:
                        ev = drill_engine().evaluate(board)
                    yours = 100 - score_win_pct(ev)
                    solved = yours >= m["win_before"] - 4 and mv.uci() != m["played_uci"]
                    close = solved
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                    h = coach.record_drill(player, d["key"], solved)
                    coach.save_player(player)
                return self.send_json({"solved": solved, "also_good": close, "your_move": your_san,
                                       "best": m["best"], "best_uci": m["best_uci"], "best_line": m["best_line"],
                                       "played": m["played"], "streak": h["streak"]})
            if u.path == "/api/explore":
                return self.send_json(explore(d["fen"], min(5, int(d.get("multipv", 3)))))
            if u.path == "/api/move":
                b = chess.Board(d["fen"])
                mv = chess.Move.from_uci(d["uci"])
                if mv not in b.legal_moves:
                    return self.send_json({"error": "That move isn't legal here."}, 400)
                san = b.san(mv)
                b.push(mv)
                return self.send_json({"fen": b.fen(), "san": san, "uci": mv.uci(), "check": b.is_check(),
                                       "legal": [m.uci() for m in b.legal_moves]})
            if u.path == "/api/crawl":
                threading.Thread(target=crawl, args=(d["site"], d["user"]), daemon=True).start()
                return self.send_json({"ok": True})
            if u.path == "/api/review/import":
                try:
                    return self.send_json({"id": import_game(d["text"], d.get("site"), d.get("user"))})
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
                except Exception:
                    return self.send_json({"error": "Couldn't download that game. Check the link, or paste the PGN."}, 400)
            if u.path == "/api/review/comment":
                key = (d["id"], int(d["ply"]))
                if key not in _comments:
                    r = review_game(d["id"])
                    m = r["review"]["moves"][key[1] - 1]
                    _comments[key] = coach.review_comment(r["plies"][key[1] - 1]["fen"], m)
                text, provider = _comments[key]
                return self.send_json({"say": text, "provider": provider})
            if u.path == "/api/train/judge":
                try:
                    return self.send_json(judge(d["fen"], d["uci"], float(d.get("threshold", 6))))
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 400)
            if u.path == "/api/train/reply":
                return self.send_json(engine_reply(d["fen"], d.get("uci")))
            if u.path == "/api/train/coach":
                j = judge(d["fen"], d["uci"])
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                text, provider = coach.correct(player, j, bool(d.get("reveal")), d.get("tag"))
                return self.send_json({"say": text, "provider": provider, "reply_uci": j["reply_uci"],
                                       "best_uci": j["best_uci"], "best_san": j["best_san"]})
            if u.path == "/api/train/result":
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                    h = coach.record_drill(player, d["key"], bool(d.get("solved")), bool(d.get("hinted")))
                    old = player.get("train_rating") or (player.get("profile") or {}).get("rating_now") or 1200
                    score = 0.0 if not d.get("solved") else 0.5 if d.get("hinted") else 1.0
                    player["train_rating"] = pool.update_rating(old, d.get("difficulty") or old, score)
                    learn, event = learn_path.record(player, d.get("unit"), bool(d.get("solved")), bool(d.get("hinted")))
                    coach.save_player(player)
                return self.send_json({"streak": h["streak"], "due": h["due"], "rating": player["train_rating"],
                                       "delta": player["train_rating"] - old, "learn": learn, "event": event})
            if u.path == "/api/blundercheck/result":
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                    bcs = player.setdefault("blundercheck", {"seen": [], "results": []})
                    bcs["seen"] = (bcs["seen"] + [d["key"]])[-300:]
                    bcs["results"] = (bcs["results"] + [bool(d.get("right"))])[-50:]
                    coach.save_player(player)
                r = bcs["results"]
                return self.send_json({"right": sum(r), "of": len(r)})
            if u.path == "/api/learn/focus":
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                    learn_path.set_fix(player, d.get("tags") or [])
                    coach.save_player(player)
                return self.send_json(learn_path.view(player))
            if u.path == "/api/train/why":
                worse = None
                if d.get("played_uci"):
                    b = chess.Board(d["fen"])
                    b.push(chess.Move.from_uci(d["played_uci"]))
                    with _drill_lock:
                        ev = drill_engine().evaluate(b)
                    worse = [d["played_uci"]] + ev["pv"][:3]
                return self.send_json(coach.why(d["fen"], d["line"], d.get("themes") or [], worse))
            if u.path == "/api/train/nudge":
                return self.send_json({"say": coach.NUDGE.get(d.get("tag"), "Look for checks, captures and threats.")})
            if u.path == "/api/chat":
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                    out = coach.chat(player, player.get("profile"), d["message"][:2000])
                    coach.save_player(player)
                return self.send_json(out)
            if u.path == "/api/goal":
                with player_lock(d["site"], d["user"]):
                    player = coach.load_player(d["site"], d["user"])
                    player["goal"] = d["goal"].strip()
                    if player.get("profile"):
                        player["plan"] = coach.make_plan(player, player["profile"])
                        player["plan_game_ids"] = player.get("game_ids", [])
                    coach.save_player(player)
                return self.send_json({"plan": player.get("plan")})
            if u.path == "/api/settings":
                llm.save_config(**{k: v.strip() for k, v in d.items() if isinstance(v, str)})
                return self.send_json({"llm": llm.status(), "pool": pool_size(),
                                       "crawl": CRAWL_STATUS})
            return self.send_json({"error": "Not found"}, 404)
        except KeyError as e:
            return self.send_json({"error": f"Missing field {e}"}, 400)
        except Exception as e:
            traceback.print_exc()
            return self.send_json({"error": str(e)}, 500)

    def static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        f = (PUBLIC / path.lstrip("/")).resolve()
        if PUBLIC not in f.parents or not f.is_file():
            f = PUBLIC / "index.html"  # single-page app
        body = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Chess Coach on http://localhost:{PORT}")
    threading.Thread(target=harvest_pending, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
