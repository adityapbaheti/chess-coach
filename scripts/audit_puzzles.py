"""Audit the puzzle pool at depth 20 (slow: ~1-2 s a puzzle).

For a random sample of our own tactic/mate/defend puzzles, re-search the starting position at depth 20,
multipv 2, outside the depth-14 cache, and check:
  1. the puzzle's first move is the engine's best (or, in a mate puzzle, also mates as fast), and
  2. it is still an ONLY move (puzzles.only_move: best ≥ second + UNIQUE win chances).

Usage: .venv/bin/python scripts/audit_puzzles.py [n=30] [seed]
"""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chess
import chess.engine

from coach import puzzles
from coach.engine import Engine

DEPTH = 20


def main(n=30, seed=None):
    rows = puzzles._con.execute(
        "select id, fen, kind, line from puzzles where kind in ('tactic', 'mate', 'defend') order by id").fetchall()
    random.Random(seed).shuffle(rows)
    rows = rows[:n]
    eng = Engine()
    ok, bad = 0, []
    try:
        for pid, fen, kind, line in rows:
            board = chess.Board(fen)
            first = json.loads(line)[0]
            infos = eng.engine.analyse(board, chess.engine.Limit(depth=DEPTH), multipv=2)
            data = [{"uci": i["pv"][0].uci(), "cp": i["score"].pov(board.turn).score(),
                     "mate": i["score"].pov(board.turn).mate()} for i in infos if i.get("pv")]
            best = data[0]["uci"] if data else None
            same = first == best or (kind == "mate" and any(d["uci"] == first and d["mate"] == data[0]["mate"] for d in data))
            unique = puzzles.only_move(data)
            good = same and unique
            ok += good
            line_out = (f"{'ok ' if good else 'BAD'} {pid} {kind:6} first={first} best={best} "
                  f"{'' if unique else 'gap-gone '}{json.dumps(data)}")
            print(line_out, flush=True)
            if not good:
                bad.append(line_out)
    finally:
        eng.close()
    print("\n" + "\n".join(bad) if bad else "")
    print(f"{ok}/{len(rows)} hold at depth {DEPTH} (seed {seed})")
    return ok == len(rows)


if __name__ == "__main__":
    a = sys.argv[1:]
    sys.exit(0 if main(int(a[0]) if a else 30, a[1] if len(a) > 1 else None) else 1)
