"""Puzzle pool, generated the way lichess's puzzler does it, so every puzzle is true.

Kinds:
  tactic  the side to move just got a chance (the opponent's last move threw away ≥ SWING win chances)
          and has a winning line. Every move the solver must find is an ONLY move: the best beats the
          second best by ≥ UNIQUE win chances (lichess: 0.7; a little looser here so club-level shots like
          a free piece count). The line ends when the next solver move isn't unique or the edge is gone.
  mate    the same, with a forced mate (≤ 5): every solver move unique, the line ends in checkmate.
  defend  the side to move has exactly one move that holds (they blundered in the game instead).
  quiet   positional: a quiet best move after which at most 2 moves are good (a real choice), from a
          quiet mistake in the game. Judged by win-chance loss, not one exact move.
Themes come from the SOLUTION (fork, pin, hanging piece, mate in 2 ...), never from what the game's
player did wrong, and the trainer doesn't show them until the puzzle is solved.
"""
import hashlib
import io
import json
import math
import random
import sqlite3
import threading
import time

import chess
import chess.engine
import chess.pgn

from .engine import DB

_lock = threading.Lock()
_con = sqlite3.connect(DB, check_same_thread=False)

POOL_VERSION = 3   # 3: lichess-style generation (only-move lines, themes from the solution)
if _con.execute("pragma user_version").fetchone()[0] < POOL_VERSION:
    for t in ("puzzles", "puzzle_themes", "harvested"):
        _con.execute(f"drop table if exists {t}")
    _con.execute(f"pragma user_version = {POOL_VERSION}")
_con.execute("""create table if not exists puzzles (
    id text primary key, fen text, kind text, color text, line text, themes text, phase text,
    rating int, game_id text, owner text, created real, played text, who text)""")
_con.execute("create table if not exists puzzle_themes (puzzle_id text, theme text, primary key (puzzle_id, theme))")
_con.execute("create table if not exists harvested (game_id text primary key)")
_con.execute("create table if not exists multipv (fen text primary key, depth int, data text)")
_con.commit()

DEPTH = 14
SWING = 0.45       # opponent's blunder: solver's win chances jump by this much (lichess 0.6)
UNIQUE = 0.45      # only move: best - second ≥ this (lichess 0.7)
MAX_SOLVER = 4     # longest non-mate line the solver plays
VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}

THEME_NAMES = {
    "mateIn1": "Mate in 1", "mateIn2": "Mate in 2", "mateIn3": "Mate in 3", "mateIn4": "Mate in 4",
    "mateIn5": "Mate in 5", "backRankMate": "Back-rank mate", "smotheredMate": "Smothered mate",
    "fork": "Fork", "pin": "Pin", "skewer": "Skewer", "hangingPiece": "Hanging piece",
    "discoveredAttack": "Discovered attack", "doubleCheck": "Double check", "sacrifice": "Sacrifice",
    "promotion": "Promotion", "defensiveMove": "Defensive move",
    "development": "Development", "king_safety": "King safety", "pawn_structure": "Pawn structure",
    "passive_piece": "Piece activity", "endgame_technique": "Endgame technique", "positional": "Positional",
    "mate": "Checkmate", "endgame": "Endgame", "oneMove": "One move", "short": "Short", "long": "Long",
    # lichess-only motifs
    "attraction": "Attraction", "deflection": "Deflection", "trappedPiece": "Trapped piece",
    "clearance": "Clearance", "interference": "Interference", "xRayAttack": "X-ray attack",
    "capturingDefender": "Remove the defender", "intermezzo": "In-between move", "quietMove": "Quiet move",
    "zugzwang": "Zugzwang", "exposedKing": "Exposed king", "kingsideAttack": "Kingside attack",
    "queensideAttack": "Queenside attack", "attackingF2F7": "Attack on f2/f7", "advancedPawn": "Advanced pawn",
    "underPromotion": "Underpromotion", "enPassant": "En passant", "castling": "Castling",
    "anastasiaMate": "Anastasia's mate", "arabianMate": "Arabian mate", "bodenMate": "Boden's mate",
    "doubleBishopMate": "Two-bishop mate", "dovetailMate": "Dovetail mate", "hookMate": "Hook mate",
    "killBoxMate": "Box mate", "vukovicMate": "Vukovic mate",
    "rookEndgame": "Rook endgame", "pawnEndgame": "Pawn endgame", "queenEndgame": "Queen endgame",
    "bishopEndgame": "Bishop endgame", "knightEndgame": "Knight endgame", "queenRookEndgame": "Queen and rook endgame",
}
HIDDEN = {"oneMove", "short", "long", "veryLong", "mate", "endgame", "middlegame", "opening", "crushing",
          "advantage", "equality", "master", "masterVsMaster", "superGM", "mateIn5", "kingsideAttack",
          "queensideAttack", "exposedKing", "advancedPawn", "rookEndgame", "pawnEndgame", "queenEndgame",
          "bishopEndgame", "knightEndgame", "queenRookEndgame"}   # bookkeeping, not "the idea"

# a weakness (from the player's games) → the puzzle themes that train it
TACTIC_THEMES = ["fork", "pin", "skewer", "hangingPiece", "discoveredAttack", "doubleCheck", "sacrifice", "promotion"]
# extra lichess motifs that train the same skill (we don't detect these in our own positions)
LICHESS_EXTRA = {
    "missed_tactic": ["attraction", "deflection", "trappedPiece", "capturingDefender", "xRayAttack", "clearance", "interference"],
    "allowed_tactic": ["attraction", "deflection", "trappedPiece", "capturingDefender", "intermezzo"],
    "missed_forcing": ["attraction", "deflection", "clearance", "intermezzo", "attackingF2F7"],
    "missed_free_piece": ["trappedPiece", "capturingDefender"],
    "ignored_threat": ["intermezzo"],
    "endgame_technique": ["rookEndgame", "pawnEndgame", "zugzwang"],
    "king_safety": ["exposedKing", "attackingF2F7"],
}
TAG_THEMES = {
    "hung_piece": ["defensiveMove", "hangingPiece"],
    "ignored_threat": ["defensiveMove"],
    "missed_free_piece": ["hangingPiece"],
    "allowed_fork": ["fork", "defensiveMove"], "missed_fork": ["fork"],
    "missed_pin": ["pin", "skewer"],
    "allowed_mate": ["mate", "defensiveMove"], "missed_mate": ["mate"], "back_rank": ["backRankMate", "mate"],
    "missed_tactic": TACTIC_THEMES, "allowed_tactic": TACTIC_THEMES + ["defensiveMove"],
    "missed_forcing": ["sacrifice", "discoveredAttack", "doubleCheck", "mate", "fork"],
    "development": ["development"], "king_safety": ["king_safety"], "pawn_structure": ["pawn_structure"],
    "passive_piece": ["passive_piece"], "endgame_technique": ["endgame_technique"], "positional": ["positional"],
}


def shown_themes(themes):
    return [THEME_NAMES[t] for t in themes if t in THEME_NAMES and t not in HIDDEN]


# ---------------------------------------------------------------- engine helpers

def wc(cp, mate):
    """lichess win chances, -1..1, for the side the score belongs to."""
    if mate is not None:
        return 1.0 if mate > 0 else -1.0
    if cp is None:
        return 0.0
    return 2 / (1 + math.exp(-0.00368208 * cp)) - 1


def _key(board):
    return " ".join(board.fen().split()[:4])


def multipv(eng, board, k=2):
    """Top-k moves (k ≤ 3) with scores for the side to move, cached by position."""
    key = _key(board)
    with _lock:
        row = _con.execute("select depth, data from multipv where fen=?", (key,)).fetchone()
    if row and row[0] >= DEPTH:
        return json.loads(row[1])[:k]
    infos = eng.analyse(board, chess.engine.Limit(depth=DEPTH), multipv=3)
    data = []
    for inf in infos:
        if not inf.get("pv"):
            continue
        s = inf["score"].pov(board.turn)
        data.append({"uci": inf["pv"][0].uci(), "cp": s.score(), "mate": s.mate(),
                     "pv": [m.uci() for m in inf["pv"][:6]]})
    with _lock:
        _con.execute("insert or replace into multipv values (?,?,?)", (key, DEPTH, json.dumps(data)))
        _con.commit()
    return data[:k]


def _w(x):
    return wc(x["cp"], x["mate"])


def only_move(infos):
    """lichess is_valid_attack: no alternative, or the best is far ahead of the second.
    Mate in one: fine if every move that doesn't mate is clearly worse (several mates are OK)."""
    if not infos:
        return False
    if len(infos) == 1:
        return True
    if infos[0]["mate"] == 1:
        rest = [x for x in infos if x["mate"] != 1]
        return not rest or _w(rest[0]) <= 0.6
    return _w(infos[0]) >= _w(infos[1]) + UNIQUE


def material(board, color):
    return sum(VALUE[p.piece_type] for p in board.piece_map().values() if p.color == color)


def mdiff(board, color):
    return material(board, color) - material(board, not color)


# ---------------------------------------------------------------- building lines

def cook(eng, board, mate_mode):
    """The solution line from `board` (solver = side to move): solver moves must be only moves;
    the defender plays the engine's best. Returns ucis ending on a solver move, or []."""
    b, solver, line = board.copy(), board.turn, []
    for _ in range(2 * (5 if mate_mode else MAX_SOLVER)):
        if b.turn == solver:
            infos = multipv(eng, b, 3)
            if not infos:
                break
            best = infos[0]
            if mate_mode:
                if not (best["mate"] and best["mate"] > 0) or not only_move(infos):
                    return []   # a mate puzzle stays a unique forced mate to the end
            elif (best["mate"] is None and (best["cp"] or 0) < 200) or not only_move(infos):
                break
            mv = chess.Move.from_uci(best["uci"])
            b.push(mv)
            line.append(mv.uci())
            if b.is_checkmate():
                return line
        else:
            if b.is_game_over():
                break
            infos = multipv(eng, b, 1)
            if not infos:
                break
            mv = chess.Move.from_uci(infos[0]["uci"])
            b.push(mv)
            line.append(mv.uci())
    if mate_mode:
        return []
    while line and len(line) % 2 == 0:   # end on a solver move
        line.pop()
    return line


# ---------------------------------------------------------------- themes from the solution

def _see(board, sq):
    from .review import see
    return see(board, sq)


def _is_fork(b, sq):
    """The piece on sq attacks two worthwhile targets: the king, something bigger, or something undefended."""
    p = b.piece_at(sq)
    if not p:
        return False
    hits = 0
    for t in b.attacks(sq):
        v = b.piece_at(t)
        if not v or v.color == p.color or v.piece_type == chess.PAWN:
            continue
        if v.piece_type == chess.KING or VALUE[v.piece_type] > VALUE[p.piece_type] or not b.attackers(v.color, t):
            hits += 1
    return hits >= 2


def themes_for(board, line, kind):
    solver = board.turn
    b = board.copy()
    out = set()
    start = mdiff(b, solver)
    moves = [chess.Move.from_uci(u) for u in line]
    low = 0
    for i, mv in enumerate(moves):
        mine = b.turn == solver
        piece = b.piece_at(mv.from_square)
        captured = b.piece_at(mv.to_square)
        if mine:
            # the first move just takes something that was left hanging
            if i == 0 and captured and captured.piece_type != chess.PAWN and _see(b, mv.to_square) >= VALUE[captured.piece_type]:
                out.add("hangingPiece")
            if mv.promotion:
                out.add("promotion")
        before = b.copy(stack=False)
        b.push(mv)
        if mine:
            if i >= 2:   # lichess: still down material after one of your LATER moves = you really gave it up
                low = min(low, mdiff(b, solver) - start)
            checkers = b.checkers()
            if len(checkers) >= 2:
                out.add("doubleCheck")
            elif checkers and mv.to_square not in checkers:
                out.add("discoveredAttack")
            if i < len(moves) - 1 and _is_fork(b, mv.to_square) and \
                    any(m.from_square == mv.to_square for m in moves[i + 2::2]):
                out.add("fork")   # it hits two things and the line then cashes in with that piece
            for sq, p in b.piece_map().items():   # a new pin on a piece worth ≥ 3 that the line then wins
                if p.color != solver and VALUE[p.piece_type] >= 3 and b.is_pinned(p.color, sq) and \
                        not (before.piece_at(sq) == p and before.is_pinned(p.color, sq)) and \
                        any(m.to_square == sq for m in moves[i + 2::2]):
                    out.add("pin")
            # skewer: a line piece hits the king/queen, it steps off the line, the piece behind falls
            if piece and piece.piece_type in (chess.BISHOP, chess.ROOK, chess.QUEEN) and i + 2 < len(moves):
                reply, nxt = moves[i + 1], moves[i + 2]
                tgt = b.piece_at(reply.from_square)
                if tgt and tgt.color != solver and tgt.piece_type in (chess.KING, chess.QUEEN) and \
                        reply.from_square in b.attacks(mv.to_square) and nxt.from_square == mv.to_square and \
                        reply.from_square in chess.SquareSet(chess.between(mv.to_square, nxt.to_square)):
                    out.add("skewer")
    if low <= -2 and not any(m.promotion for m in moves[::2]):
        out.add("sacrifice")
    if b.is_checkmate():
        n = (len(moves) + 1) // 2
        out |= {"mate", f"mateIn{min(n, 5)}"}
        k = b.king(b.turn)
        last = moves[-1]
        mover = b.piece_at(last.to_square)
        if chess.square_rank(k) in (0, 7) and mover and mover.piece_type in (chess.ROOK, chess.QUEEN) and \
                chess.square_rank(last.to_square) == chess.square_rank(k):
            out.add("backRankMate")
        if mover and mover.piece_type == chess.KNIGHT and all(
                b.piece_at(s) and b.piece_at(s).color == b.turn for s in chess.SquareSet(chess.BB_KING_ATTACKS[k])):
            out.add("smotheredMate")
    if kind == "defend":
        out.add("defensiveMove")
    n = (len(moves) + 1) // 2
    out.add("oneMove" if n == 1 else "short" if n == 2 else "long")
    if sum(1 for p in board.piece_map().values() if p.piece_type not in (chess.PAWN, chess.KING)) <= 4:
        out.add("endgame")
    return sorted(out)


# ---------------------------------------------------------------- harvest

def _id(fen, kind):
    return hashlib.sha1(f"{' '.join(fen.split()[:4])}|{kind}".encode()).hexdigest()[:14]


def _add(p):
    with _lock:
        _con.execute("insert or ignore into puzzles values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (p["id"], p["fen"], p["kind"], p["color"], json.dumps(p["line"]), json.dumps(p["themes"]),
                      p["phase"], p["rating"], p["game_id"], p["owner"], time.time(), p.get("played"), p.get("who")))
        for t in p["themes"]:
            _con.execute("insert or ignore into puzzle_themes values (?,?)", (p["id"], t))


def _phase(b):
    npm = sum(VALUE[p.piece_type] for p in b.piece_map().values() if p.piece_type not in (chess.PAWN, chess.KING))
    return "endgame" if npm <= 26 else "opening" if b.fullmove_number <= 12 else "middlegame"


def harvest_game(game, owner, ev_engine, users, ratings):
    """All puzzles in one game, both sides. ev_engine: coach Engine (cached single-PV evals);
    users/ratings: {chess.WHITE: ..., chess.BLACK: ...}."""
    from .motifs import quiet_cause
    pgn = chess.pgn.read_game(io.StringIO(game["pgn"]))
    if pgn is None:
        return 0
    eng = ev_engine.engine
    boards, b = [pgn.board()], pgn.board()
    moves = [nd.move for nd in pgn.mainline()]
    for mv in moves:
        b.push(mv)
        boards.append(b.copy())
    evs = [ev_engine.evaluate(x) for x in boards]
    n = 0
    for i in range(1, len(boards) - 1):
        bd, s = boards[i], boards[i].turn
        if bd.legal_moves.count() < 2:
            continue
        now, prev = wc(evs[i]["cp"], evs[i]["mate"]), -wc(evs[i - 1]["cp"], evs[i - 1]["mate"])
        after = -wc(evs[i + 1]["cp"], evs[i + 1]["mate"])   # after the move actually played here
        base = {"fen": bd.fen(), "color": "white" if s else "black", "phase": _phase(bd), "rating": ratings.get(s),
                "game_id": game["id"], "owner": owner, "who": (users.get(s) or "").lower(), "played": moves[i].uci()}
        mate_in = evs[i]["mate"]
        # 1. the opponent just blundered: a tactic or a mate for the side to move
        mate_mode = mate_in is not None and 0 < mate_in <= 5
        if prev < wc(300, None) and mdiff(bd, s) < 3 and (mate_mode or ((evs[i]["cp"] or 0) >= 200 and now >= prev + SWING)):
            line = cook(eng, bd, mate_mode)
            if line:
                kind = "mate" if mate_mode else "tactic"
                _add(dict(base, id=_id(bd.fen(), kind), kind=kind, line=line, themes=themes_for(bd, line, kind)))
                n += 1
                continue
        # 2. the side to move blundered here, but exactly one move held: defence
        if now - after >= 0.6 and now >= -0.3 and mate_in is None:
            infos = multipv(eng, bd, 3)
            if infos and infos[0]["uci"] != moves[i].uci() and only_move(infos) and _w(infos[0]) >= -0.3:
                line = [infos[0]["uci"]]
                _add(dict(base, id=_id(bd.fen(), "defend"), kind="defend", line=line,
                          themes=themes_for(bd, line, "defend")))
                n += 1
                continue
        # 3. a quiet mistake with a clear, quiet improvement: positional (for "elevate your game")
        if 0.3 <= now - after < 0.6 and -0.5 <= now <= 0.7 and evs[i]["pv"]:
            best = chess.Move.from_uci(evs[i]["pv"][0])
            if best == moves[i] or bd.is_capture(best) or bd.gives_check(best) or best.promotion:
                continue
            infos = multipv(eng, bd, 3)
            if not infos or infos[0]["uci"] != best.uci():
                continue
            if sum(1 for x in infos if _w(infos[0]) - _w(x) <= 0.12) > 2:
                continue   # many moves are fine: not a real choice
            tag, _ = quiet_cause(bd, moves[i], best, evs[i]["pv"], evs[i + 1]["pv"], s, _phase(bd))
            _add(dict(base, id=_id(bd.fen(), "quiet"), kind="quiet", line=[best.uci()],
                      themes=sorted({"positional", tag})))
            n += 1
    with _lock:
        _con.execute("insert or replace into harvested values (?)", (game["id"],))
        _con.commit()
    return n


def is_harvested(gid):
    with _lock:
        return _con.execute("select 1 from harvested where game_id=?", (gid,)).fetchone() is not None


def theme_counts():
    with _lock:
        rows = _con.execute("select theme, count(*) from puzzle_themes group by theme").fetchall()
    return dict(rows)


# ---------------------------------------------------------------- serving

def need_of(line):
    return (len(line) + 1) // 2


def difficulty(p):
    base = p.get("rating") or 1200
    b = chess.Board(p["fen"])
    first = chess.Move.from_uci(p["line"][0])
    quiet = not (b.is_capture(first) or b.gives_check(first) or first.promotion)
    # the game itself is evidence: a player of that rating found it (easier) or missed it (harder)
    found = p.get("played") == p["line"][0]
    seen = 0 if p.get("kind") == "quiet" else (-120 if found else 60)
    return int(base + seen + 140 * (need_of(p["line"]) - 1) + (160 if quiet else 0) - (80 if b.gives_check(first) else 0))


QUIET_TAGS = {"development", "king_safety", "pawn_structure", "passive_piece", "endgame_technique", "positional"}
COLS = ["id", "fen", "kind", "color", "line", "themes", "phase", "rating", "game_id", "owner", "created", "played", "who"]


def _from_lichess(r):
    themes = r["themes"]
    kind = "mate" if "mate" in themes else "defend" if "defensiveMove" in themes else "tactic"
    color = "white" if chess.Board(r["fen"]).turn else "black"
    return {"id": "li:" + r["id"], "fen": r["fen"], "kind": kind, "color": color, "line": r["line"],
            "themes": themes, "phase": None, "rating": r["rating"], "game_id": None, "owner": None,
            "created": None, "played": None, "who": None, "need": need_of(r["line"]), "difficulty": r["rating"],
            "plays": r["plays"]}


def lichess_pick(tags, target, history, n):
    """Puzzles from the lichess database (rated by real solves), nearest the target first, widening."""
    from . import lichess_db
    if not lichess_db.available():
        return []
    themes = sorted({t for tag in tags or [] for t in TAG_THEMES.get(tag, [tag]) + LICHESS_EXTRA.get(tag, [])
                     if t in THEME_NAMES or t in ("mate",)})
    if not tags:
        themes = TACTIC_THEMES + ["mate"]
    if not themes:
        return []
    seen = {k[3:] for k in history if k.startswith("pz:li:")}
    out, got = [], set()
    for width in (75, 150, 300):
        for r in lichess_db.pick(themes, target - width, target + width, n * 2, exclude={"li:" + i for i in seen}):
            if r["id"] not in got:
                got.add(r["id"])
                out.append(_from_lichess(r))
        if len(out) >= n * 2:
            break
    return out


def pick(tags, rating, history, n=12, user=None):
    """Puzzles that train these weaknesses, near the player's puzzle rating (a little above), skipping ones
    not yet due. Puzzles from the player's own games are mixed in. Below 1700 at least half are sequences."""
    themes = sorted({t for tag in tags or [] for t in TAG_THEMES.get(tag, [tag])})
    q, args = "select * from puzzles p", []
    if themes:
        q += f" where p.id in (select puzzle_id from puzzle_themes where theme in ({','.join('?' * len(themes))}))"
        args += themes
    with _lock:
        rows = _con.execute(q, args).fetchall()
    target = (rating or 1200) + 80
    now, own, fresh, due = time.time(), [], [], []
    for r in rows:
        p = dict(zip(COLS, r))
        p["line"], p["themes"] = json.loads(p["line"]), json.loads(p["themes"])
        p["need"], p["difficulty"] = need_of(p["line"]), difficulty(p)
        h = history.get("pz:" + p["id"])
        if h:
            if h["due"] <= now:
                due.append((h["due"], p))
            continue
        if user and p["who"] == user.lower():
            if p["difficulty"] >= target - 400:   # your own position, but not a trivial one
                own.append(p)
        else:
            fresh.append((abs(p["difficulty"] - target) + random.random() * 120, p))
    fresh.sort(key=lambda x: x[0])
    fresh = [p for _, p in fresh[:n * 4]]
    # due lichess puzzles come back like ours
    from . import lichess_db
    for k, h in history.items():
        if k.startswith("pz:li:") and h["due"] <= now:
            r = lichess_db.get(k[6:])
            if r:
                due.append((h["due"], _from_lichess(r)))
    tactical = [t for t in (tags or []) if t not in QUIET_TAGS]
    if tactical or not tags:
        li = lichess_pick(tactical, target, history, n)
        if li:   # rated by millions of solves: better than our estimates. Ours only fill gaps.
            fresh = li + [p for p in fresh if abs(p["difficulty"] - target) <= 150]
    if (rating or 1200) < 1700:
        multi, single = [p for p in fresh if p["need"] >= 2], [p for p in fresh if p["need"] < 2]
        fresh = []
        while multi or single:
            if multi:
                fresh.append(multi.pop(0))
            if single:
                fresh.append(single.pop(0))
    random.shuffle(own)
    out = [p for _, p in sorted(due, key=lambda x: x[0])][:n // 3]
    k = 0
    for p in own[:n // 3] + [None] * n:   # own positions interleaved with puzzles from other games
        if len(out) >= n or (p is None and k >= len(fresh)):
            break
        if p:
            out.append(p)
        if k < len(fresh):
            out.append(fresh[k])
            k += 1
    return out[:n]


def update_rating(r, difficulty, score, k=32):
    """Elo-style puzzle rating: score 1 clean solve, 0.5 solved with help, 0 shown the answer."""
    e = 1 / (1 + 10 ** ((difficulty - r) / 400))
    return round(r + k * (score - e))
