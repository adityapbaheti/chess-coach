"""Turn a game + engine evals into checked facts about the player's mistakes.

Everything here is computed by python-chess and Stockfish. The LLM later only gets these
facts, never a position to "think about".
"""
import io
import math
import re

import chess
import chess.pgn

from .engine import score_win_pct

VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
NAME = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop", chess.ROOK: "rook",
        chess.QUEEN: "queen", chess.KING: "king"}

INACCURACY, MISTAKE, BLUNDER = 10, 20, 30
VERSION = 2          # bump when tagging changes; older cached analyses are recomputed (evals stay cached)
SWING_PLIES = 6      # how deep a line may go and still count as a tactic (multi-move at club level)

# Human names for each tag. The LLM and the UI both use these.
TAGS = {
    "hung_piece": "Left a piece where it could be taken",
    "ignored_threat": "Missed the opponent's threat",
    "allowed_fork": "Walked into a fork",
    "allowed_mate": "Allowed a checkmate",
    "back_rank": "Back-rank weakness",
    "missed_mate": "Missed a checkmate",
    "missed_fork": "Missed a fork",
    "missed_pin": "Missed a pin",
    "missed_free_piece": "Missed a free piece",
    "missed_tactic": "Missed a tactic that wins material",
    "threw_advantage": "Let a winning position slip",
    "time_trouble": "Mistake under time pressure",
    "opening_mistake": "Went wrong in the opening",
    "endgame_mistake": "Went wrong in the endgame",
    "allowed_tactic": "Walked into a combination",
    "missed_forcing": "Missed a strong forcing move",
    "development": "Fell behind in development",
    "king_safety": "Loosened your own king",
    "pawn_structure": "Weakened your pawns",
    "passive_piece": "Put a piece on a worse square",
    "endgame_technique": "Endgame technique",
    "positional": "Drifted without a plan",
}

# quiet tags, split out of the old catch-all by measuring the position (positional.features)
QUIET = ("development", "king_safety", "pawn_structure", "passive_piece", "endgame_technique", "positional")
TACTICAL_TAGS = ("hung_piece", "allowed_fork", "allowed_mate", "allowed_tactic", "missed_mate", "missed_fork",
                 "missed_pin", "missed_free_piece", "missed_tactic", "missed_forcing")


def material(board, color):
    return sum(VALUE[p.piece_type] for p in board.piece_map().values() if p.color == color)


def non_pawn_material(board):
    return sum(VALUE[p.piece_type] for p in board.piece_map().values() if p.piece_type not in (chess.PAWN, chess.KING))


def phase_of(board):
    npm = non_pawn_material(board)
    if npm <= 26:
        return "endgame"
    if board.fullmove_number <= 12:
        return "opening"
    return "middlegame"


def base_seconds(time_control):
    """'600+5' → 600; daily games ('1/86400') → None."""
    if not time_control or "/" in str(time_control):
        return None
    m = re.match(r"(\d+)", str(time_control))
    return int(m.group(1)) if m else None


def line_material_swing(board, pv_uci, color, plies=5):
    """Material change for `color` after playing up to `plies` of the line from `board`."""
    b = board.copy(stack=False)
    start = material(b, color) - material(b, not color)
    for u in pv_uci[:plies]:
        mv = chess.Move.from_uci(u)
        if mv not in b.legal_moves:
            break
        b.push(mv)
    return (material(b, color) - material(b, not color)) - start


def is_fork(board_after, sq):
    """After a move landed on `sq`, does that piece attack two worthwhile targets?
    A target counts if it's the king, undefended, or worth more than the attacker."""
    piece = board_after.piece_at(sq)
    if not piece:
        return None
    targets = []
    for t in board_after.attacks(sq):
        victim = board_after.piece_at(t)
        if not victim or victim.color == piece.color:
            continue
        defended = bool(board_after.attackers(victim.color, t))
        if victim.piece_type == chess.KING or VALUE[victim.piece_type] > VALUE[piece.piece_type] or (
                not defended and victim.piece_type != chess.PAWN):
            targets.append((t, victim))
    if len(targets) >= 2:
        return {"piece": NAME[piece.piece_type], "square": chess.square_name(sq),
                "targets": [NAME[v.piece_type] + " on " + chess.square_name(t) for t, v in targets]}
    return None


def new_pins(before, after, victim_color):
    """Pieces of `victim_color` (worth ≥3) pinned in `after` that weren't in `before`."""
    out = []
    for sq, p in after.piece_map().items():
        if p.color != victim_color or VALUE[p.piece_type] < 3:
            continue
        if after.is_pinned(victim_color, sq) and not (before.piece_at(sq) == p and before.is_pinned(victim_color, sq)):
            out.append(NAME[p.piece_type] + " on " + chess.square_name(sq))
    return out


def san_line(board, pv_uci, n=6):
    b = board.copy(stack=False)
    out = []
    for u in pv_uci[:n]:
        mv = chess.Move.from_uci(u)
        if mv not in b.legal_moves:
            break
        out.append(b.san(mv))
        b.push(mv)
    return out


def mate_is_back_rank(board, pv_uci):
    b = board.copy(stack=False)
    for u in pv_uci:
        mv = chess.Move.from_uci(u)
        if mv not in b.legal_moves:
            return False
        b.push(mv)
    if not b.is_checkmate():
        return False
    k = b.king(b.turn)
    last = b.peek()
    mover = b.piece_at(last.to_square)
    return (chess.square_rank(k) in (0, 7) and mover and mover.piece_type in (chess.ROOK, chess.QUEEN)
            and chess.square_rank(last.to_square) == chess.square_rank(k))


def _line_board(board, ucis, plies):
    b = board.copy(stack=False)
    for u in ucis[:plies]:
        mv = chess.Move.from_uci(u)
        if mv not in b.legal_moves:
            break
        b.push(mv)
    return b


def quiet_cause(before, move, best, best_pv, reply_pv, me, phase):
    """Name a quiet mistake by what it measurably changed versus the engine's line, 3 plies on.
    Returns (tag, {feature: (best, played)})."""
    from .positional import features
    if best is None:
        return "positional", None
    fb = features(_line_board(before, best_pv, 3), me)
    fp = features(_line_board(before, [move.uci()] + list(reply_pv), 3), me)
    mover = before.piece_at(move.from_square)
    # scored gaps (bigger = clearer reason); thresholds keep noise out
    gaps = {}
    if phase == "opening":
        dev = fp["undeveloped"] - fb["undeveloped"]
        castles_best = before.is_castling(best) and not before.is_castling(move)
        early_queen = mover and mover.piece_type == chess.QUEEN and fp["undeveloped"] >= 2
        if dev >= 1 or castles_best or early_queen:
            gaps["development"] = 2 + dev + (1 if castles_best else 0) + (1 if early_queen else 0)
    kd = fp["king_danger"] - fb["king_danger"]
    if kd >= 2:
        gaps["king_safety"] = kd
    pw = (fp["pawn_weaknesses"] - fb["pawn_weaknesses"]) + (fb["passed_pawns"] - fp["passed_pawns"])
    if pw >= 1:
        gaps["pawn_structure"] = 1.5 * pw
    act = fb["activity"] - fp["activity"]
    if act >= 4:
        gaps["passive_piece"] = act / 3
    if phase == "endgame":
        gaps = {k: v for k, v in gaps.items() if k != "development"}
        if not gaps or max(gaps.values()) < 2:
            return "endgame_technique", None
    if not gaps:
        return "positional", None
    tag = max(gaps, key=gaps.get)
    key = {"development": "undeveloped", "king_safety": "king_danger", "pawn_structure": "pawn_weaknesses",
           "passive_piece": "activity"}[tag]
    return tag, {key: [fb[key], fp[key]]}


def opening_habits(pgn_board_moves, me):
    """Plain-rule opening habits for one side: castling move, minors still home at move 10, early queen moves."""
    b = chess.Board()
    castled, queen_early = None, 0
    home_at_10 = None
    for i, mv in enumerate(pgn_board_moves):
        if b.turn == me:
            n = b.fullmove_number
            if b.is_castling(mv) and castled is None:
                castled = n
            p = b.piece_at(mv.from_square)
            if p and p.piece_type == chess.QUEEN and n <= 6:
                queen_early += 1
        b.push(mv)
        if home_at_10 is None and b.fullmove_number > 10:
            home = chess.BB_RANK_1 if me == chess.WHITE else chess.BB_RANK_8
            home_at_10 = sum(1 for pt in (chess.KNIGHT, chess.BISHOP) for sq in b.pieces(pt, me)
                             if chess.BB_SQUARES[sq] & home)
    return {"castled": castled, "minors_home_at_10": home_at_10, "early_queen_moves": queen_early,
            "long_enough": len(pgn_board_moves) >= 24}


def move_accuracy(loss):
    return max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * loss) - 3.1669))


def analyze_game(game, engine, progress=None):
    """Return {moves: [...player's moves...], mistakes: [...], curve: [...], stats: {...}}."""
    pgn = chess.pgn.read_game(io.StringIO(game["pgn"]))
    if pgn is None:
        return None
    me = chess.WHITE if game["color"] == "white" else chess.BLACK
    base = base_seconds(game.get("time_control"))
    board = pgn.board()
    nodes = list(pgn.mainline())

    # one eval per position, side-to-move POV
    boards = [board.copy()]
    for node in nodes:
        board.push(node.move)
        boards.append(board.copy())
    evals = []
    for i, b in enumerate(boards):
        evals.append(engine.evaluate(b))
        if progress:
            progress(i + 1, len(boards))

    curve = []  # white's win% after each ply, for the sparkline
    for b, ev in zip(boards, evals):
        w = score_win_pct(ev)
        curve.append(round(w if b.turn == chess.WHITE else 100 - w, 1))

    mistakes, accs, my_moves = [], [], 0
    peak = 0.0
    for i, node in enumerate(nodes):
        before, after = boards[i], boards[i + 1]
        if before.turn != me:
            continue
        my_moves += 1
        ev_b, ev_a = evals[i], evals[i + 1]
        wb = score_win_pct(ev_b)
        wa = 100 - score_win_pct(ev_a)
        peak = max(peak, wb)
        loss = max(0.0, wb - wa)
        accs.append(move_accuracy(loss))
        if loss < INACCURACY:
            continue

        move = node.move
        best = chess.Move.from_uci(ev_b["pv"][0]) if ev_b["pv"] else None
        if best == move:
            continue
        clock = node.clock()
        tags, details = [], {}

        # --- what the opponent can now do ---
        reply_pv = ev_a["pv"]
        if ev_a["mate"] is not None and ev_a["mate"] > 0:
            tags.append("allowed_mate")
            details["mate_in"] = ev_a["mate"]
            if mate_is_back_rank(after, reply_pv):
                tags.append("back_rank")
        if reply_pv:
            reply = chess.Move.from_uci(reply_pv[0])
            swing = line_material_swing(after, reply_pv, me, SWING_PLIES)
            if after.is_capture(reply) and swing <= -2:
                victim_sq = reply.to_square
                victim = after.piece_at(victim_sq)
                if victim is None and after.is_en_passant(reply):
                    victim = chess.Piece(chess.PAWN, me)
                vname = NAME[victim.piece_type] if victim else "piece"
                tags.append("hung_piece")
                details["lost"] = f"{vname} on {chess.square_name(victim_sq)}"
                details["material_lost"] = -swing
                # was it already attacked before this move (a threat they didn't answer)?
                if victim_sq != move.to_square and before.piece_at(victim_sq) and \
                        before.attackers(not me, victim_sq) and victim_sq != move.from_square:
                    tags.append("ignored_threat")
            b2 = after.copy(stack=False)
            if reply in b2.legal_moves:
                b2.push(reply)
                f = is_fork(b2, reply.to_square)
                if f and swing <= -2:
                    tags.append("allowed_fork")
                    details["fork_against_you"] = f
            # a combination that only pays off a few moves later (not a one-move capture)
            if swing <= -2 and not any(t in tags for t in ("hung_piece", "allowed_fork", "allowed_mate")):
                tags.append("allowed_tactic")
                details["material_lost"] = -swing

        # --- what the player could have done instead ---
        if best is not None:
            best_pv = ev_b["pv"]
            if ev_b["mate"] is not None and ev_b["mate"] > 0 and not (ev_a["mate"] is not None and ev_a["mate"] < 0):
                tags.append("missed_mate")
                details["mate_in"] = ev_b["mate"]
                if mate_is_back_rank(before, best_pv):
                    tags.append("back_rank")
            gain = line_material_swing(before, best_pv, me, SWING_PLIES)
            got = line_material_swing(before, [move.uci()] + reply_pv, me, SWING_PLIES)
            if gain >= 2 and gain - got >= 2:
                b3 = before.copy(stack=False)
                b3.push(best)
                f = is_fork(b3, best.to_square)
                pins = new_pins(before, b3, not me)
                if f:
                    tags.append("missed_fork")
                    details["fork_you_missed"] = f
                elif pins:
                    tags.append("missed_pin")
                    details["pin_you_missed"] = pins
                elif before.is_capture(best) and not before.attackers(not me, best.to_square) \
                        and before.piece_at(best.to_square):
                    tags.append("missed_free_piece")
                    details["free"] = NAME[before.piece_at(best.to_square).piece_type] + " on " + \
                        chess.square_name(best.to_square)
                elif "missed_mate" not in tags:
                    tags.append("missed_tactic")
                details["material_available"] = gain

        # --- context ---
        if wb >= 70 and wa <= 50:
            tags.append("threw_advantage")
        if base and clock is not None and clock < max(15, base * 0.1):
            tags.append("time_trouble")
        phase = phase_of(before)
        if phase == "opening":
            tags.append("opening_mistake")
        elif phase == "endgame":
            tags.append("endgame_mistake")
        if not any(t in tags for t in TACTICAL_TAGS):
            if best is not None and (before.is_capture(best) or before.gives_check(best) or best.promotion) and loss >= 15:
                tags.append("missed_forcing")
            else:
                q, why = quiet_cause(before, move, best, ev_b["pv"], reply_pv, me, phase)
                tags.append(q)
                if why:
                    details["quiet"] = why

        severity = "blunder" if loss >= BLUNDER else "mistake" if loss >= MISTAKE else "inaccuracy"
        mistakes.append({
            "game_id": game["id"],
            "ply": i,
            "move_no": before.fullmove_number,
            "color": game["color"],
            "fen": before.fen(),
            "played": before.san(move),
            "played_uci": move.uci(),
            "best": before.san(best) if best else None,
            "best_uci": best.uci() if best else None,
            "best_line": san_line(before, ev_b["pv"]),
            "refutation": san_line(after, reply_pv),
            "win_before": round(wb, 1),
            "win_after": round(wa, 1),
            "loss": round(loss, 1),
            "severity": severity,
            "phase": phase,
            "clock": clock,
            "tags": tags,
            "details": details,
        })

    moves_san = []
    b = pgn.board()
    for node in nodes:
        moves_san.append(b.san(node.move))
        b.push(node.move)

    return {
        "version": VERSION,
        "game_id": game["id"],
        "opening_habits": opening_habits([n.move for n in nodes], me),
        "moves": moves_san,
        "curve": curve,
        "mistakes": mistakes,
        "stats": {
            "my_moves": my_moves,
            "accuracy": round(sum(accs) / len(accs), 1) if accs else None,
            "peak_win": round(peak, 1),
            "blunders": sum(1 for m in mistakes if m["severity"] == "blunder"),
            "mistakes": sum(1 for m in mistakes if m["severity"] == "mistake"),
            "inaccuracies": sum(1 for m in mistakes if m["severity"] == "inaccuracy"),
        },
    }
