"""Blunder check: "you're about to play this move. Safe or blunder?", on the player's own moves.

Built only from stored analyses (no new engine time):
  blunder  one of their moves that lost ≥ BLUNDER win% to a tactic, with the engine's refutation stored;
  safe     one of their moves that lost < SAFE win% in a TENSE position (after it, the opponent has a
           check or a capture), so "safe" is a real judgement, not a gimme. Never a capture or a book move.
If they call it a blunder correctly, they then have to find the punishing reply on the board (the
reply is the engine's refutation; another reply is accepted if the engine rates it as good).
The habit this trains: before you move, look at their checks and captures after your move.
"""
import random

import chess

from .review import line_facts

BLUNDER = 20
SAFE = 3
TACTICAL = {"hung_piece", "allowed_tactic", "allowed_fork", "allowed_mate", "back_rank", "ignored_threat"}
VAL = {"pawn": 1, "knight": 3, "bishop": 3, "rook": 5, "queen": 9}
HABIT = "Before you move, look at every check and capture they have after it."


def _reply_text(after, ucis):
    f = line_facts(after, ucis, n=6)
    if f["mate"]:
        return "and it ends in mate"
    big = max(f["took"], key=lambda t: VAL.get(t, 0)) if f["took"] else None
    if big and f["net"] >= 3 and VAL.get(big, 0) >= 3:
        return f"and wins your {big}"
    return "and wins material" if f["net"] >= 1 else "and your position falls apart"


def _ucis(board, sans):
    b, out = board.copy(stack=False), []
    for s in sans:
        try:
            m = b.parse_san(s)
        except ValueError:
            break
        out.append(m.uci())
        b.push(m)
    return out


def candidates(game, analysis):
    """All usable blunder/safe positions from one of the player's games."""
    me = chess.WHITE if game["color"] == "white" else chess.BLACK
    curve, sans = analysis.get("curve") or [], analysis.get("moves") or []   # curve[i]: white win% before move i
    blunders = {m["ply"]: m for m in analysis.get("mistakes", [])
                if m["loss"] >= BLUNDER and m.get("refutation") and TACTICAL & set(m.get("tags", []))}
    out = []
    b = chess.Board()
    for i, san in enumerate(sans):
        try:
            mv = b.parse_san(san)
        except ValueError:
            break
        mine = b.turn == me
        if mine and i < len(curve) - 1 and i >= 16:
            before, after_w = curve[i], curve[i + 1]
            loss = (before - after_w) if me == chess.WHITE else (after_w - before)
            after = b.copy(stack=False)
            after.push(mv)
            base = {"key": f'{game["id"]}:{i}', "game_id": game["id"], "ply": i, "fen": b.fen(),
                    "uci": mv.uci(), "san": san, "move_no": b.fullmove_number, "color": game["color"],
                    "opponent": game.get("opponent"), "after_fen": after.fen(),
                    "legal_after": [m.uci() for m in after.legal_moves]}
            m = blunders.get(i)   # a mistake's ply is the 0-based move index: curve[ply] is the position before it
            if m:
                reply = _ucis(after, m["refutation"])
                if reply:
                    out.append(dict(base, verdict="blunder", reply_uci=reply[0], reply_san=m["refutation"][0],
                                    why=_reply_text(after, reply), tags=m["tags"]))
            elif loss < SAFE and not b.is_capture(mv) and not after.is_game_over():
                tense = any(after.is_capture(r) or after.gives_check(r) for r in after.legal_moves)
                if tense:
                    out.append(dict(base, verdict="safe"))
        b.push(mv)
    return out


def pick(games, analyses, n=5, seen=(), seed=None):
    """n items, as close to half blunders as the games allow, unseen first, recent games first."""
    rng = random.Random(seed)
    pool = []
    for g in sorted(games, key=lambda g: -(g.get("end_time") or 0)):
        a = analyses.get(g["id"])
        if a:
            pool += candidates(g, a)
    seen = set(seen)
    fresh = [x for x in pool if x["key"] not in seen] or pool
    bl = [x for x in fresh if x["verdict"] == "blunder"]
    sf = [x for x in fresh if x["verdict"] == "safe"]
    rng.shuffle(bl)
    rng.shuffle(sf)
    k = min(len(bl), (n + 1) // 2)
    items = bl[:k] + sf[:n - k]
    rng.shuffle(items)
    return items
