"""Check our accuracy formula (review.game_accuracy) against lichess's own numbers.

Feeds lichess's OWN per-move evals into our formula, so this isolates the math from engine depth.
Needs games that have a lichess computer analysis. Network: lichess.org public export API.

Usage: .venv/bin/python scripts/accuracy_vs_lichess.py <lichess game id> [...]
"""
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from coach.engine import win_pct
from coach.review import game_accuracy


def fetch(gid):
    req = urllib.request.Request(f"https://lichess.org/game/export/{gid}?evals=true&accuracy=true&moves=false",
                                 headers={"Accept": "application/json", "User-Agent": "chess-coach-audit"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def main(ids):
    worst = 0.0
    for gid in ids:
        g = fetch(gid)
        evals = g.get("analysis")
        if not evals:
            print(f"{gid}: no lichess analysis, skipped")
            continue
        curve = [win_pct(15)] + [win_pct(e.get("eval"), e.get("mate")) if "eval" in e or "mate" in e else 50.0 for e in evals]
        ours = game_accuracy(curve)
        for color in ("white", "black"):
            theirs = g["players"][color].get("analysis", {}).get("accuracy")
            if theirs is None or ours[color] is None:
                continue
            d = ours[color] - theirs
            worst = max(worst, abs(d))
            print(f"{gid} {color:5} ours {ours[color]:5.1f}  lichess {theirs:3d}  diff {d:+.1f}")
    print(f"worst difference: {worst:.1f}")


if __name__ == "__main__":
    main(sys.argv[1:])
