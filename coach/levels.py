"""Where a player is on the improvement ladder, and what to fix first for THEIR level.

Two inputs decide the order of weaknesses:
1. A stage curriculum (common coaching convention, e.g. chess.com/lichess study guides, WGM Belenkaya's
   1000-1400 guide): below ~800 it's piece safety and mates, 800-1200 blunder-checking and basic tactics,
   1200-1500 tactical vision + converting, 1500-1800 calculation, king safety and plans, 1800+ structure,
   technique and precision. Each stage weights each mistake type by how much it matters there.
2. Peers: every analysed game in the cache, both sides, gives a rate per 100 moves for each mistake type.
   A player is compared with the sides nearest their rating, so a weakness counts when it is worse than
   people at the same level, not just common (everyone makes small quiet mistakes).
"""
import json
import time

# severity weights for rates: a blunder matters more than a 10-point inaccuracy
SEV = {"blunder": 1.0, "mistake": 0.7, "inaccuracy": 0.35}

STAGES = [
    {"n": 1, "lo": 0, "hi": 800, "name": "Safety first",
     "focus": "Keep your pieces safe, take what's left hanging, and spot one-move mates.",
     "next": "Blunder-check every move and learn the basic tactics: forks and pins.",
     "w": {"hung_piece": 3, "ignored_threat": 2.5, "missed_free_piece": 3, "allowed_mate": 2.5, "missed_mate": 2,
           "back_rank": 1.5, "allowed_fork": 1.5, "missed_fork": 1.2, "missed_pin": .8, "missed_tactic": .8,
           "allowed_tactic": .8, "missed_forcing": .8, "development": 1.5, "king_safety": .6, "pawn_structure": .2,
           "passive_piece": .3, "endgame_technique": .4, "positional": .15,
           "threw_advantage": 1.2, "time_trouble": .6}},
    {"n": 2, "lo": 800, "hi": 1200, "name": "Blunder-check and basic tactics",
     "focus": "Check every move for checks, captures and threats, and win games with forks and pins.",
     "next": "See combinations two or three moves deep, and convert won positions.",
     "w": {"hung_piece": 2.5, "ignored_threat": 2.5, "missed_free_piece": 2, "allowed_mate": 2, "missed_mate": 2,
           "back_rank": 1.5, "allowed_fork": 2, "missed_fork": 2, "missed_pin": 1.5, "missed_tactic": 1.3,
           "allowed_tactic": 1.3, "missed_forcing": 1.2, "development": 1.3, "king_safety": .8, "pawn_structure": .3,
           "passive_piece": .5, "endgame_technique": .6, "positional": .25,
           "threw_advantage": 1.5, "time_trouble": .8}},
    {"n": 3, "lo": 1200, "hi": 1500, "name": "Tactical vision and converting",
     "focus": "Calculate forcing lines two or three moves deep, stop your opponent's ideas, and finish won games.",
     "next": "Calculation, king safety and making plans in quiet positions.",
     "w": {"hung_piece": 1.6, "ignored_threat": 2, "missed_free_piece": 1.3, "allowed_mate": 1.5, "missed_mate": 1.8,
           "back_rank": 1.2, "allowed_fork": 1.6, "missed_fork": 1.6, "missed_pin": 1.5, "missed_tactic": 1.8,
           "allowed_tactic": 1.8, "missed_forcing": 1.6, "development": .9, "king_safety": 1.1, "pawn_structure": .6,
           "passive_piece": .8, "endgame_technique": 1.1, "positional": .4,
           "threw_advantage": 1.6, "time_trouble": 1.1}},
    {"n": 4, "lo": 1500, "hi": 1800, "name": "Calculation and plans",
     "focus": "Calculate carefully, keep your king safe, and give every piece a job when there's no tactic.",
     "next": "Pawn structure, endgame technique and prophylaxis.",
     "w": {"hung_piece": 1.2, "ignored_threat": 1.5, "missed_free_piece": 1, "allowed_mate": 1.2, "missed_mate": 1.2,
           "back_rank": 1, "allowed_fork": 1.2, "missed_fork": 1.2, "missed_pin": 1.2, "missed_tactic": 1.5,
           "allowed_tactic": 1.7, "missed_forcing": 1.5, "development": .7, "king_safety": 1.3, "pawn_structure": 1.1,
           "passive_piece": 1.2, "endgame_technique": 1.4, "positional": .7,
           "threw_advantage": 1.4, "time_trouble": 1.2}},
    {"n": 5, "lo": 1800, "hi": 2100, "name": "Strategy and technique",
     "focus": "Read pawn structures, improve pieces with purpose, and win endgames by technique.",
     "next": "Precision: prophylaxis, deep calculation and opening depth.",
     "w": {"hung_piece": 1, "ignored_threat": 1.3, "missed_free_piece": 1, "allowed_mate": 1, "missed_mate": 1,
           "back_rank": 1, "allowed_fork": 1.1, "missed_fork": 1.1, "missed_pin": 1.1, "missed_tactic": 1.3,
           "allowed_tactic": 1.5, "missed_forcing": 1.3, "development": .6, "king_safety": 1.3, "pawn_structure": 1.3,
           "passive_piece": 1.3, "endgame_technique": 1.5, "positional": 1,
           "threw_advantage": 1.3, "time_trouble": 1.3}},
    {"n": 6, "lo": 2100, "hi": 9999, "name": "Precision",
     "focus": "Small edges: prophylaxis, accurate defence and technique in long games.",
     "next": None,
     "w": {"positional": 1.1, "endgame_technique": 1.4, "allowed_tactic": 1.4, "time_trouble": 1.3}},
]

# the ladder shown to the player: each skill is a set of mistake types, introduced at one stage
SKILLS = [
    {"key": "safety", "name": "Piece safety", "stage": 1, "tags": ["hung_piece", "ignored_threat"],
     "test": "Before letting go: is every piece I moved or left behind still defended?"},
    {"key": "free", "name": "Taking free material", "stage": 1, "tags": ["missed_free_piece"],
     "test": "After their move: is anything of theirs undefended and attacked?"},
    {"key": "mates", "name": "Checkmate patterns", "stage": 1, "tags": ["allowed_mate", "missed_mate", "back_rank"],
     "test": "What are all the checks, for both sides?"},
    {"key": "opening", "name": "Opening principles", "stage": 1, "tags": ["development"], "habits": True,
     "test": "Have I developed my knights and bishops and castled before starting anything?"},
    {"key": "tactics", "name": "Forks and pins", "stage": 2, "tags": ["missed_fork", "missed_pin", "allowed_fork"],
     "test": "Can one move attack two things? Are their pieces lined up?"},
    {"key": "convert", "name": "Converting won games", "stage": 2, "tags": ["threw_advantage"],
     "test": "I'm winning: what is their only real chance, and how do I take it away?"},
    {"key": "calc", "name": "Combinations", "stage": 3, "tags": ["missed_tactic", "allowed_tactic", "missed_forcing"],
     "test": "Checks, captures, threats, and the reply to each, three moves deep."},
    {"key": "clock", "name": "Clock management", "stage": 3, "tags": ["time_trouble"],
     "test": "Is this a moment to think, or an obvious move to play quickly?"},
    {"key": "endgame", "name": "Endgame technique", "stage": 3, "tags": ["endgame_technique"],
     "test": "King active? Which pawn can run, and who wins the race?"},
    {"key": "king", "name": "King safety", "stage": 4, "tags": ["king_safety"],
     "test": "Does this pawn move or piece move open lines toward my king?"},
    {"key": "pieces", "name": "Piece activity", "stage": 4, "tags": ["passive_piece"],
     "test": "Which is my worst piece, and where does it want to be?"},
    {"key": "structure", "name": "Pawn structure", "stage": 4, "tags": ["pawn_structure"],
     "test": "Does this pawn move leave a weakness I can't fix later?"},
    {"key": "plans", "name": "Planning", "stage": 5, "tags": ["positional"],
     "test": "What's the plan for the next five moves, for both sides?"},
]


def stage_for(rating):
    r = rating or 800
    for s in STAGES:
        if s["lo"] <= r < s["hi"]:
            return s
    return STAGES[-1]


def weight(stage, tag):
    return stage["w"].get(tag, 1.0)


def side_rates(a):
    """Severity-weighted rate per 100 moves for each tag in one analysed side."""
    moves = max(1, a["stats"]["my_moves"])
    out = {}
    for m in a["mistakes"]:
        for t in m["tags"]:
            out[t] = out.get(t, 0.0) + SEV[m["severity"]]
    return {t: 100 * v / moves for t, v in out.items()}, moves


# ---------------------------------------------------------------- peer norms

_norm_cache = {"key": None, "sides": []}


def _sides(con, lock):
    """Every analysed side in the cache: (rating, owner, game_id, analysis). Cached until the table grows."""
    with lock:
        n = con.execute("select count(*) from analyses").fetchone()[0]
        if _norm_cache["key"] == n:
            return _norm_cache["sides"]
        rows = con.execute("select a.game_id, a.data, g.data, g.owner from analyses a join games g "
                           "on g.id = replace(a.game_id, '#opp', '')").fetchall()
    sides = []
    for gid, ad, gd, owner in rows:
        a, g = json.loads(ad), json.loads(gd)
        if a.get("version") != _version():
            continue
        opp = gid.endswith("#opp")
        r = g.get("opp_rating") if opp else g.get("my_rating")
        who = (g.get("opponent") or "").lower() if opp else owner.split(":", 1)[-1].lower()
        if r and a["stats"]["my_moves"] >= 8:
            sides.append((r, who, gid, a))
    _norm_cache.update(key=n, sides=sides)
    return sides


def _version():
    from .motifs import VERSION
    return VERSION


def peers(con, lock, rating, exclude_user, k=80, max_gap=350):
    """Rates for the k analysed sides nearest this rating (not the player's own)."""
    sides = [s for s in _sides(con, lock) if s[1] != (exclude_user or "").lower()]
    sides.sort(key=lambda s: abs(s[0] - (rating or 800)))
    near = [s for s in sides[:k] if abs(s[0] - (rating or 800)) <= max_gap]
    if len(near) < 25:
        return None
    tot, moves, blunders, acc, games = {}, 0, 0, [], 0
    hab = {"castled_by_10": 0, "minors_home_at_10": 0.0, "early_queen": 0.0, "n": 0}
    for r, _, _, a in near:
        rates, mv = side_rates(a)
        for t, v in rates.items():
            tot[t] = tot.get(t, 0.0) + v * mv / 100
        moves += mv
        games += 1
        blunders += a["stats"]["blunders"]
        if a["stats"]["accuracy"]:
            acc.append(a["stats"]["accuracy"])
        h = a.get("opening_habits")
        if h and h.get("long_enough"):
            hab["n"] += 1
            hab["castled_by_10"] += 1 if h["castled"] and h["castled"] <= 10 else 0
            hab["minors_home_at_10"] += h["minors_home_at_10"] or 0
            hab["early_queen"] += h["early_queen_moves"]
    rs = [s[0] for s in near]
    hn = max(1, hab["n"])
    return {
        "n": len(near), "lo": min(rs), "hi": max(rs),
        "rates": {t: 100 * v / moves for t, v in tot.items()},
        "blunders_per_game": round(blunders / games, 2),
        "accuracy": round(sum(acc) / len(acc), 1) if acc else None,
        "habits": {"castled_by_10": round(100 * hab["castled_by_10"] / hn), "minors_home_at_10": round(hab["minors_home_at_10"] / hn, 2),
                   "early_queen": round(hab["early_queen"] / hn, 2)},
    }


def habits_of(analyses):
    hs = [a.get("opening_habits") for a in analyses if a.get("opening_habits") and a["opening_habits"].get("long_enough")]
    n = max(1, len(hs))
    return {"castled_by_10": round(100 * sum(1 for h in hs if h["castled"] and h["castled"] <= 10) / n),
            "minors_home_at_10": round(sum(h["minors_home_at_10"] or 0 for h in hs) / n, 2),
            "early_queen": round(sum(h["early_queen_moves"] for h in hs) / n, 2), "n": len(hs)}


# ---------------------------------------------------------------- the diagnosis

def ratio(mine, theirs):
    if theirs is None:
        return 1.0
    return (mine + 0.15) / (theirs + 0.15)     # smoothing so rare tags don't explode


def diagnose(rating, rates, peer, habits):
    """Priority per tag and the skill ladder for this player's stage."""
    stage = stage_for(rating)
    pri = {}
    for t, v in rates.items():
        rel = ratio(v, (peer or {}).get("rates", {}).get(t)) if peer else 1.0
        pri[t] = round(weight(stage, t) * v * min(2.5, max(0.4, rel)) ** 1.5, 2)   # peers count: a personal weakness beats a common one
    skills = []
    for s in SKILLS:
        if s["stage"] > stage["n"] + 1:
            continue                          # too far ahead to matter yet
        mine = sum(rates.get(t, 0) for t in s["tags"])
        theirs = sum((peer or {}).get("rates", {}).get(t, 0) for t in s["tags"]) if peer else None
        rel = ratio(mine, theirs) if peer else None
        if peer:   # a skill is as weak as its worst frequent part (averaging hid "walks into combinations")
            parts = [ratio(rates.get(t, 0), peer["rates"].get(t, 0)) for t in s["tags"] if rates.get(t, 0) >= 0.25]
            if parts and max(parts) >= 1.25:
                rel = max(rel, max(parts))
        if s.get("habits") and peer and habits.get("n"):
            # opening principles: also the plain habits (castle by move 10, develop, queen stays home)
            hp = peer["habits"]
            bad = (hp["castled_by_10"] - habits["castled_by_10"]) / 25 + (habits["minors_home_at_10"] - hp["minors_home_at_10"]) \
                + (habits["early_queen"] - hp["early_queen"]) / 2
            rel = (rel or 1.0) * (1 + max(-0.4, min(1.0, bad / 2)))
        status = None if rel is None else "behind" if rel >= 1.25 else "ahead" if rel <= 0.8 else "level"
        skills.append({"key": s["key"], "name": s["name"], "stage": s["stage"], "tags": s["tags"], "test": s["test"],
                       "you": round(mine, 2), "peers": round(theirs, 2) if theirs is not None else None,
                       "vs": round(rel, 2) if rel is not None else None, "status": status,
                       "foundation": s["stage"] < stage["n"],
                       "priority": round(sum(pri.get(t, 0) for t in s["tags"]), 2)})
    return {"stage": {k: stage[k] for k in ("n", "lo", "hi", "name", "focus", "next")},
            "priority": pri, "skills": skills,
            "peers": {k: peer[k] for k in ("n", "lo", "hi", "blunders_per_game", "accuracy", "habits")} if peer else None,
            "habits": habits, "at": time.time()}
