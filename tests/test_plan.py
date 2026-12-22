"""Plan ideas on fixed positions with fixed engine lines (no engine needed)."""
import chess

from coach import plan


def kinds(fen, pv, win=None):
    return [i["kind"] for i in plan.ideas(chess.Board(fen), pv, win)["ideas"]]


def test_rook_to_open_file():
    # c-file has no pawns; engine plays Rc1
    fen = "r4rk1/pp3ppp/2n1pn2/8/3P4/2N1PN2/PP3PPP/R4RK1 w - - 0 15"
    ideas = plan.ideas(chess.Board(fen), ["a1c1", "a8c8"])["ideas"]
    assert ideas[0]["kind"] == "rook_file"
    assert "open c-file" in ideas[0]["text"]
    assert ideas[0]["san"] == "Rac1"


def test_knight_to_outpost():
    # d5 defended by e4, no black c/e pawns can chase it (c- and e-pawns gone)
    fen = "r4rk1/pp3pp1/3p3p/8/4P3/2N5/PP3PPP/R4RK1 w - - 0 18"
    assert plan.outposts(chess.Board(fen), chess.WHITE) >= {chess.D5}
    assert kinds(fen, ["c3d5", "f8e8"]) == ["outpost"]


def test_castling_is_king_safety_and_development():
    fen = "rnbqk2r/pppp1ppp/5n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4"
    ks = kinds(fen, ["e1g1", "e8g8", "b1c3", "d7d6"])
    assert ks[0] == "king_safety" and "develop" in ks


def test_pawn_break_detected():
    b = chess.Board("r1bqk2r/pp2bppp/2n1pn2/2pp4/3P4/2PBPN2/PP1N1PPP/R1BQK2R w KQkq - 0 7")
    assert plan.is_break(b, chess.Move.from_uci("e3e4"))       # hits d5
    assert not plan.is_break(b, chess.Move.from_uci("h2h3"))


def test_winning_line_is_called_a_tactic_not_a_plan():
    fen = "4k3/8/8/3n4/8/8/8/3QK3 w - - 0 1"   # Qxd5 wins a knight
    out = plan.ideas(chess.Board(fen), ["d1d5"])
    assert [i["kind"] for i in out["ideas"]] == ["tactic"]


def test_ideas_only_from_engine_moves():
    fen = "r4rk1/pp3ppp/2n1pn2/8/3P4/2N1PN2/PP3PPP/R4RK1 w - - 0 15"
    out = plan.ideas(chess.Board(fen), ["h2h3", "a8c8"])   # engine plays a quiet h3: no rook idea invented
    assert all(i["kind"] != "rook_file" for i in out["ideas"])


def test_stance():
    fen = "r4rk1/pp3ppp/2n1pn2/8/3P4/2N1PN2/PP3PPP/R4RK1 w - - 0 15"
    assert "winning" in plan.ideas(chess.Board(fen), [], 90)["stance"]
    assert plan.ideas(chess.Board(fen), [], 50)["stance"] is None
