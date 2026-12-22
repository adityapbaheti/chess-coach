"""Positional plans: what the position asks for, confirmed by the engine's own line.

Two steps, both python-chess, no LLM:
  1. facts about the position for the side to move: open files, outposts, pawn breaks, pawn majorities,
     weak enemy pawns, the worst piece, undeveloped pieces, the enemy king's shelter;
  2. walk Stockfish's best line (the PV Explore already has) and keep only the ideas the engine actually
     pursues in its next few moves. The move shown for an idea is always the engine's move.

So a plan here is "Stockfish's line, explained in the words a coach uses for it". An idea the engine
doesn't pursue is never shown, however textbook it sounds.
"""
import chess

from .positional import NAME

MY_MOVES = 4          # how many of the side's own moves in the PV we read
WINGS = (("queenside", range(0, 3)), ("centre", range(3, 5)), ("kingside", range(5, 8)))


def _rel_rank(sq, color):
    r = chess.square_rank(sq)
    return r if color == chess.WHITE else 7 - r


def _pawns(b, color):
    return b.pieces(chess.PAWN, color)


def open_files(b, color):
    """Files with none of my pawns: fully open (no pawns) or half-open (only theirs)."""
    mine = {chess.square_file(p) for p in _pawns(b, color)}
    theirs = {chess.square_file(p) for p in _pawns(b, not color)}
    return {f: ("open" if f not in theirs else "half-open") for f in range(8) if f not in mine}


def outposts(b, color):
    """Squares on their half (my 4th-6th rank) defended by my pawn that no enemy pawn can ever attack."""
    out = set()
    for sq in chess.SQUARES:
        rr = _rel_rank(sq, color)
        if not 3 <= rr <= 5:
            continue
        p = b.piece_at(sq)
        if p and p.piece_type == chess.PAWN:
            continue
        if not any(b.piece_type_at(a) == chess.PAWN for a in b.attackers(color, sq)):
            continue
        f = chess.square_file(sq)
        chasers = [e for e in _pawns(b, not color) if abs(chess.square_file(e) - f) == 1 and _rel_rank(e, color) > rr]
        if not chasers:
            out.add(sq)
    return out


def weak_pawns(b, color):
    """Their isolated pawns that no pawn defends: targets for me."""
    them = not color
    files = [chess.square_file(p) for p in _pawns(b, them)]
    out = set()
    for p in _pawns(b, them):
        f = chess.square_file(p)
        if (f - 1) not in files and (f + 1) not in files:
            if not any(b.piece_type_at(a) == chess.PAWN for a in b.attackers(them, p)):
                out.add(p)
    return out


def majority(b, color):
    """Wings where I have more pawns than they do (a passed pawn can be made there)."""
    out = []
    for name, files in WINGS:
        if name == "centre":
            continue
        mine = sum(1 for p in _pawns(b, color) if chess.square_file(p) in files)
        theirs = sum(1 for p in _pawns(b, not color) if chess.square_file(p) in files)
        if mine > theirs and mine >= 2:
            out.append((name, files))
    return out


def _safe_mobility(b, sq):
    """Squares a piece can go to that no enemy pawn attacks (ignores whose turn it is)."""
    p = b.piece_at(sq)
    n = 0
    for to in b.attacks(sq):
        occ = b.piece_at(to)
        if occ and occ.color == p.color:
            continue
        if any(b.piece_type_at(a) == chess.PAWN for a in b.attackers(not p.color, to)):
            continue
        n += 1
    return n


def worst_piece(b, color):
    """The minor piece or rook with the fewest safe squares, if it's genuinely bad (outside the opening)."""
    if b.fullmove_number <= 12:
        return None
    cands = []
    for pt, bad in ((chess.KNIGHT, 2), (chess.BISHOP, 2), (chess.ROOK, 2)):
        for sq in b.pieces(pt, color):
            m = _safe_mobility(b, sq)
            if m <= bad:
                cands.append((m, sq))
    return min(cands)[1] if cands else None


def _home(color):
    return chess.BB_RANK_1 if color == chess.WHITE else chess.BB_RANK_8


def undeveloped(b, color):
    return {sq for pt in (chess.KNIGHT, chess.BISHOP) for sq in b.pieces(pt, color) if chess.BB_SQUARES[sq] & _home(color)}


def is_break(b, move):
    """A pawn move that makes contact: it attacks an enemy pawn, can be taken by one, or takes one."""
    if b.piece_type_at(move.from_square) != chess.PAWN:
        return False
    color = b.turn
    if b.piece_type_at(move.to_square) == chess.PAWN:
        return True
    a = b.copy(stack=False)
    a.push(move)
    to = move.to_square
    hits = any(a.piece_at(s) == chess.Piece(chess.PAWN, not color) for s in a.attacks(to))
    hit_by = any(a.piece_type_at(s) == chess.PAWN for s in a.attackers(not color, to))
    return hits or hit_by


def king_zone(b, color):
    k = b.king(color)
    return chess.SquareSet(chess.BB_KING_ATTACKS[k]) | chess.SquareSet.from_square(k) if k is not None else chess.SquareSet()


def _wing_of(f):
    return next(name for name, files in WINGS if f in files)


def _tactic(board, pv):
    """If the engine's line wins ≥ 2 points of material or mates within 6 plies, name it as a tactic."""
    from .review import line_facts
    if not pv:
        return None
    f = line_facts(board, pv, n=6)
    if not (f["mate"] or f["net"] >= 2):
        return None
    mv = chess.Move.from_uci(pv[0])
    VAL = {"pawn": 1, "knight": 3, "bishop": 3, "rook": 5, "queen": 9}
    big = max(f["took"], key=lambda t: VAL.get(t, 0)) if f["took"] else None
    what = "mates" if f["mate"] else f"wins a {big}" if big and VAL.get(big, 0) >= 3 and f["net"] >= 3 else "wins material"
    return {"kind": "tactic", "text": f"Tactic first: the forcing line {what}. Look at checks and captures.",
            "san": board.san(mv), "uci": pv[0], "at": 0, "squares": []}


def ideas(board, pv, win=None):
    """Plan ideas for the side to move, each tied to an engine move in `pv` (list of uci, engine's best line).

    Returns {"side", "stance", "ideas": [{"kind", "text", "san", "uci", "at", "squares"}]} with at most 3 ideas,
    in the order the engine plays them. `win` = win% for the side to move (for the one-line stance)."""
    b0 = board.copy(stack=False)
    me = b0.turn
    files = open_files(b0, me)
    posts = outposts(b0, me)
    targets = weak_pawns(b0, me)
    majors = majority(b0, me)
    worst = worst_piece(b0, me)
    home = undeveloped(b0, me)
    zone = king_zone(b0, not me)
    opening = b0.fullmove_number <= 12

    found, seen = [], set()
    tactic = _tactic(b0, pv)
    if tactic:   # the line just wins something: that's a tactic, not a plan. Say so and stop.
        return {"side": "white" if me == chess.WHITE else "black", "stance": None, "ideas": [tactic]}

    def add(kind, text, mv, at, b, squares=()):
        if kind in seen:
            return
        seen.add(kind)
        found.append({"kind": kind, "text": text, "san": b.san(mv), "uci": mv.uci(), "at": at,
                      "squares": [chess.square_name(s) for s in squares]})

    b = b0.copy(stack=False)
    tracked = worst   # follow the worst piece as the line moves it
    mine = 0
    for i, u in enumerate(pv):
        mv = chess.Move.from_uci(u)
        if mv not in b.legal_moves:
            break
        if b.turn != me:
            if tracked is not None and mv.to_square == tracked:
                tracked = None   # it was captured
            b.push(mv)
            continue
        mine += 1
        if mine > MY_MOVES:
            break
        pt = b.piece_type_at(mv.from_square)
        to, fr = mv.to_square, mv.from_square
        after = b.copy(stack=False)
        after.push(mv)
        reach, reach_before = after.attacks(to), b.attacks(fr)
        tset = chess.SquareSet(targets)
        capture = b.is_capture(mv)   # captures are trades or tactics, never the "plan" (except pawn breaks / weak pawns)
        fname = "abcdefgh"[chess.square_file(to)]
        if b.is_castling(mv):
            add("king_safety", "Castle: get your king out of the centre.", mv, i, b)
        elif opening and fr in home and pt in (chess.KNIGHT, chess.BISHOP):
            add("develop", f"Develop: bring the {NAME[pt]} out.", mv, i, b)
        elif pt == chess.ROOK and not capture and chess.square_file(to) in files and chess.square_file(fr) != chess.square_file(to):
            add("rook_file", f"Rook to the {files[chess.square_file(to)]} {fname}-file.", mv, i, b, [to])
        elif pt in (chess.KNIGHT, chess.BISHOP) and not capture and to in posts:
            add("outpost", f"{NAME[pt].capitalize()} to {chess.square_name(to)}: an outpost no pawn can chase it from.", mv, i, b, [to])
        elif tracked is not None and fr == tracked and not capture:
            add("worst_piece", f"Improve your worst piece, the {NAME[pt]} on {chess.square_name(fr)}.", mv, i, b, [fr])
        elif pt == chess.PAWN and is_break(b, mv):
            add("break", f"Pawn break on the {_wing_of(chess.square_file(fr))}: open lines for your pieces.", mv, i, b, [to])
        elif pt == chess.PAWN and any(chess.square_file(fr) in fl for _, fl in majors):
            wing = next(n for n, fl in majors if chess.square_file(fr) in fl)
            add("majority", f"Push your {wing} majority to make a passed pawn.", mv, i, b, [to])
        elif to in targets or (pt != chess.PAWN and (reach & tset) and not (reach_before & tset)):
            t = to if to in targets else next(iter(reach & tset))
            add("target", f"Go after the weak pawn on {chess.square_name(t)}.", mv, i, b, [t])
        elif pt not in (chess.PAWN, chess.KING) and not capture and len(reach & zone) >= 2 and len(reach_before & zone) < 2:
            add("attack_king", "Bring another piece toward their king.", mv, i, b)
        if tracked is not None and fr == tracked:
            tracked = to
        b.push(mv)

    found.sort(key=lambda x: x["at"])
    stance = None
    if win is not None:
        if win >= 85:
            stance = "You're winning: trade pieces and keep it simple."
        elif win <= 15:
            stance = "You're losing: keep pieces on and set problems."
    return {"side": "white" if me == chess.WHITE else "black", "stance": stance, "ideas": found[:3]}
