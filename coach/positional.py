"""Positional facts, computed by python-chess, so the coach can say WHY a quiet move is better.

compare(fen, better_ucis, worse_ucis) plays both lines a couple of plies and measures what differs
for the side to move: activity, king safety, pawn structure, centre, outposts, open files,
development, loose pieces, bishop pair. Returns the biggest differences as plain-English facts.
The LLM only rewords these; it never judges the position itself.
"""
import chess

CENTER = [chess.D4, chess.E4, chess.D5, chess.E5]
VAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
NAME = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop", chess.ROOK: "rook", chess.QUEEN: "queen",
        chess.KING: "king"}


def _play(fen, ucis, plies):
    b = chess.Board(fen)
    for u in ucis[:plies]:
        m = chess.Move.from_uci(u)
        if m not in b.legal_moves:
            break
        b.push(m)
    return b


def _mobility(b, color):
    t = b.turn
    b.turn = color
    n = sum(1 for m in b.legal_moves if b.piece_type_at(m.from_square) not in (chess.PAWN, chess.KING))
    b.turn = t
    return n


def _king_danger(b, color):
    k = b.king(color)
    if k is None:
        return 0
    zone = chess.SquareSet(chess.BB_KING_ATTACKS[k]) | chess.SquareSet.from_square(k)
    attacks = sum(len(b.attackers(not color, sq)) for sq in zone)
    shield = 0
    rank_step = 8 if color == chess.WHITE else -8
    for df in (-1, 0, 1):
        f = chess.square_file(k) + df
        if 0 <= f <= 7:
            sq = k + rank_step + df
            if 0 <= sq < 64 and b.piece_at(sq) == chess.Piece(chess.PAWN, color):
                shield += 1
    return attacks - 2 * shield


def _pawn_issues(b, color):
    pawns = b.pieces(chess.PAWN, color)
    files = [chess.square_file(p) for p in pawns]
    doubled = sum(files.count(f) - 1 for f in set(files))
    isolated = sum(1 for f in files if (f - 1) not in files and (f + 1) not in files)
    return doubled + isolated


def _passed(b, color):
    n = 0
    for p in b.pieces(chess.PAWN, color):
        f, r = chess.square_file(p), chess.square_rank(p)
        ahead = range(r + 1, 8) if color == chess.WHITE else range(0, r)
        blockers = [chess.square(ff, rr) for ff in (f - 1, f, f + 1) if 0 <= ff <= 7 for rr in ahead]
        if not any(b.piece_at(s) == chess.Piece(chess.PAWN, not color) for s in blockers):
            n += 1
    return n


def _center(b, color):
    return sum(len(b.attackers(color, sq)) for sq in CENTER) + sum(
        2 for sq in CENTER if b.piece_at(sq) and b.piece_at(sq).color == color and b.piece_type_at(sq) == chess.PAWN)


def _outposts(b, color):
    """Knights/bishops on the opponent's half, defended by a pawn, that no enemy pawn can chase."""
    n = 0
    for pt in (chess.KNIGHT, chess.BISHOP):
        for sq in b.pieces(pt, color):
            r = chess.square_rank(sq)
            if (r < 4) if color == chess.WHITE else (r > 3):
                continue
            if not any(b.piece_type_at(a) == chess.PAWN for a in b.attackers(color, sq)):
                continue
            f = chess.square_file(sq)
            ahead = range(r + 1, 8) if color == chess.WHITE else range(0, r)
            if not any(b.piece_at(chess.square(ff, rr)) == chess.Piece(chess.PAWN, not color)
                       for ff in (f - 1, f + 1) if 0 <= ff <= 7 for rr in ahead):
                n += 1
    return n


def _rooks_open(b, color):
    n = 0
    for sq in b.pieces(chess.ROOK, color):
        f = chess.square_file(sq)
        own = any(chess.square_file(p) == f for p in b.pieces(chess.PAWN, color))
        if not own:
            n += 1
    return n


def _undeveloped(b, color):
    home = chess.BB_RANK_1 if color == chess.WHITE else chess.BB_RANK_8
    return sum(1 for pt in (chess.KNIGHT, chess.BISHOP) for sq in b.pieces(pt, color) if chess.BB_SQUARES[sq] & home)


def _loose(b, color):
    return sum(1 for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN) for sq in b.pieces(pt, color)
               if not b.attackers(color, sq) and b.attackers(not color, sq))


def _space(b, color):
    half = range(4, 8) if color == chess.WHITE else range(0, 4)
    return sum(1 for sq in chess.SQUARES if chess.square_rank(sq) in half and b.attackers(color, sq))


def features(b, color):
    return {
        "activity": _mobility(b, color) - _mobility(b, not color),
        "king_danger": _king_danger(b, color) - _king_danger(b, not color),
        "pawn_weaknesses": _pawn_issues(b, color) - _pawn_issues(b, not color),
        "passed_pawns": _passed(b, color) - _passed(b, not color),
        "center": _center(b, color) - _center(b, not color),
        "outposts": _outposts(b, color) - _outposts(b, not color),
        "open_file_rooks": _rooks_open(b, color),
        "undeveloped": _undeveloped(b, color),
        "loose_pieces": _loose(b, color),
        "bishop_pair": int(len(b.pieces(chess.BISHOP, color)) >= 2) - int(len(b.pieces(chess.BISHOP, not color)) >= 2),
        "space": _space(b, color) - _space(b, not color),
    }


# fact name: (weight per unit, "better" wording, "worse" wording); positive diff = better line is better
WORDS = {
    "activity": (0.25, "your pieces have more squares (more active)", "your pieces get cramped"),
    "king_danger": (-0.6, "your king stays safer", "your king gets more exposed"),
    "pawn_weaknesses": (-1.0, "your pawn structure stays healthy (no new doubled/isolated pawns)", "you get weak pawns (doubled or isolated)"),
    "passed_pawns": (1.2, "you get or keep a passed pawn", "the opponent gets a passed pawn"),
    "center": (0.35, "you control the centre", "you give up the centre"),
    "outposts": (1.0, "a piece lands on a strong outpost the opponent's pawns can't chase", "you lose a strong outpost"),
    "open_file_rooks": (0.8, "a rook gets an open file", "your rook stays stuck behind its pawns"),
    "undeveloped": (-0.8, "you get your pieces out (development)", "pieces stay at home undeveloped"),
    "loose_pieces": (-1.0, "no pieces left loose", "a piece is left loose (attacked and undefended)"),
    "bishop_pair": (1.0, "you keep the bishop pair", "you give up the bishop pair"),
    "space": (0.2, "you gain space", "you lose space"),
}


def piece_story(fen, uci):
    """Concrete detail on one move: the piece, its reach before/after, and what it now hits."""
    b = chess.Board(fen)
    mv = chess.Move.from_uci(uci)
    p = b.piece_at(mv.from_square)
    if not p:
        return None
    before = len(b.attacks(mv.from_square))
    san = b.san(mv)
    b.push(mv)
    after = len(b.attacks(mv.to_square))
    hits = [f"{NAME[b.piece_type_at(sq)]} on {chess.square_name(sq)}" for sq in b.attacks(mv.to_square)
            if b.piece_at(sq) and b.piece_at(sq).color != p.color and b.piece_type_at(sq) != chess.KING]
    eyes = [chess.square_name(sq) for sq in b.attacks(mv.to_square) if sq in CENTER]
    out = {"move": san, "piece": NAME[p.piece_type], "squares_it_reaches_before": before, "squares_it_reaches_after": after}
    if hits:
        out["now_attacks"] = hits[:3]
    if eyes:
        out["covers_centre_squares"] = eyes
    if p.piece_type == chess.ROOK and not any(chess.square_file(x) == chess.square_file(mv.to_square)
                                               for x in b.pieces(chess.PAWN, p.color)):
        out["rook_on_open_file"] = chess.FILE_NAMES[chess.square_file(mv.to_square)] + "-file"
    return out


def compare(fen, better_ucis, worse_ucis, plies=3):
    """Facts for the side to move at `fen`: what the better line gains over the worse one."""
    color = chess.Board(fen).turn
    good = features(_play(fen, better_ucis, plies), color)
    bad = features(_play(fen, worse_ucis, plies), color)
    out = []
    for k, (w, better, worse) in WORDS.items():
        d = good[k] - bad[k]
        score = d * w
        if abs(score) >= 0.9:
            out.append((score, k, better if score > 0 else worse))
    out.sort(key=lambda x: -abs(x[0]))
    gains = [t for s, k, t in out if s > 0][:3]
    costs = [t for s, k, t in out if s < 0][:1]
    res = {"better_move_gains": gains, "better_move_costs": costs, "keys": [k for s, k, t in out if s > 0][:3]}
    if better_ucis:
        res["better_move_detail"] = piece_story(fen, better_ucis[0])
    if worse_ucis:
        res["played_move_detail"] = piece_story(fen, worse_ucis[0])
    return res


def compare_sans(fen, better_sans, played_uci, reply_sans, plies=3):
    """Same as compare, taking SAN lines (as stored on mistakes)."""
    def ucis(start, sans):
        b, out = chess.Board(start), []
        for s in sans or []:
            try:
                m = b.parse_san(s)
            except ValueError:
                break
            out.append(m.uci())
            b.push(m)
        return out
    after = chess.Board(fen)
    after.push(chess.Move.from_uci(played_uci))
    return compare(fen, ucis(fen, better_sans), [played_uci] + ucis(after.fen(), reply_sans), plies)


RULES = {
    "activity": "Put pieces where they have the most squares.",
    "king_danger": "Keep your king covered before you attack.",
    "pawn_weaknesses": "Don't create pawns that can't be defended by pawns.",
    "passed_pawns": "Passed pawns must be pushed (and stopped).",
    "center": "Fight for the centre squares d4, e4, d5, e5.",
    "outposts": "Plant pieces on squares enemy pawns can't attack.",
    "open_file_rooks": "Rooks belong on open files.",
    "undeveloped": "Develop every piece before going for more.",
    "loose_pieces": "Loose pieces drop off: keep them defended.",
    "bishop_pair": "Keep the two bishops in open positions.",
    "space": "Take space when it's free.",
}
