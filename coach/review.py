"""Game review: classify every move of both players, chess.com style.

All judgements come from Stockfish (depth 16, cached by FEN) plus python-chess board facts.
Thresholds are chess.com's published expected-points table (support.chess.com 8572705), with
expected points = lichess win% / 100:
  book       still inside a named opening (lichess chess-openings list)
  forced     only legal move
  brilliant  best-or-near-best move that is a real, legal sacrifice and keeps a good position,
             not already completely winning
  great      the only good move (second-best loses ≥ 15), not just punishing their mistake
             and not a routine recapture
  best       engine's move (or loss < 0.5)
  excellent  loss < 2 · good < 5
  miss       their mistake (≥ 15) gave you a real chance (≥ 60%) and this move lets it go (loss ≥ 10)
  inaccuracy 5–10 · mistake 10–20 · blunder ≥ 20
Accuracy: lichess (lila AccuracyPercent.scala): per move 103.1668·e^(−0.04354·loss) − 3.1669 + 1,
game = mean of the volatility-weighted mean and the harmonic mean.
"""
import os
import statistics
import io
import json
import math
import sqlite3
import threading

import chess
import chess.engine
import chess.pgn

from .engine import DB, cache_key, win_pct
from .motifs import NAME, move_accuracy

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
POSITIVE = ("book", "forced", "brilliant", "great", "best", "excellent", "good")
ORDER = ("brilliant", "great", "best", "excellent", "good", "book", "forced", "inaccuracy", "mistake", "miss", "blunder")
DEPTH = 16

_lock = threading.Lock()
_con = sqlite3.connect(DB, check_same_thread=False)
_con.execute("create table if not exists second_best (fen text primary key, loss real)")
_con.execute("create table if not exists reviews (game_id text primary key, version int, data text)")
_con.commit()
VERSION = 8   # 5: chess.com thresholds, book, lichess accuracy, depth 16, facts per error

_book = None


def book():
    """Every position (EPD) reached inside a named opening line."""
    global _book
    if _book is None:
        _book = set()
        d = os.path.join(HERE, "data", "openings")
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            for line in open(os.path.join(d, f)).read().splitlines()[1:]:
                parts = line.split("\t")
                if len(parts) < 3:
                    continue
                b = chess.Board()
                for tok in parts[2].split():
                    if tok[0].isdigit():
                        continue
                    try:
                        b.push_san(tok)
                    except ValueError:
                        break
                    _book.add(b.epd())
    return _book


def move_acc(before, after):
    """lichess per-move accuracy from the mover's win% before and after."""
    if after >= before:
        return 100.0
    return max(0.0, min(100.0, 103.1668100711649 * math.exp(-0.04354415386753951 * (before - after)) - 3.166924740191411 + 1))


def game_accuracy(curve):
    """lichess game accuracy per colour from the white-POV win% curve (one value per position)."""
    n = len(curve)
    if n < 2:
        return {"white": None, "black": None}
    ws = max(2, min(8, (n - 1) // 10))
    wins = [curve[:ws]] * (ws - 2) + [curve[i:i + ws] for i in range(n - ws + 1)]
    weights = [max(0.5, min(12.0, statistics.pstdev(w))) for w in wins]
    out = {}
    for color, start in (("white", 0), ("black", 1)):
        accs, ws_ = [], []
        for i in range(start, n - 1, 2):
            a, b = curve[i], curve[i + 1]
            if color == "black":
                a, b = 100 - a, 100 - b
            accs.append(move_acc(a, b))
            ws_.append(weights[i] if i < len(weights) else 1.0)
        if not accs:
            out[color] = None
            continue
        weighted = sum(a * w for a, w in zip(accs, ws_)) / sum(ws_)
        harmonic = len(accs) / sum(1 / max(a, 1.0) for a in accs)
        out[color] = round((weighted + harmonic) / 2, 1)
    return out


def _material(b, color):
    return sum(VAL[p.piece_type] * (1 if p.color == color else -1) for p in b.piece_map().values())


def line_facts(board, ucis, n=6):
    """What a line does for the side to move: net material, pieces taken, mate, themes (python-chess only)."""
    from .puzzles import themes_for
    b = board.copy()
    me = b.turn
    start = _material(b, me)
    took, lost, played = [], [], []
    for u in ucis[:n]:
        m = chess.Move.from_uci(u)
        if m not in b.legal_moves:
            break
        cap = b.piece_at(m.to_square)
        if cap:
            (took if b.turn == me else lost).append(NAME[cap.piece_type])
        played.append(u)
        b.push(m)
    net = _material(b, me) - start
    if played:   # a line cut off mid-exchange: settle the last capture square by static exchange
        sq = chess.Move.from_uci(played[-1]).to_square
        piece = b.piece_at(sq)
        adj = see(b, sq) if piece else 0
        if adj:
            net += adj if b.turn == me else -adj
            (took if b.turn == me else lost).append(NAME[piece.piece_type])
    mate = b.is_checkmate() and b.turn != me
    try:
        themes = sorted(themes_for(board, played, "mate" if mate else "tactic"))
    except Exception:
        themes = []
    return {"net": net, "took": took, "lost": lost, "mate": mate, "themes": themes}


def _score(ev):
    return win_pct(ev["cp"], ev["mate"]) if ev["cp"] is not None or ev["mate"] else (0.0 if ev["mate"] == 0 else 50.0)


def _second_best_loss(engine, board, best_win):
    """Win% the second-best move gives up versus the best (multipv 2), cached."""
    key = cache_key(board)
    with _lock:
        row = _con.execute("select loss from second_best where fen=?", (key,)).fetchone()
    if row:
        return row[0]
    infos = engine.engine.analyse(board, chess.engine.Limit(depth=14), multipv=2)
    loss = 0.0
    if len(infos) > 1:
        s = infos[1]["score"].pov(board.turn)
        loss = max(0.0, best_win - win_pct(s.score(), s.mate()))
    with _lock:
        _con.execute("insert or replace into second_best values (?,?)", (key, loss))
        _con.commit()
    return loss


def see(board, sq):
    """Static exchange on `sq` for the side to move, LEGAL captures only (pins and checks count):
    material it can win there, cheapest capturer first, either side free to stop."""
    target = board.piece_at(sq)
    if not target:
        return 0
    caps = [m for m in board.legal_moves if m.to_square == sq and not m.promotion]
    if not caps:
        return 0
    m = min(caps, key=lambda m: VAL[board.piece_type_at(m.from_square)] or 100)
    b = board.copy(stack=False)
    b.push(m)
    gain = (VAL[target.piece_type] or 100) - see(b, sq)
    return max(0, gain)


def _is_sacrifice(before, move):
    """A real sacrifice: after `move` the opponent can LEGALLY win material by capturing
    (the moved piece, or a piece the move left hanging), net of anything the move itself took."""
    piece = before.piece_at(move.from_square)
    if not piece or piece.piece_type == chess.KING:
        return False
    took = before.piece_at(move.to_square)
    gained = VAL[took.piece_type] if took else (1 if before.is_en_passant(move) else 0)
    after = before.copy()
    after.push(move)
    if after.is_checkmate():
        return False
    me = piece.color
    worst = 0
    for sq, p in after.piece_map().items():
        if p.color != me or p.piece_type == chess.KING or (p.piece_type == chess.PAWN and sq != move.to_square):
            continue
        lost = see(after, sq)
        if lost and sq != move.to_square:
            # only count a piece the move newly left hanging, not one that was already en prise
            b0 = before.copy(stack=False)
            b0.push(chess.Move.null()) if not b0.is_check() else None
            if not b0.is_check() and see(b0, sq) >= lost:
                continue
        worst = max(worst, lost)
    return worst - gained >= 2


def _sans(board, ucis, n=5):
    out, b = [], board.copy()
    for u in ucis[:n]:
        m = chess.Move.from_uci(u)
        if m not in b.legal_moves:
            break
        out.append(b.san(m))
        b.push(m)
    return out


def _fens(board, ucis, n=5):
    out, b = [], board.copy()
    for u in ucis[:n]:
        m = chess.Move.from_uci(u)
        if m not in b.legal_moves:
            break
        b.push(m)
        out.append(b.fen())
    return out


def review(game_id, pgn_text, engine, progress=None):
    with _lock:
        row = _con.execute("select version, data from reviews where game_id=?", (game_id,)).fetchone()
    if row and row[0] == VERSION:
        return json.loads(row[1])

    pgn = chess.pgn.read_game(io.StringIO(pgn_text))
    board = pgn.board()
    nodes = list(pgn.mainline())
    boards = [board.copy()]
    for n in nodes:
        board.push(n.move)
        boards.append(board.copy())
    evals = []
    for i, b in enumerate(boards):
        evals.append(engine.evaluate(b))
        if progress:
            progress(i + 1, len(boards))

    curve = [round(_score(ev) if b.turn else 100 - _score(ev), 1) for b, ev in zip(boards, evals)]
    bk = book()
    in_book = True
    moves, prev_loss = [], 0.0
    for i, node in enumerate(nodes):
        before, after, mv = boards[i], boards[i + 1], node.move
        ev_b, ev_a = evals[i], evals[i + 1]
        wb, wa = _score(ev_b), 100 - _score(ev_a)
        loss = max(0.0, wb - wa)
        best = chess.Move.from_uci(ev_b["pv"][0]) if ev_b["pv"] else None
        legal = before.legal_moves.count()
        if mv == best:   # the engine's own move is never marked down for depth noise
            loss, wa = 0.0, max(wa, wb)
        in_book = in_book and after.epd() in bk
        mating = ev_a["mate"] is not None and ev_a["mate"] < 0   # opponent is getting mated
        sac_ok = lambda: (wb < 97 or mating) and wa >= 45 and _is_sacrifice(before, mv)
        last = nodes[i - 1].move if i else None
        recapture = last is not None and boards[i - 1].is_capture(last) and mv.to_square == last.to_square
        punish = prev_loss >= 15 and wb >= 60   # their mistake handed you a real chance

        if in_book:
            cls = "book"
        elif legal == 1:
            cls = "forced"
        elif punish and loss >= 10 and not (loss >= 20 and wa < 40):
            cls = "miss"
        elif loss >= 20:
            cls = "blunder"
        elif loss >= 10:
            cls = "mistake"
        elif loss >= 5:
            cls = "inaccuracy"
        elif mv == best or loss < 0.5:
            cls = "best"
            if sac_ok():
                cls = "brilliant"
            elif not punish and not recapture and 8 < wb < 92 and _second_best_loss(engine, before, wb) >= 15:
                cls = "great"
        elif loss < 2:
            cls = "brilliant" if sac_ok() else "excellent"
        else:
            cls = "good"

        m = {
            "ply": i + 1, "san": before.san(mv), "uci": mv.uci(), "color": "white" if before.turn else "black",
            "cls": cls, "loss": round(loss, 1), "win_before": round(wb, 1), "win_after": round(wa, 1),
            "acc": round(move_acc(wb, wa), 1),
            "best_uci": best.uci() if best else None, "best_san": before.san(best) if best else None,
            "best_line": _sans(before, ev_b["pv"]), "best_line_uci": ev_b["pv"][:5], "best_line_fens": _fens(before, ev_b["pv"]),
            "reply_line": _sans(after, ev_a["pv"], 4), "reply_uci": ev_a["pv"][0] if ev_a["pv"] else None,
            "piece": NAME[before.piece_at(mv.from_square).piece_type],
        }
        if cls in ("inaccuracy", "mistake", "miss", "blunder"):
            rf = line_facts(after, ev_a["pv"])     # what they get now
            cap = chess.PAWN if before.is_en_passant(mv) else before.piece_type_at(mv.to_square)
            if cap:   # count it from before the move: Qxf6+ Kxf6 is a trade, not "winning the queen"
                rf["net"] -= VAL[cap]
                rf["lost"].append(NAME[cap])
            m["reply_facts"] = rf
            m["best_facts"] = line_facts(before, ev_b["pv"])     # what the better move got
            # what the played move's own line got, so "X wins a piece" is only said if it's MORE than the move played
            m["played_net"] = line_facts(before, [mv.uci()] + ev_a["pv"][:5])["net"]
            m["mate_against"] = ev_a["mate"] if ev_a["mate"] and ev_a["mate"] > 0 else None
            m["mate_for"] = ev_b["mate"] if ev_b["mate"] and ev_b["mate"] > 0 else None
        if cls == "miss" and i:
            m["their_error"] = moves[-1]["san"]
        moves.append(m)
        prev_loss = loss

    accs = game_accuracy(curve)
    summary = {}
    for color in ("white", "black"):
        mine = [m for m in moves if m["color"] == color]
        counts = {c: sum(1 for m in mine if m["cls"] == c) for c in ORDER}
        summary[color] = {"accuracy": accs[color], "counts": counts}
    out = {"game_id": game_id, "curve": curve, "moves": moves, "summary": summary, "order": ORDER,
           "headers": dict(pgn.headers)}
    with _lock:
        _con.execute("insert or replace into reviews values (?,?,?)", (game_id, VERSION, json.dumps(out)))
        _con.commit()
    return out
