"""Review math: lichess accuracy, static exchange, line facts."""
import chess

from coach import review
from coach.engine import win_pct


def test_win_pct_symmetry_and_bounds():
    assert win_pct(0) == 50
    assert abs(win_pct(300) + win_pct(-300) - 100) < 1e-9
    assert win_pct(mate=3) == 100 and win_pct(mate=-2) == 0
    assert win_pct(99999) == win_pct(1500)


def test_move_acc():
    assert review.move_acc(60, 60) == 100
    assert review.move_acc(60, 70) == 100
    assert 99 < review.move_acc(60, 59.9) <= 100
    assert review.move_acc(90, 10) < 5


def test_game_accuracy_perfect_game_is_100():
    acc = review.game_accuracy([50.0] * 40)
    assert acc == {"white": 100.0, "black": 100.0}


def test_game_accuracy_punishes_the_blunderer_only():
    curve = [50.0] * 21 + [10.0] * 19   # ply 20 → 21 is white's move: white drops 40 points, then nothing changes
    acc = review.game_accuracy(curve)
    assert acc["black"] == 100.0
    assert acc["white"] < 90


def test_see_free_piece_and_defended_piece():
    free = chess.Board("4k3/8/8/3n4/8/8/8/3QK3 w - - 0 1")    # Qxd5 wins a knight
    assert review.see(free, chess.D5) == 3
    defended = chess.Board("4k3/8/4p3/3n4/8/8/8/3QK3 w - - 0 1")   # e6 pawn defends: Qxd5 exd5 loses the queen
    assert review.see(defended, chess.D5) == 0


def test_line_facts_counts_a_trade_as_a_trade():
    # Qxd5 exd5: white gives a queen for a knight
    b = chess.Board("4k3/8/4p3/3n4/8/8/8/3QK3 w - - 0 1")
    f = review.line_facts(b, ["d1d5", "e6d5"])
    assert f["net"] == 3 - 9
    assert f["took"] == ["knight"] and f["lost"] == ["queen"]
