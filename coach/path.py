"""The guided learning path: two modes, and the coach decides when the player moves on.

fix      Fix mistakes: the player's leaks (top tactical weaknesses for their level, or the ones they
         picked on the summary). Each leak goes practise → play → fixed:
           practise  puzzles until MASTER_N attempts score ≥ MASTER_SCORE (clean 1, with help 0.5, shown 0)
           play      the coach sets a game target: PLAY_N new games with one habit to apply
           check     on the next "New games": the leak's rate in those games vs before it started.
                     Fixed only if it dropped to ≤ PASS_RATIO × before (or to the peer rate). Otherwise
                     it goes back to practise and needs fresh puzzle proof.
         Puzzles prove recognition; only games prove the habit changed.
elevate  Elevate your game: positional concepts, weakest first, each opened by a short lesson.
         Unlocked only when every leak is fixed. If new games bring a fixed leak back (worse than
         peers again), the path drops back to fix.
"""
from .motifs import TAGS

MASTER_N = 6          # recent attempts that count
MASTER_SCORE = 0.75   # average over them to call a unit fixed / learned
PLAY_N = 5            # games to play before the check
PASS_RATIO = 0.6      # the leak's rate in those games must fall to 60% of before (or to the peer rate)

# the one habit to take into games, per leak (said once, when the play stage starts)
HABITS = {
    "hung_piece": "Before every move, ask: what does this leave undefended?",
    "ignored_threat": "Before every move, ask: what does their last move threaten?",
    "missed_free_piece": "Every move, count attackers and defenders on their pieces: is anything free?",
    "allowed_mate": "Before every move, look at every check they would have.",
    "missed_mate": "Every move, look at all your checks first.",
    "back_rank": "Once the rooks are out, give your king an escape square.",
    "allowed_fork": "Before every move, look for a square where one of their pieces hits two of yours.",
    "missed_fork": "Every move, look for one move that hits two things.",
    "missed_pin": "Look for pieces stuck in front of a bigger one, and pile up on them.",
    "missed_tactic": "Every move: checks, captures, threats, in that order.",
    "allowed_tactic": "Before every move, look at their checks and captures two moves deep.",
    "missed_forcing": "Before a quiet move, check every check and capture first.",
}

FIX_TAGS = {"hung_piece", "ignored_threat", "missed_free_piece", "allowed_mate", "missed_mate", "back_rank",
            "allowed_fork", "missed_fork", "missed_pin", "missed_tactic", "allowed_tactic", "missed_forcing"}

# Elevate: fixed lesson text (common coaching convention). The LLM never writes these.
CONCEPTS = {
    "passive_piece": ("Piece activity",
                      "A piece is worth the squares it reaches. Find your worst piece and give it a job: knights "
                      "to outposts, rooks to open files, bishops to open diagonals."),
    "development": ("Development",
                    "Every opening move should bring a new piece into play. Knights and bishops out, castle, "
                    "connect the rooks. Moving a piece twice or the queen early hands over time."),
    "king_safety": ("King safety",
                    "The pawns in front of your king are its walls. A pawn move there leaves holes for good, and "
                    "each defender you pull away is one guard fewer."),
    "pawn_structure": ("Pawn structure",
                       "Pawns can't move back, so pawn moves are the decisions that last. Doubled, isolated and "
                       "backward pawns become targets; passed pawns become winners."),
    "endgame_technique": ("Endgame technique",
                          "With fewer pieces the king becomes a fighter and every tempo counts. Activate the king, "
                          "push passed pawns, and count races before starting them."),
    "positional": ("Making a plan",
                   "With no tactic on the board, play with a plan: the side where you're stronger, the pawn break "
                   "that opens it, and the piece that belongs there."),
}
# Elevate: the one thinking habit per concept, for the player's games (fixed text, never the LLM)
ELEVATE_HABITS = {
    "passive_piece": "Every few moves, find your worst piece and give it a better square.",
    "development": "In the opening, move each piece once, castle, then connect your rooks.",
    "king_safety": "Before a pawn move near your king, ask which squares it gives up.",
    "pawn_structure": "Before a pawn move, ask what it weakens: pawns can't go back.",
    "endgame_technique": "When the queens come off, bring your king to the centre first.",
    "positional": "With no tactic, pick a plan: your stronger side, the break that opens it, the piece that goes there.",
}
ELEVATE_ORDER = ["passive_piece", "development", "king_safety", "pawn_structure", "endgame_technique", "positional"]


def _state(player):
    return player.setdefault("path", {"results": {}, "fix": None, "log": []})


def _score(results):
    recent = results[-MASTER_N:]
    return (sum(recent) / len(recent)) if recent else 0.0


def mastered(results):
    return len(results) >= MASTER_N and _score(results) >= MASTER_SCORE


def fix_units(player):
    """The leaks to fix: the player's own picks, else the top tactical weaknesses for their level."""
    st = _state(player)
    if st.get("fix"):
        return st["fix"]
    prof = player.get("profile") or {}
    stage = ((prof.get("level") or {}).get("stage") or {}).get("n", 2)
    out = []
    for p in prof.get("patterns", []):
        if p["kind"] != "cause" or p["tag"] not in FIX_TAGS:
            continue
        # strong players only fix what is actually worse than their peers
        if stage >= 4 and p.get("vs_peers") is not None and p["vs_peers"] < 1.0:
            continue
        out.append(p["tag"])
        if len(out) == 3:
            break
    return out


def elevate_units(player):
    prof = player.get("profile") or {}
    pri = ((prof.get("level") or {}).get("priority")) or {}
    stage = ((prof.get("level") or {}).get("stage") or {}).get("n", 2)
    tags = [t for t in ELEVATE_ORDER if not (t == "development" and stage >= 4)]
    # weakest first, the curriculum order breaks ties
    return sorted(tags, key=lambda t: (-pri.get(t, 0), ELEVATE_ORDER.index(t)))


def set_fix(player, tags):
    """The player's own picks from the summary (empty = let the coach choose)."""
    _state(player)["fix"] = [t for t in tags if t in TAGS] or None


def _proof(player):
    return _state(player).setdefault("proof", {})


def stage_of(player, tag):
    """practise | play | fixed for a Fix unit."""
    pr = _proof(player).get(tag)
    if pr and pr.get("stage") in ("play", "fixed"):
        return pr["stage"]
    return "practise"


def _start_play(player, tag):
    import time
    prof = player.get("profile") or {}
    pat = next((p for p in prof.get("patterns", []) if p["tag"] == tag), {})
    _proof(player)[tag] = {"stage": "play", "since": time.time(), "baseline": pat.get("rate"),
                           "peer": pat.get("peers"), "games": 0}


def view(player):
    st = _state(player)
    res = st["results"]
    proof = _proof(player)
    for t in fix_units(player):   # passed on puzzles before games were checked: the game target starts now
        if t in FIX_TAGS and mastered(res.get(t, [])) and t not in proof:
            _start_play(player, t)
    fixes = fix_units(player)
    prof = player.get("profile") or {}
    vs = {p["tag"]: p.get("vs_peers") for p in prof.get("patterns", [])}

    def unit(tag, mode):
        r = res.get(tag, [])
        name = CONCEPTS[tag][0] if mode == "elevate" else TAGS.get(tag, tag)
        lesson = CONCEPTS[tag][1] if mode == "elevate" else None
        u = {"tag": tag, "mode": mode, "name": name, "lesson": lesson, "done": mastered(r),
             "tries": len(r), "score": round(_score(r), 2), "recent": r[-MASTER_N:], "need": MASTER_N, "vs_peers": vs.get(tag)}
        if mode == "fix":
            pr = proof.get(tag) or {}
            u["stage"] = stage_of(player, tag)
            if u["stage"] == "play":
                u["play"] = {"games": pr.get("games", 0), "need": PLAY_N, "habit": HABITS.get(tag, HABITS["missed_tactic"])}
            if u["stage"] == "fixed":
                u["result"] = pr.get("result")
        return u

    fix = [unit(t, "fix") for t in fixes]
    elev = [unit(t, "elevate") for t in elevate_units(player)]
    # puzzles passed = this unit's practice is done (it may still be waiting on games)
    fixed_all = all(u["done"] or u["stage"] != "practise" for u in fix)
    mode = "elevate" if fixed_all else "fix"
    now = next((u for u in (elev if mode == "elevate" else fix) if not u["done"]), None)
    if now is None and mode == "elevate":
        now = min(elev, key=lambda u: u["score"]) if elev else None   # everything learned: keep sharpening the weakest
    playing = [u for u in fix if u["stage"] == "play"]
    return {"mode": mode, "unit": now, "fix": fix, "elevate": elev, "unlocked": fixed_all,
            "playing": playing, "proven": [u for u in fix if u["stage"] == "fixed"],
            "games_event": st.get("games_event")}


def record(player, tag, solved, hinted):
    """Log a result against the unit it was served for; return (view, event) where event says what changed."""
    if not tag:
        return view(player), None
    st = _state(player)
    st.pop("games_event", None)   # the verdict on new games is shown until the next puzzle
    before = view(player)
    score = 0.0 if not solved else 0.5 if hinted else 1.0
    st["results"].setdefault(tag, []).append(score)
    st["results"][tag] = st["results"][tag][-20:]
    newly_passed = before["mode"] == "fix" and tag in FIX_TAGS and mastered(st["results"][tag]) and tag not in _proof(player)
    after = view(player)
    event = None
    # puzzles passed on a leak: now it has to show up in games
    if newly_passed:   # view() above already started its game target
        habit = HABITS.get(tag, HABITS["missed_tactic"])
        nxt = after["unit"]["name"].lower() if after["unit"] and after["mode"] == "fix" else None
        then = f" Meanwhile: {nxt}." if nxt else " Meanwhile, Elevate your game is open." if after["mode"] == "elevate" else ""
        event = {"kind": "play", "text": f"Puzzles passed. Now prove it in games: play {PLAY_N}. {habit}{then}"}
    elif before["mode"] == "fix" and after["mode"] == "elevate":
        event = {"kind": "elevate", "text": "Puzzles passed on every leak. While your games prove it, start on positional chess."}
    elif before["unit"] and after["unit"] and before["unit"]["tag"] != after["unit"]["tag"]:
        verb = "fixed" if before["mode"] == "fix" else "learned"
        event = {"kind": "next", "text": f'{before["unit"]["name"]}: {verb}. Next: {after["unit"]["name"].lower()}.'}
    if event:
        st["log"].append(event)
    return after, event


def check_games(player, games, analyses):
    """After new games: each leak in the play stage is judged on the games played since it started."""
    from .levels import SEV
    events = []
    for tag, pr in list(_proof(player).items()):
        if pr.get("stage") == "fixed":   # proven earlier: does it come back in the games after that?
            later = [g for g in games if (g.get("end_time") or 0) > pr.get("fixed_at", pr["since"]) and analyses.get(g["id"])]
            if len(later) >= PLAY_N:
                later = sorted(later, key=lambda g: g.get("end_time") or 0)[-PLAY_N * 2:]
                moves = sum(max(1, analyses[g["id"]]["stats"]["my_moves"]) for g in later)
                rate = 100 * sum(SEV[m["severity"]] for g in later for m in analyses[g["id"]]["mistakes"] if tag in m["tags"]) / moves
                if rate > max((pr.get("baseline") or 0) * 0.9, pr.get("peer") or 0) and rate > 0:
                    _proof(player).pop(tag)
                    _state(player)["results"][tag] = _state(player)["results"].get(tag, [])[-2:]
                    events.append({"kind": "back", "tag": tag,
                                   "text": f"{TAGS.get(tag, tag)} is back in your recent games. Back to practice."})
            continue
        if pr.get("stage") != "play":
            continue
        new = [g for g in games if (g.get("end_time") or 0) > pr["since"] and analyses.get(g["id"])]
        pr["games"] = len(new)
        if len(new) < PLAY_N:
            continue
        moves = sum(max(1, analyses[g["id"]]["stats"]["my_moves"]) for g in new)
        hits = [m for g in new for m in analyses[g["id"]]["mistakes"] if tag in m["tags"]]
        rate = 100 * sum(SEV[m["severity"]] for m in hits) / moves
        in_games = sum(1 for g in new if any(tag in m["tags"] for m in analyses[g["id"]]["mistakes"]))
        base, peer = pr.get("baseline") or 0, pr.get("peer")
        bar = max(PASS_RATIO * base, peer or 0)
        name = TAGS.get(tag, tag)
        result = {"games": len(new), "in_games": in_games, "rate": round(rate, 2), "before": round(base, 2)}
        if rate <= bar or not hits:
            import time
            pr.update(stage="fixed", result=result, fixed_at=time.time())
            text = (f"{name}: fixed. It happened in {in_games} of your last {len(new)} games" if hits
                    else f"{name}: fixed. Not once in your last {len(new)} games") + ", down from before."
            events.append({"kind": "fixed", "tag": tag, "text": text})
        else:
            _proof(player).pop(tag)
            r = _state(player)["results"].get(tag, [])
            _state(player)["results"][tag] = r[-2:]   # needs fresh puzzle proof
            events.append({"kind": "back", "tag": tag,
                           "text": f"{name}: still happening, in {in_games} of your last {len(new)} games. Back to practice."})
    st = _state(player)
    st["log"] += events
    if events:
        st["games_event"] = events
    return events


# ---------------------------------------------------------------- today's session (facts only, no LLM)

SESSION_N = 6            # puzzles in one session
SESSION_GAP = 6 * 3600   # visits closer than this are the same session


def session(player, v=None, now=None):
    """What the coach hands the player on open: progress since last time, the leak, the habit for games.

    Snapshots of rating / puzzle rating / leak rates are kept in player["sessions"] so the next visit can
    say what changed. Everything here is a number the app measured; nothing is written by the LLM."""
    import time
    now = now or time.time()
    v = v or view(player)
    prof = player.get("profile") or {}
    pats = {p["tag"]: p for p in prof.get("patterns", [])}
    u = v.get("unit")
    snaps = player.setdefault("sessions", [])
    prev = next((s for s in reversed(snaps) if now - s["at"] >= SESSION_GAP), None)
    cur = {"at": now, "rating": prof.get("rating_now"), "puzzle": player.get("train_rating"),
           "rates": {t: p.get("rate") for t, p in pats.items()}}
    if not snaps or now - snaps[-1]["at"] >= SESSION_GAP:
        snaps.append(cur)
        del snaps[:-30]

    leak = None
    if u:
        tag, pat = u["tag"], pats.get(u["tag"], {})
        leak = {"tag": tag, "name": u["name"], "mode": u["mode"], "count": pat.get("count"),
                "games": prof.get("games"), "rate": pat.get("rate"), "peers": pat.get("peers"),
                "worse": (pat.get("vs_peers") or 0) >= 1.25,
                "before": (prev or {}).get("rates", {}).get(tag)}
    since = None
    if prev:
        def delta(k):
            a, b = prev.get(k), cur.get(k)
            return None if a is None or b is None else b - a
        since = {"at": prev["at"], "rating": cur["rating"], "rating_delta": delta("rating"),
                 "puzzle": cur["puzzle"], "puzzle_delta": delta("puzzle")}
    # the habit for their games: a running game target wins (that's what "New games" will judge)
    play = next((p["play"] for p in v.get("playing", []) if u and p["tag"] == u["tag"]), None) \
        or (v["playing"][0]["play"] if v.get("playing") else None)
    if play:
        habit = play["habit"]
    elif u and u["mode"] == "fix":
        habit = HABITS.get(u["tag"], HABITS["missed_tactic"])
    elif u:
        habit = ELEVATE_HABITS.get(u["tag"])
    else:
        habit = None
    return {"n": SESSION_N, "leak": leak, "since": since, "habit": habit, "play": play,
            "first": prev is None}
