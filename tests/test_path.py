"""Learn path + today's session: pure logic on a fake player dict (no engine, no network, no LLM)."""
import copy

from coach import path

PROFILE = {
    "rating_now": 1000, "games": 30,
    "level": {"stage": {"n": 2}, "priority": {}},
    "patterns": [
        {"tag": "hung_piece", "kind": "cause", "count": 9, "rate": 1.7, "peers": 1.0, "vs_peers": 1.7},
        {"tag": "missed_fork", "kind": "cause", "count": 4, "rate": 0.6, "peers": 0.7, "vs_peers": 0.86},
    ],
}


def player():
    return {"profile": copy.deepcopy(PROFILE), "train_rating": 1100}


def test_first_unit_is_top_leak():
    v = path.view(player())
    assert v["mode"] == "fix"
    assert v["unit"]["tag"] == "hung_piece"


def test_six_clean_puzzles_start_the_game_target():
    p = player()
    event = None
    for _ in range(path.MASTER_N):
        _, event = path.record(p, "hung_piece", solved=True, hinted=False)
    assert event and event["kind"] == "play"
    assert path.stage_of(p, "hung_piece") == "play"
    assert path.view(p)["unit"]["tag"] == "missed_fork"


def test_helped_solves_alone_do_not_pass():
    p = player()
    for _ in range(path.MASTER_N):
        path.record(p, "hung_piece", solved=True, hinted=True)   # 0.5 each < 0.75
    assert path.stage_of(p, "hung_piece") == "practise"


def test_session_first_visit_has_no_since():
    s = path.session(player(), now=1_000_000)
    assert s["first"] and s["since"] is None
    assert s["leak"]["tag"] == "hung_piece"
    assert s["leak"]["worse"] is True
    assert s["habit"] == path.HABITS["hung_piece"]
    assert s["n"] == path.SESSION_N


def test_session_reports_change_since_last_visit():
    p = player()
    path.session(p, now=1_000_000)
    p["profile"]["rating_now"] = 1035
    p["train_rating"] = 1060
    s = path.session(p, now=1_000_000 + path.SESSION_GAP + 1)
    assert s["since"]["rating_delta"] == 35
    assert s["since"]["puzzle_delta"] == -40
    assert len(p["sessions"]) == 2


def test_same_session_does_not_add_snapshots():
    p = player()
    path.session(p, now=1_000_000)
    s = path.session(p, now=1_000_000 + 60)
    assert len(p["sessions"]) == 1 and s["since"] is None


def test_running_game_target_sets_the_habit():
    p = player()
    for _ in range(path.MASTER_N):
        path.record(p, "hung_piece", solved=True, hinted=False)   # starts hung_piece's game target
    s = path.session(p, now=2_000_000)
    assert s["play"] and s["habit"] == path.HABITS["hung_piece"]


def test_elevate_habit_is_a_habit_not_the_lesson():
    for tag, h in path.ELEVATE_HABITS.items():
        assert h != path.CONCEPTS[tag][1] and len(h) < 110
    assert set(path.ELEVATE_HABITS) == set(path.CONCEPTS)
