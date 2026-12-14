"""Stockfish wrapper with a persistent FEN → eval cache."""
import math
import shutil
import sqlite3
import threading
from pathlib import Path

import chess
import chess.engine

DATA = Path(__file__).resolve().parent.parent / "data"
DATA.mkdir(exist_ok=True)
DB = DATA / "cache.sqlite"
DEPTH = 13
PV_LEN = 8

_db_lock = threading.Lock()


def _db():
    con = sqlite3.connect(DB, check_same_thread=False)
    con.execute("create table if not exists evals (fen text primary key, depth int, cp int, mate int, pv text)")
    return con


_con = _db()


def win_pct(cp=None, mate=None):
    """Win chance (0-100) for the side the score belongs to (lichess formula)."""
    if mate is not None:
        return 100.0 if mate > 0 else 0.0
    cp = max(-1500, min(1500, cp))
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def cache_key(board):
    # drop the move counters: same position, same eval
    return " ".join(board.fen().split()[:4])


class Engine:
    def __init__(self, depth=DEPTH):
        path = shutil.which("stockfish") or "/opt/homebrew/bin/stockfish"
        self.engine = chess.engine.SimpleEngine.popen_uci(path)
        self.engine.configure({"Threads": 2, "Hash": 64})
        self.depth = depth

    def close(self):
        try:
            self.engine.quit()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def evaluate(self, board):
        """Eval of `board` from the side to move: {cp, mate, pv: [uci...]}.
        Terminal positions are scored without the engine."""
        if board.is_checkmate():
            return {"cp": None, "mate": 0, "pv": []}  # side to move is mated
        if board.is_game_over(claim_draw=False):
            return {"cp": 0, "mate": None, "pv": []}
        key = cache_key(board)
        with _db_lock:
            row = _con.execute("select depth, cp, mate, pv from evals where fen=?", (key,)).fetchone()
        if row and row[0] >= self.depth:
            return {"cp": row[1], "mate": row[2], "pv": row[3].split() if row[3] else []}
        info = self.engine.analyse(board, chess.engine.Limit(depth=self.depth))
        score = info["score"].pov(board.turn)
        cp, mate = score.score(), score.mate()
        pv = [m.uci() for m in info.get("pv", [])[:PV_LEN]]
        with _db_lock:
            _con.execute("insert or replace into evals values (?,?,?,?,?)", (key, self.depth, cp, mate, " ".join(pv)))
            _con.commit()
        return {"cp": cp, "mate": mate, "pv": pv}


def score_win_pct(ev):
    """Win% for the side to move of an evaluate() result."""
    if ev["mate"] == 0:
        return 0.0
    return win_pct(ev["cp"], ev["mate"])
