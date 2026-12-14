"""Aggregate analysed games into a weakness profile ranked by what each pattern costs."""
from collections import defaultdict

from . import levels
from .motifs import TAGS

# Tags that describe *where/when* rather than *what went wrong*. Shown separately.
CONTEXT_TAGS = {"opening_mistake", "endgame_mistake", "time_trouble", "threw_advantage"}


def build_profile(games, analyses, peer_fn=None):
    """games: list of game dicts; analyses: {game_id: analyze_game() result}.
    peer_fn(rating) → peer norms (levels.peers) so weaknesses are ranked for this player's level."""
    games = [g for g in games if g["id"] in analyses]
    total_moves = sum(analyses[g["id"]]["stats"]["my_moves"] for g in games) or 1
    by_tag = defaultdict(lambda: {"count": 0, "cost": 0.0, "weighted": 0.0, "games": set(), "examples": []})
    sev = {"blunder": 0, "mistake": 0, "inaccuracy": 0}
    phase_loss = defaultdict(float)
    for g in games:
        for m in analyses[g["id"]]["mistakes"]:
            sev[m["severity"]] += 1
            phase_loss[m["phase"]] += m["loss"]
            for t in m["tags"]:
                b = by_tag[t]
                b["count"] += 1
                b["cost"] += m["loss"]
                b["weighted"] += levels.SEV[m["severity"]]
                b["games"].add(g["id"])
                b["examples"].append({"game_id": g["id"], "ply": m["ply"], "loss": m["loss"]})

    patterns = []
    for t, b in by_tag.items():
        b["examples"].sort(key=lambda e: -e["loss"])
        patterns.append({
            "tag": t,
            "name": TAGS.get(t, t),
            "kind": "context" if t in CONTEXT_TAGS else "cause",
            "count": b["count"],
            "cost": round(b["cost"], 1),
            "games": len(b["games"]),
            "per100": round(100 * b["count"] / total_moves, 2),
            "examples": b["examples"][:6],
        })
    ratings = [(g["end_time"], g["my_rating"]) for g in games if g.get("my_rating")]
    ratings.sort()
    rating_now = ratings[-1][1] if ratings else None
    rates = {t: 100 * b["weighted"] / total_moves for t, b in by_tag.items()}
    peer = peer_fn(rating_now) if peer_fn else None
    habits = levels.habits_of([analyses[g["id"]] for g in games])
    level = levels.diagnose(rating_now, rates, peer, habits)
    for p in patterns:
        p["rate"] = round(rates[p["tag"]], 2)
        theirs = peer["rates"].get(p["tag"], 0.0) if peer else None
        p["peers"] = round(theirs, 2) if theirs is not None else None
        p["vs_peers"] = round(levels.ratio(rates[p["tag"]], theirs), 2) if peer else None
        p["priority"] = level["priority"].get(p["tag"], 0)
    # level-aware order: what matters at this stage AND is worse than peers, not just what's common
    patterns.sort(key=lambda p: -p["priority"])

    # openings by colour
    op = defaultdict(lambda: {"games": 0, "win": 0, "draw": 0, "loss": 0, "early_loss": 0.0})
    for g in games:
        o = op[(g["color"], g["opening"])]
        o["games"] += 1
        o[g["result"]] += 1
        o["early_loss"] += sum(m["loss"] for m in analyses[g["id"]]["mistakes"] if m["phase"] == "opening")
    openings = [{"color": c, "name": n, **v, "early_loss": round(v["early_loss"] / v["games"], 1)}
                for (c, n), v in op.items()]
    openings.sort(key=lambda o: -o["games"])

    results = {"win": 0, "draw": 0, "loss": 0}
    for g in games:
        results[g["result"]] += 1
    winning = [g for g in games if analyses[g["id"]]["stats"]["peak_win"] >= 80]
    converted = sum(1 for g in winning if g["result"] == "win")
    timeouts = sum(1 for g in games if g["result"] == "loss" and g.get("how") in ("timeout", "outoftime"))
    accs = [analyses[g["id"]]["stats"]["accuracy"] for g in games if analyses[g["id"]]["stats"]["accuracy"]]
    return {
        "level": level,
        "games": len(games),
        "moves": total_moves,
        "results": results,
        "accuracy": round(sum(accs) / len(accs), 1) if accs else None,
        "severity": sev,
        "blunders_per_game": round(sev["blunder"] / max(1, len(games)), 2),
        "phase_loss": {k: round(v / max(1, len(games)), 1) for k, v in phase_loss.items()},
        "conversion": {"winning_games": len(winning), "converted": converted},
        "lost_on_time": timeouts,
        "rating_now": ratings[-1][1] if ratings else None,
        "rating_trend": [r for _, r in ratings],
        "time_classes": sorted({g.get("time_class") or "?" for g in games}),
        "patterns": patterns,
        "openings": openings[:8],
    }


def rates(profile):
    """{tag: per100} for comparing two profiles in a check-in."""
    return {p["tag"]: p["per100"] for p in profile["patterns"]}
