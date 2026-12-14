"""The coach: player memory, plan, check-ins, explanations, chat, drills.

The LLM writes the words; the facts (moves, tags, numbers) always come from engine + motifs.
Every function has a template fallback so the app works with no model at all.
"""
import json

import chess
import re
import time
from pathlib import Path

from . import llm
from .motifs import TAGS
from .profile import rates

PLAYERS = Path(__file__).resolve().parent.parent / "data" / "players"
PLAYERS.mkdir(parents=True, exist_ok=True)

# Human coaching knowledge per pattern: the habit to build and how to practise it.
# Given to the LLM as grounding and used directly when there's no LLM.
HABITS = {
    "hung_piece": ("Before you let go of a piece, look at the square it lands on and every piece you just left: "
                   "can any of them be taken for free?",
                   "Do 15 minutes a day of 'hanging piece' puzzles and replay your drills here until you spot the loose piece in under 10 seconds."),
    "ignored_threat": ("Start every move by asking what your opponent's last move wants to do next. Answer that before your own plan.",
                       "In your next games, say the opponent's threat out loud (or in your head) before every move."),
    "allowed_fork": ("When your king and an undefended piece, or two big pieces, sit a knight's jump or a diagonal apart, check whether one enemy move hits both.",
                     "Practise 'fork' puzzles from the defender's side: find the square the enemy piece wants and take it away first."),
    "allowed_mate": ("Every move, check the checks: list every check your opponent has after your move.",
                     "Mate-in-one and mate-in-two puzzles, 10 a day, until your king's escape squares are automatic to see."),
    "back_rank": ("When your king sits behind unmoved pawns, give it a window (h3/h6 or g3/g6) before your back rank gets crowded with enemy pieces.",
                  "Lichess 'back rank mate' puzzle theme, and check your back rank whenever rooks or queens come off."),
    "missed_mate": ("Before any quiet move, look at every check you have. Forcing moves first: checks, captures, threats.",
                    "Mate-in-two puzzles, and in your games spend 10 extra seconds when the enemy king looks exposed."),
    "missed_fork": ("Look for squares where one of your pieces would attack two things at once, especially knight jumps near the enemy king and queen.",
                    "Lichess 'fork' theme puzzles, and drill the forks you missed here."),
    "missed_pin": ("When two enemy pieces line up on a file, rank or diagonal with the king or queen behind, look for the move that pins the front one.",
                   "Lichess 'pin' and 'skewer' puzzle themes."),
    "missed_free_piece": ("After every opponent move, scan for anything of theirs that is undefended and attacked.",
                          "Quick 'hanging piece' puzzles at speed, aiming for instant recognition."),
    "missed_tactic": ("When you have more active pieces near the enemy king or loose pieces, slow down and calculate checks, captures and threats.",
                      "Mixed tactics puzzles at a rating slightly above yours, 20 minutes a day."),
    "threw_advantage": ("When you're winning, switch modes: trade pieces, remove the opponent's counterplay, and ask 'what's their best chance?' every move.",
                        "Play out winning positions from your own games against the engine until you convert them every time."),
    "time_trouble": ("Spend your time where the position is sharp, and play the obvious moves quickly. Aim to have at least a third of your clock left after move 20.",
                     "Play a few games at a longer time control, and after each game note the move where your clock dropped the most."),
    "opening_mistake": ("In the first 10 moves: develop, castle, fight for the centre, and don't move the same piece twice without a reason.",
                        "Pick one opening for White and one defence each for 1.e4 and 1.d4, and learn the first 6-8 moves and their ideas."),
    "endgame_mistake": ("In endgames, activate your king and push passed pawns. Calculate concretely, because one tempo decides everything.",
                        "Learn the basic endgames: king and pawn opposition, Lucena and Philidor rook endings."),
    "positional": ("When there's no tactic, make a plan: find your worst piece, and decide where each side's pawns are heading.",
                   "Annotated master games in your openings: before each move, guess the plan, then check."),
    "allowed_tactic": ("Before you move, look at the opponent's forcing replies, then their reply after that: combinations hide two moves deep.",
                       "Defensive puzzles: find the opponent's combination before it happens. Then replay your own drills here."),
    "missed_forcing": ("When your pieces point at their king or loose pieces, look at every check and capture first, even the ones that look silly.",
                       "Puzzles where the first move is a sacrifice or a quiet-looking check, 15 minutes a day."),
    "development": ("In the first ten moves: knights and bishops out, castle, and only then start anything. Don't move a piece twice or bring the queen out early.",
                    "Play 10 games where your only goal is castled with all minor pieces out by move 10, then check here."),
    "king_safety": ("Before pushing a pawn in front of your king or moving a defender away, count the enemy pieces that could reach it.",
                    "Replay attacking master games (e.g. on lichess studies) and note which pawn move let the attack in."),
    "pawn_structure": ("Pawns can't move backwards: before a pawn move or a capture with a pawn, ask what squares and pawns it leaves weak for good.",
                       "Learn three structures from your openings (isolated pawn, doubled pawns, pawn chains) and their plans."),
    "passive_piece": ("Find your worst piece and give it a job: knights to outposts, rooks to open files, bishops to long diagonals.",
                      "In each game, name your worst piece every few moves and improve it before starting new plans."),
    "endgame_technique": ("In endgames, activate your king and count pawn races; one tempo decides everything.",
                          "Learn opposition, the square of the pawn, Lucena and Philidor, then drill your own endgames here."),
}

SYSTEM = """You are an experienced, warm, direct human chess coach working with one student.
You are given FACTS computed by a chess engine and by code: moves in SAN, mistake tags, numbers.
Rules:
- Only use the moves, lines and numbers in the FACTS. Never invent moves or evaluations, and never claim a move is good or bad unless the FACTS say so.
- Speak to the student as "you". Plain language, short sentences, no jargon without a quick explanation.
- Pitch the advice to their rating. Be honest about what is costing them points, and encouraging without hype.
- Tie advice to their goal."""


# ---------------------------------------------------------------- player memory

def _path(site, username):
    safe = re.sub(r"[^a-z0-9_-]", "", username.lower())
    return PLAYERS / f"{site}_{safe}.json"


def load_player(site, username):
    p = _path(site, username)
    if p.exists():
        return json.loads(p.read_text())
    return {"site": site, "username": username, "goal": "", "created": time.time(), "plan": None,
            "baseline": None, "checkins": [], "chat": [], "drills": {}, "explanations": {}, "game_ids": []}


def save_player(player):
    _path(player["site"], player["username"]).write_text(json.dumps(player, indent=1))


# ---------------------------------------------------------------- helpers

def _peer_words(vs):
    if not vs:
        return "no peer data near this rating"
    if vs >= 1.2:
        return f"WORSE: {vs:.1f}x as often as players at their rating"
    if vs <= 0.85:
        return f"BETTER: only {vs:.1f}x as often as players at their rating (still matters at their stage)"
    return "about the same as players at their rating"


def _level_facts(profile):
    lv = profile.get("level")
    if not lv:
        return None
    peers = lv.get("peers")
    return {
        "stage": f'stage {lv["stage"]["n"]} of 6, "{lv["stage"]["name"]}" ({lv["stage"]["lo"]}-{lv["stage"]["hi"]})',
        "what_coaches_teach_at_this_stage": lv["stage"]["focus"],
        "next_stage": lv["stage"]["next"],
        "peers": f'{peers["n"]} analysed players rated {peers["lo"]}-{peers["hi"]}: {peers["blunders_per_game"]} blunders/game, '
                 f'accuracy {peers["accuracy"]}' if peers else "not enough games near this rating yet",
        "skills_vs_peers": [{"skill": s["name"], "status": s["status"], "you_per100": s["you"], "peers_per100": s["peers"],
                             "from_an_earlier_stage": s["foundation"]} for s in lv["skills"] if s["status"]],
        "opening_habits": {"you": lv["habits"], "peers": peers["habits"] if peers else None},
    }


def _profile_facts(profile, limit=6):
    causes = [p for p in profile["patterns"] if p["kind"] == "cause"][:limit]
    context = [p for p in profile["patterns"] if p["kind"] == "context"]
    return {
        "games": profile["games"],
        "rating_now": profile["rating_now"],
        "time_classes": profile["time_classes"],
        "results": profile["results"],
        "average_accuracy": profile["accuracy"],
        "blunders_per_game": profile["blunders_per_game"],
        "won_positions_converted": f'{profile["conversion"]["converted"]} of {profile["conversion"]["winning_games"]}',
        "games_lost_on_time": profile["lost_on_time"],
        "average_win_pct_lost_per_game_by_phase": profile["phase_loss"],
        "level": _level_facts(profile),
        "top_problems (ordered by importance at their level x how much worse than peers)": [{"tag": p["tag"], "name": p["name"], "times": p["count"], "in_games": p["games"],
                          "compared_with_players_at_their_rating": _peer_words(p.get("vs_peers")),
                          "winning_chance_points_thrown_away_summed_over_all_mistakes": round(p["cost"]), "per_100_moves": p["per100"],
                          "coach_habit": HABITS.get(p["tag"], ("", ""))[0]} for p in causes],
        "context": [{"tag": p["tag"], "name": p["name"], "times": p["count"], "winning_chance_points_thrown_away_summed_over_all_mistakes": round(p["cost"])}
                    for p in context],
        "openings": [{"as": o["color"], "name": o["name"], "games": o["games"],
                      "score": f'+{o["win"]} ={o["draw"]} -{o["loss"]}'} for o in profile["openings"][:5]],
    }


def _all_patterns(profile):
    return {p["tag"]: p for p in profile["patterns"]}


# ---------------------------------------------------------------- plan

def make_plan(player, profile):
    goal = player["goal"] or "get better at chess"
    facts = _profile_facts(profile)
    prompt = f"""STUDENT GOAL: {goal}

FACTS (from their last {profile['games']} games):
{json.dumps(facts, indent=1)}

Write the student's coaching plan as JSON with exactly these keys:
{{
 "headline": "one sentence: the single most important thing standing between them and the goal",
 "read": "a short paragraph (3-5 sentences): your honest read of their play, citing the numbers",
 "goal_outlook": "1-2 sentences: is the goal realistic and on what timeline, given these numbers",
 "focus": [
   {{"tag": "a tag from top_problems or context", "title": "short name in plain words",
     "why": "why this matters for THEIR goal, with the number",
     "habit": "the thinking habit to use at the board, phrased as a question they ask themselves",
     "practice": "what to do this week, concrete and free (puzzle themes, drills in this app, slower games)",
     "target": "a measurable target, e.g. 'under 1 per 100 moves'"}}
 ],
 "week": ["Mon: ...", "Tue: ...", "Wed: ...", "Thu: ...", "Fri: ...", "Sat: ...", "Sun: ..."]
}}
Pick 2 or 3 focus areas, mostly from the top of top_problems: the order already weighs what matters at their stage and
how they compare with players at their rating. Pitch everything to their stage: a stage 1-2 player hears about piece safety
and simple tactics in plain words, not pawn structure; a stage 5-6 player hears about technique and plans. If a skill from an
earlier stage is "behind", say plainly that it is the foundation to fix first. Cite the peer comparison when it is clear
(e.g. "you hang pieces twice as often as players at 1000"), and only claim "more than peers" when it says WORSE.
If there is no peer data, don't compare with anyone. The numbers per 100 moves are counts, not percentages.
The headline names THEIR specific problem, not a generic one."""
    obj, provider = llm.ask(SYSTEM, prompt, want_json=True)
    if not obj or not isinstance(obj.get("focus"), list):
        obj, provider = _template_plan(goal, profile), None
    pats = _all_patterns(profile)
    for f in obj["focus"]:
        p = pats.get(f.get("tag"))
        f["baseline_per100"] = p["per100"] if p else None
    obj["created"] = time.time()
    obj["provider"] = provider
    obj["goal"] = goal
    return obj


def _template_plan(goal, profile):
    causes = [p for p in profile["patterns"] if p["kind"] == "cause"][:3]   # already ordered for their level
    focus = []
    for p in causes:
        habit, practice = HABITS.get(p["tag"], ("", ""))
        times = "once" if p["count"] == 1 else f'{p["count"]} times'
        games = "1 game" if p["games"] == 1 else f'{p["games"]} games'
        vs = p.get("vs_peers")
        peer_note = (f' That is {vs:.1f}x as often as players at your rating.' if vs and vs >= 1.2 else
                     ' You do it less than players at your rating, but at your stage it is still the foundation.' if vs and vs <= 0.85 else
                     ' About as often as players at your rating, and it matters most at your stage.' if vs else '')
        focus.append({"tag": p["tag"], "title": p["name"],
                      "why": f'It happened {times} in {games} and cost you {p["cost"]:.0f} points of winning chance in total.' + peer_note,
                      "habit": habit, "practice": practice,
                      "target": f'Halve it: under {max(0.1, p["per100"] / 2):.1f} per 100 moves.'})
    top = causes[0]["name"].lower() if causes else "blunders"
    phase = max(profile["phase_loss"], key=profile["phase_loss"].get) if profile["phase_loss"] else None
    lv = profile.get("level") or {}
    st = lv.get("stage")
    return {
        "headline": f"Your games say the first thing to fix is this: {top}.",
        "read": (f'At your level ({st["name"].lower()}), coaches focus on this: {st["focus"]} ' if st else '') +
                (f'Most of the points you give away go in the {phase}. ' if phase else '') +
                "The plan below picks what matters most at your stage and where you trail players at your rating.",
        "goal_outlook": "Connect an AI model (see the bottom of the page) for a personal read on your goal and timeline.",
        "focus": focus,
        "week": ["Mon: drills here, 15 min", "Tue: one slow game, then review it", "Wed: puzzles on focus area 1",
                 "Thu: drills here, 15 min", "Fri: puzzles on focus area 2", "Sat: two games, then check in here",
                 "Sun: rest or replay a classic game"],
    }


# ---------------------------------------------------------------- check-in

def check_in(player, profile_since, n_new):
    plan = player["plan"]
    before = {f["tag"]: f.get("baseline_per100") for f in plan["focus"]}
    now = rates(profile_since)
    rows = [{"tag": t, "name": TAGS.get(t, t), "before_per100": before[t], "now_per100": now.get(t, 0.0)} for t in before]
    prompt = f"""STUDENT GOAL: {player['goal']}
CURRENT PLAN HEADLINE: {plan['headline']}
NEW GAMES SINCE THE PLAN: {n_new}
FOCUS AREAS, rate per 100 moves before the plan vs in the new games:
{json.dumps(rows, indent=1)}
NEW GAMES SUMMARY:
{json.dumps(_profile_facts(profile_since, 4), indent=1)}

Write a check-in as JSON:
{{"verdict": "one sentence on how it's going",
  "notes": [{{"tag": "...", "comment": "1 sentence on this focus area, citing before/now"}}],
  "adjust": "what to change in the plan, if anything (e.g. a focus area is fixed so move on, or a new problem appeared)",
  "replan": true or false (true only if the focus areas should be rebuilt)}}
With fewer than 5 new games, say the sample is small."""
    obj, provider = llm.ask(SYSTEM, prompt, want_json=True)
    if not obj or "verdict" not in obj:
        better = [r for r in rows if r["before_per100"] and r["now_per100"] < r["before_per100"]]
        obj = {"verdict": f"{len(better)} of {len(rows)} focus areas improved over {n_new} new games.",
               "notes": [{"tag": r["tag"], "comment": f'{r["name"]}: {r["before_per100"]} → {r["now_per100"]} per 100 moves.'} for r in rows],
               "adjust": "Keep going with the same plan." if better else "Stay on the same focus areas; it takes a couple of weeks.",
               "replan": False}
        provider = None
    obj.update({"created": time.time(), "games": n_new, "rows": rows, "provider": provider})
    return obj


# ---------------------------------------------------------------- explain one mistake

def describe_line(fen, sans):
    """Spell out each move so the LLM never has to work out what moved or what was taken."""
    import chess
    from .motifs import NAME
    b = chess.Board(fen)
    out = []
    for san in sans:
        try:
            mv = b.parse_san(san)
        except ValueError:
            break
        p = b.piece_at(mv.from_square)
        side = "White" if b.turn == chess.WHITE else "Black"
        text = f"{san}: {side} {NAME[p.piece_type]} {chess.square_name(mv.from_square)} to {chess.square_name(mv.to_square)}"
        if b.is_castling(mv):
            text = f"{san}: {side} castles"
        elif b.is_capture(mv):
            victim = chess.PAWN if b.is_en_passant(mv) else b.piece_at(mv.to_square).piece_type
            text += f", captures the {'black' if side == 'White' else 'white'} {NAME[victim]}"
        if mv.promotion:
            text += f", promotes to {NAME[mv.promotion]}"
        b.push(mv)
        if b.is_checkmate():
            text += ", checkmate"
        elif b.is_check():
            text += ", check"
        out.append(text)
    return out


def _clip(text, words):
    """Hard cap: the model doesn't always respect word limits. Keep whole sentences that fit."""
    if not isinstance(text, str):
        return text
    parts, out, n = re.split(r"(?<=[.!?])\s+", text.strip()), [], 0
    for p in parts:
        w = len(p.split())
        if out and n + w > words:
            break
        out.append(p)
        n += w
    res = " ".join(out)
    return res if len(res.split()) <= words + 6 else " ".join(res.split()[:words]).rstrip(",;:") + "."


def explain(player, game, mistake):
    key = f'{mistake["game_id"]}:{mistake["ply"]}'
    if key in player["explanations"]:
        return player["explanations"][key]
    side = "White" if mistake["color"] == "white" else "Black"
    opp = "Black" if side == "White" else "White"
    played = describe_line(mistake["fen"], [mistake["played"]])
    best = describe_line(mistake["fen"], mistake["best_line"])
    reply = describe_line(_after(mistake), mistake["refutation"])
    facts = {
        "student_plays": side,
        "student_move_in_the_game": played[0] if played else mistake["played"],
        f"after_that_{opp}_can_play (the punishment, {opp} moves first)": reply,
        f"instead_{side}_should_have_played (engine line, {side} moves first)": best,
        "student_win_chance_before": mistake["win_before"],
        "student_win_chance_after": mistake["win_after"],
        "severity": mistake["severity"],
        "phase": mistake["phase"],
        "clock_seconds_left": mistake["clock"],
        "what_went_wrong": [TAGS.get(t, t) for t in mistake["tags"]],
        "details": mistake["details"],
        "opening": game.get("opening"),
    }
    quiet = "positional" in mistake["tags"] or not (TACTICAL & set(mistake["tags"]))
    if quiet:
        from .positional import compare_sans
        pf = compare_sans(mistake["fen"], mistake["best_line"], mistake["played_uci"], mistake["refutation"])
        facts["positional_facts (measured by the computer, comparing both lines)"] = {
            k: v for k, v in pf.items() if k != "keys"}
    better_spec = ("ONE or TWO sentences, max 32 words: WHY the engine's move is positionally better, built from "
                   "positional_facts (activity, king safety, pawn structure, centre, outposts...). Name the plan, not a sequence."
                   if quiet else
                   f"ONE sentence, max 16 words: the idea of the engine's move (what it attacks, wins or prevents), citing at most 1-2 moves of the engine line ({side} moves first)")
    prompt = f"""STUDENT GOAL: {player['goal'] or 'improve'}
FACTS about one move from their game. Each line is listed in order, and says which side plays each move:
{json.dumps(facts, indent=1)}

Explain this moment like a coach sitting next to them, as JSON:
{{"what_happened": "ONE sentence, max 20 words: the idea of what the student's move allowed (e.g. which piece was left loose and who takes it), citing at most 1-2 moves of the punishment line ({opp} moves first)",
  "better": "{better_spec}",
  "lesson": "a question of max 8 words the student asks at the board next time"}}
Students don't want to read: be brief and concrete.
Don't narrate long sequences move by move; a coach names the point. Never attribute a move to the wrong side. Mention moves by their SAN exactly as given."""
    obj, provider = llm.ask(SYSTEM, prompt, want_json=True, effort="medium")
    if not obj or "what_happened" not in obj:
        obj, provider = _template_explain(mistake), None
    obj = {k: (_clip(v, 34 if (k == "better" and quiet) else 22) if k in ("what_happened", "better") else _clip(v, 10))
           for k, v in obj.items()}
    obj["provider"] = provider
    player["explanations"][key] = obj
    return obj


def _after(m):
    import chess
    b = chess.Board(m["fen"])
    b.push_uci(m["played_uci"])
    return b.fen()


def _template_explain(m):
    d = m["details"]
    parts = []
    if "allowed_mate" in m["tags"]:
        parts.append(f'{m["played"]} let your opponent force checkmate ({" ".join(m["refutation"][:4])}).')
    elif "hung_piece" in m["tags"]:
        parts.append(f'After {m["played"]}, your {d.get("lost", "piece")} could be taken: {" ".join(m["refutation"][:3])}.')
    elif "allowed_fork" in m["tags"]:
        f = d.get("fork_against_you", {})
        parts.append(f'{m["played"]} allowed a fork: the {f.get("piece", "piece")} hits {" and ".join(f.get("targets", []))}.')
    else:
        parts.append(f'{m["played"]} dropped your winning chances from {m["win_before"]:.0f}% to {m["win_after"]:.0f}%.')
    if "missed_mate" in m["tags"]:
        better = f'{m["best"]} starts a forced mate: {" ".join(m["best_line"][:5])}.'
    elif "missed_fork" in m["tags"]:
        f = d.get("fork_you_missed", {})
        better = f'{m["best"]} was a fork, hitting {" and ".join(f.get("targets", []))}.'
    elif "missed_free_piece" in m["tags"]:
        better = f'{m["best"]} just wins the {d.get("free", "piece")}.'
    else:
        better = f'The engine prefers {m["best"]}, continuing {" ".join(m["best_line"][1:4])}.'
    lead = next((t for t in m["tags"] if t in HABITS and t not in ("opening_mistake", "endgame_mistake")), "positional")
    return {"what_happened": " ".join(parts), "better": better, "lesson": HABITS[lead][0]}


# ---------------------------------------------------------------- chat

def chat(player, profile, message):
    context = {"goal": player["goal"], "plan_headline": (player["plan"] or {}).get("headline"),
               "focus": [f.get("title") for f in (player["plan"] or {}).get("focus", [])],
               "profile": _profile_facts(profile, 5) if profile else None,
               "last_checkin": (player["checkins"] or [None])[-1]}
    system = SYSTEM + "\n\nWhat you know about this student:\n" + json.dumps(context, indent=1) + \
        "\nAnswer conversationally in under 150 words. If they ask about a specific position you weren't given, say you can only speak to the analysed games."
    history = [{"role": m["role"], "content": m["content"]} for m in player["chat"][-10:]]
    text, provider = llm.ask(system, message, history=history)
    if text is None:
        text = ("I need an AI model to chat. Add a free Groq key or start Ollama (see the bottom of the page). "
                "Your plan, drills and explanations still work without one.")
    player["chat"] += [{"role": "user", "content": message, "t": time.time()},
                       {"role": "assistant", "content": text, "t": time.time(), "provider": provider}]
    return {"reply": text, "provider": provider}


# ---------------------------------------------------------------- drills

TACTICAL = {"missed_mate", "missed_fork", "missed_pin", "missed_free_piece", "missed_tactic",
            "hung_piece", "allowed_fork", "allowed_mate", "ignored_threat", "back_rank", "allowed_tactic", "missed_forcing"}


def drill_candidates(analyses, plan):
    focus = {f.get("tag") for f in (plan or {}).get("focus", [])}
    out = []
    for a in analyses.values():
        for m in a["mistakes"]:
            if m["loss"] < 15 or not m["best_uci"]:
                continue
            score = m["loss"] + (40 if focus & set(m["tags"]) else 0) + (15 if TACTICAL & set(m["tags"]) else 0)
            out.append((score, m))
    out.sort(key=lambda x: -x[0])
    return [m for _, m in out]


def next_drills(player, analyses, n=8, tags=None):
    """Spaced repetition: never seen first, then failed ones whose wait has passed, then solved ones due again."""
    now = time.time()
    cands = drill_candidates(analyses, player["plan"])
    if tags:
        cands = [m for m in cands if set(tags) & set(m["tags"])]
    fresh, due = [], []
    for m in cands:
        key = f'{m["game_id"]}:{m["ply"]}'
        h = player["drills"].get(key)
        if not h:
            fresh.append(m)
        elif h["due"] <= now:
            due.append((h["due"], m))
    due.sort(key=lambda x: x[0])
    return ([m for _, m in due] + fresh)[:n]


def record_drill(player, key, solved, hinted=False):
    h = player["drills"].get(key, {"tries": 0, "solved": 0, "streak": 0, "due": 0})
    h["tries"] += 1
    if solved and hinted:
        h["solved"] += 1
        h["streak"] = 0
        h["due"] = time.time() + 86400  # needed help: tomorrow
    elif solved:
        h["solved"] += 1
        h["streak"] += 1
        h["due"] = time.time() + 86400 * (2 ** min(h["streak"], 5))  # 2, 4, 8, ... days
    else:
        h["streak"] = 0
        h["due"] = time.time() + 600  # see it again soon
    h["last"] = time.time()
    player["drills"][key] = h
    return h


# ---------------------------------------------------------------- training: correcting a wrong move

NUDGE = {
    "missed_mate": "There's a forcing sequence. Start with checks.",
    "missed_fork": "One of your pieces can hit two things at once.",
    "missed_pin": "Something of theirs is stuck in front of a bigger piece.",
    "missed_free_piece": "Something of theirs isn't defended.",
    "missed_tactic": "Look at checks, captures and threats first.",
    "hung_piece": "What is your opponent attacking right now?",
    "ignored_threat": "What does their last move threaten?",
    "allowed_fork": "Watch the squares where one piece hits two of yours.",
    "allowed_mate": "Check every check they'd have after your move.",
    "threw_advantage": "You're winning: what is their only counterplay?",
}


def correct(player, j, reveal=False, tag=None):
    """One short coach line about a wrong move. j = server judge() result."""
    side = "White" if j["turn"] == "w" else "Black"
    opp = "Black" if side == "White" else "White"
    facts = {
        "student_plays": side,
        "student_tried": describe_line(j["fen"], [j["your_san"]])[0],
        f"{opp}_best_answer_to_it ({opp} moves first)": describe_line(j["fen_after"], j["reply_line"][:4]),
        "student_win_chance_before": round(j["win_before"]),
        "student_win_chance_after_their_move": round(j["win_after"]),
        "student_material_change_after_answer_line_in_pawns": j.get("material_change"),
        "theme": __import__("coach.puzzles", fromlist=["THEME_NAMES"]).THEME_NAMES.get(tag) or TAGS.get(tag),
    }
    if reveal:
        facts[f"the_right_move ({side})"] = describe_line(j["fen"], j["best_line"][:3])
        ask = ("ONE sentence, max 22 words: why the student's move fails (use the answer line), then name the right move "
               "and what it achieves. Mention moves by SAN exactly as given. Only say material is lost/won if the material fact says so; "
               "if material is unchanged, the problem is the position (e.g. lost chances), say that.")
    else:
        ask = ("ONE sentence, max 16 words: why the student's move fails, using the answer line. Do NOT reveal or hint at "
               "the right move. Mention moves by SAN exactly as given. Only say material is lost/won if the material fact "
               "says so; if it's 0, say what they get instead (initiative, attack, lost chances).")
    prompt = f"FACTS (the student is solving a puzzle and just tried a wrong move):\n{json.dumps(facts, indent=1)}\n\n{ask}\nAnswer as JSON: {{\"say\": \"...\"}}"
    obj, provider = llm.ask(SYSTEM, prompt, want_json=True, effort="medium")
    if obj and obj.get("say"):
        return obj["say"], provider
    # template fallback
    r = j["reply_line"][0] if j["reply_line"] else None
    lost = j.get("reply_captures")
    if j.get("reply_mates"):
        text = f"{j['your_san']} allows {r}, and that's mate."
    elif lost:
        text = f"{j['your_san']} lets them play {r}, taking your {lost}."
    elif r:
        text = f"After {j['your_san']}, {r} and your chances drop to {round(j['win_after'])}%."
    else:
        text = f"{j['your_san']} isn't it."
    if reveal:
        text += f" The move was {j['best_san']}."
    return text, None


# ---------------------------------------------------------------- game review: one line per move

_THEME_WORDS = {"fork": "a fork", "pin": "a pin", "skewer": "a skewer", "discoveredAttack": "a discovered attack",
                "doubleCheck": "a double check", "hangingPiece": None, "sacrifice": None, "promotion": "promotion",
                "backRankMate": "a back-rank mate", "smotheredMate": "a smothered mate"}
_PIECE_ORDER = ["queen", "rook", "bishop", "knight", "pawn"]


def _won(f):
    """'the rook', 'a knight and a pawn', 'two pawns' from what a line took minus what it gave."""
    took = list(f["took"])
    for p in f["lost"]:
        if p in took:
            took.remove(p)
    took.sort(key=_PIECE_ORDER.index)
    lost = list(f["lost"])
    for p in f["took"]:
        if p in lost:
            lost.remove(p)
    if lost:   # pieces went both ways: name the balance, not the list
        if took == ["rook"] and lost in (["knight"], ["bishop"]):
            return "the exchange"
        return {1: "a pawn", 2: "two pawns' worth", 3: "a piece's worth", 4: "a piece and a pawn's worth",
                5: "a rook's worth", 6: "a rook and a pawn's worth"}.get(f["net"], "material")
    if not took:
        return None
    if len(took) == 1:
        return "the " + took[0]
    if len(set(took)) == 1:
        return {2: "two", 3: "three"}.get(len(took), str(len(took))) + " " + took[0] + "s"
    return ", ".join("a " + t for t in took[:-1]) + " and a " + took[-1]


def _theme(f):
    for t in f["themes"]:
        if _THEME_WORDS.get(t):
            return _THEME_WORDS[t]
    return None


def review_comment(fen_before, m):
    """One short line about a reviewed move, built only from computed facts (no LLM: it must be true)."""
    san, best = m["san"], m.get("best_san")
    c = m["cls"]
    if c == "book":
        return "Book move.", None
    if c == "forced":
        return "The only legal move.", None
    if c == "brilliant":
        return f"{san} gives up the {m['piece']}, and it works.", None
    if c == "great":
        return f"{san} was the only move that holds.", None
    if c == "best":
        return "Best move.", None
    if c == "excellent":
        return f"Excellent. {best} was a hair better." if best else "Excellent.", None
    if c == "good":
        return f"Fine, but {best} was stronger." if best else "Fine.", None

    rf, bf = m.get("reply_facts"), m.get("best_facts")
    reply = m["reply_line"][0] if m.get("reply_line") else None
    parts = []
    # what the move allows
    if m.get("mate_against"):
        n = m["mate_against"]
        parts.append((f"{san} allows mate in {n}" if n <= 5 else f"{san} allows a forced mate") + (f", starting {reply}." if reply else "."))
    elif rf and rf["net"] >= 2 and reply:
        won, th = _won(rf), _theme(rf)
        parts.append(f"{san} allows {reply}" + (f", {th}" if th else "") + (f" winning {won}." if won else "."))
    elif rf and rf["net"] >= 1 and reply:
        parts.append(f"{san} lets {reply} win a pawn.")
    elif reply and c in ("mistake", "blunder") and m["win_after"] < 50 <= m["win_before"]:
        parts.append(f"After {san}, {reply} takes over the game.")
    elif reply and c in ("mistake", "blunder"):
        parts.append(f"{san} lets {reply} in.")
    # what was better
    if best and best != san:
        if m.get("mate_for"):
            parts.append(f"{best} mates in {m['mate_for']}." if m["mate_for"] <= 5 else f"{best} leads to a forced mate.")
        elif bf and bf["net"] - max(0, m.get("played_net", 0)) >= 2 and bf["net"] >= 2:
            won, th = _won(bf), _theme(bf)
            if th:
                parts.append(f"{best} was {th}" + (f", winning {won}." if won else "."))
            else:
                parts.append(f"{best} wins {won}." if won else f"{best} wins material.")
        elif c == "miss" and m.get("their_error"):
            parts.append(f"{best} would have punished {m['their_error']}.")
        else:
            parts.append(f"{best} was better." if c != "blunder" else f"{best} was the move.")
    if c == "miss" and not parts:
        parts.append("Missed the chance to punish their mistake.")
    return " ".join(parts) or f"{best} was better.", None


# ---------------------------------------------------------------- after a puzzle: the concept behind it

TACTIC_RULES = {
    "missed_fork": "Look for one move that hits two things.",
    "allowed_fork": "Before moving, check squares where one piece hits two of yours.",
    "missed_pin": "A piece stuck in front of a bigger one can't move: pile up on it.",
    "missed_free_piece": "Count attackers and defenders on every enemy piece.",
    "hung_piece": "Before every move: what does it leave undefended?",
    "missed_mate": "Checks first: forcing moves leave them no time.",
    "allowed_mate": "Look at every check they'd get after your move.",
    "back_rank": "Give your king an escape square (luft).",
    "ignored_threat": "Ask what their last move threatens.",
    "missed_tactic": "Checks, captures, threats: in that order.",
    "allowed_tactic": "Look two moves deep at their forcing replies.",
    "missed_forcing": "Try every check and capture, even the odd ones.",
}
# rules for the themes the puzzle generator finds in a solution (fixed text, not LLM)
THEME_RULES = {
    "fork": "Look for one move that hits two things.",
    "pin": "A piece stuck in front of a bigger one can't move: pile up on it.",
    "skewer": "Attack the big piece; what's behind it falls when it moves.",
    "hangingPiece": "After every move, count attackers and defenders on every piece.",
    "discoveredAttack": "Moving one piece can unleash another behind it.",
    "doubleCheck": "Two checks at once: only the king can move.",
    "sacrifice": "Material is only worth what it does: give it up when the line wins more.",
    "promotion": "A pawn on the seventh is worth a queen's attention.",
    "defensiveMove": "Before your own plan: what does their last move threaten?",
    "backRankMate": "A king walled in by its own pawns needs an escape square.",
    "smotheredMate": "A king boxed in by its own pieces falls to a knight.",
    "mate": "Checks first: forcing moves leave them no time.",
    "attraction": "Lure the piece onto the square where it gets hit.",
    "deflection": "Pull a defender away from the job it's doing.",
    "capturingDefender": "Take the piece that guards the target, then the target falls.",
    "trappedPiece": "A piece with no safe squares can be won: attack it.",
    "intermezzo": "Before recapturing, look for a stronger move in between.",
    "clearance": "Move your own piece out of the way to open a line.",
    "interference": "Put a piece between a defender and what it guards.",
    "xRayAttack": "A piece keeps working through the piece in front of it.",
    "quietMove": "Not every winning move is a check or a capture.",
    "zugzwang": "Sometimes the best move is one that leaves them only bad moves.",
    "attackingF2F7": "f2 and f7 are guarded only by the king early on.",
    "underPromotion": "Promote to what wins, not always a queen.",
}
THEME_ORDER = ["smotheredMate", "backRankMate", "anastasiaMate", "arabianMate", "bodenMate", "hookMate", "mate",
               "doubleCheck", "discoveredAttack", "fork", "skewer", "pin", "xRayAttack", "attraction", "deflection",
               "capturingDefender", "interference", "clearance", "intermezzo", "trappedPiece", "sacrifice",
               "underPromotion", "promotion", "zugzwang", "quietMove", "attackingF2F7", "hangingPiece", "defensiveMove"]


def describe_material(fen, ucis):
    """Net material for the side to move after the line, with a capture left hanging at the end settled
    (static exchange), so '...Qxd1' that gets recaptured isn't counted as winning a queen."""
    from .review import line_facts
    return line_facts(chess.Board(fen), ucis, n=len(ucis))["net"]


def why(fen, line_ucis, themes, worse_ucis=None):
    """Explain the concept a solved puzzle teaches. Positional puzzles get measured positional facts."""
    from .positional import RULES, compare
    b = chess.Board(fen)
    side = "White" if b.turn else "Black"
    sans, bb = [], b.copy()
    for u in line_ucis:
        m = chess.Move.from_uci(u)
        if m not in bb.legal_moves:
            break
        sans.append(bb.san(m))
        bb.push(m)
    tactical = [t for t in THEME_ORDER if t in themes]
    if "positional" in themes and worse_ucis:
        pf = compare(fen, line_ucis, worse_ucis)
        rule = RULES.get((pf["keys"] or [None])[0], "Improve your worst piece.")
        facts = {"solver": side, "solution_line": describe_line(fen, sans[:4]),
                 "positional_facts (computer-measured, the solution vs the move that was played)": {
                     "solution_gains": pf["better_move_gains"], "solution_costs": pf["better_move_costs"],
                     "solution_move": pf.get("better_move_detail"), "move_actually_played": pf.get("played_move_detail")}}
        ask = ("TWO short sentences, max 36 words total. Sentence 1: what the solution move concretely does (which piece, "
               "where, what it now attacks or controls, how many more squares). Sentence 2: what the played move "
               "failed to do. Only use the facts; no generic filler like 'improves the position'.")
        fallback = ("It's better because " + " and ".join(pf["better_move_gains"][:2]) + ".") if pf["better_move_gains"] \
            else "It improves your position without giving anything away."
    else:
        from .puzzles import THEME_NAMES
        theme = tactical[0] if tactical else None
        rule = THEME_RULES.get(theme, "Checks, captures, threats: in that order.")
        mat = describe_material(fen, line_ucis)
        facts = {"solver": side, "themes_found_by_the_computer_in_this_line": [THEME_NAMES[t] for t in tactical] or None,
                 "solution_line (solver moves first)": describe_line(fen, sans),
                 "material_change_for_solver_after_the_line_in_pawns": mat,
                 "ends_in_checkmate": bb.is_checkmate()}
        ask = ("ONE or TWO sentences, max 28 words: how this line works (which piece did the work, what it won or forced). "
               "Use SAN exactly as given. Only name an idea that is in themes_found_by_the_computer_in_this_line; "
               "only claim material won if the material fact is positive.")
        fallback = f"{THEME_NAMES.get(theme, 'The idea')}: {' '.join(sans[:3])}."
    prompt = f"FACTS about a puzzle the student just finished:\n{json.dumps(facts, indent=1)}\n\n{ask}\nAnswer as JSON: {{\"why\": \"...\"}}"
    obj, provider = llm.ask(SYSTEM, prompt, want_json=True, effort="medium")
    text = obj.get("why") if obj else None
    return {"why": text or fallback, "rule": rule, "provider": provider}
