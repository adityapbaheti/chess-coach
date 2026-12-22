"""Blunder check items come from the right move (a mistake's ply = 0-based move index)."""
from coach import blundercheck as bc

SANS = "e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6 d3 d6 O-O O-O h3 h6 Re1 a6 Nbd2 Ba7 Nf1 Be6 Ng3 Bxc4".split()


def analysis(mistake_ply=20):
    curve = [50.0] * (len(SANS) + 1)
    curve[21] = 20.0   # white's 11th move (index 20) drops white from 50 to 20
    return {"moves": SANS, "curve": curve,
            "mistakes": [{"ply": mistake_ply, "loss": 30, "refutation": ["Bxc4", "dxc4"], "tags": ["hung_piece"]}]}


GAME = {"id": "t:1", "color": "white", "opponent": "x", "end_time": 1}


def test_blunder_is_the_move_at_the_mistakes_ply():
    items = {x["verdict"]: x for x in bc.candidates(GAME, analysis())}
    b = items["blunder"]
    assert b["san"] == "Ng3" and b["move_no"] == 11 and b["ply"] == 20
    assert b["reply_san"] == "Bxc4" and b["reply_uci"] == "e6c4"
    assert b["reply_uci"] in b["legal_after"]


def test_safe_items_are_mine_tense_and_not_captures():
    for x in bc.candidates(GAME, analysis()):
        if x["verdict"] == "safe":
            assert x["ply"] % 2 == 0          # white's moves only
            assert x["ply"] >= 16             # past the opening
            assert x["san"][1:2] != "x" and "x" not in x["san"]


def test_pick_balances_blunders_and_safe(monkeypatch):
    fake = [{"key": f"b{i}", "verdict": "blunder"} for i in range(10)] + [{"key": f"s{i}", "verdict": "safe"} for i in range(10)]
    monkeypatch.setattr(bc, "candidates", lambda g, a: fake)
    items = bc.pick([GAME], {"t:1": {"moves": []}}, n=6, seed=3)
    assert len(items) == 6 and sum(x["verdict"] == "blunder" for x in items) == 3


def test_pick_prefers_unseen(monkeypatch):
    fake = [{"key": "old", "verdict": "safe"}, {"key": "new", "verdict": "safe"}]
    monkeypatch.setattr(bc, "candidates", lambda g, a: fake)
    assert [x["key"] for x in bc.pick([GAME], {"t:1": {"moves": []}}, n=1, seen={"old"})] == ["new"]
