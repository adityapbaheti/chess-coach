"""The lichess puzzle database (database.lichess.org, CC0): millions of puzzles, each rated by millions of
real solves and tagged with themes. We keep the well-established ones in data/lichess.sqlite.

lichess format: FEN is the position BEFORE the opponent's last move; Moves[0] is that move, the rest
is the solution. We store the position after Moves[0] (solver to move) and the solution line.

Import:  .venv/bin/python -m coach.lichess_db data/lichess_puzzles/lichess_db_puzzle.csv
"""
import csv
import os
import random
import sqlite3
import sys
import threading

import chess

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(HERE, "data", "lichess.sqlite")

# keep: settled rating, enough plays, players liked it
MAX_RD, MIN_PLAYS, MIN_POP = 90, 300, 80

_lock = threading.Lock()
_con = None


def con():
    global _con
    if _con is None and os.path.exists(DB):
        _con = sqlite3.connect(DB, check_same_thread=False)
    return _con


def available():
    c = con()
    if not c:
        return False
    try:
        return c.execute("select count(*) from puzzles").fetchone()[0] > 0
    except sqlite3.Error:
        return False


def build(csv_path):
    if os.path.exists(DB):
        os.remove(DB)
    c = sqlite3.connect(DB)
    c.executescript("""
        pragma journal_mode=off; pragma synchronous=off;
        create table puzzles (id text primary key, fen text, line text, rating int, plays int, themes text);
        create table theme (theme text, rating int, id text);
    """)
    kept = seen = 0
    rows, trows = [], []
    with open(csv_path, newline="") as f:
        for r in csv.DictReader(f):
            seen += 1
            try:
                if int(r["RatingDeviation"]) > MAX_RD or int(r["NbPlays"]) < MIN_PLAYS or int(r["Popularity"]) < MIN_POP:
                    continue
                b = chess.Board(r["FEN"])
                moves = r["Moves"].split()
                b.push(chess.Move.from_uci(moves[0]))
            except (ValueError, KeyError, IndexError):
                continue
            rating = int(r["Rating"])
            rows.append((r["PuzzleId"], b.fen(), " ".join(moves[1:]), rating, int(r["NbPlays"]), r["Themes"]))
            trows += [(t, rating, r["PuzzleId"]) for t in r["Themes"].split()]
            kept += 1
            if len(rows) >= 50000:
                c.executemany("insert or ignore into puzzles values (?,?,?,?,?,?)", rows)
                c.executemany("insert into theme values (?,?,?)", trows)
                rows, trows = [], []
                print(f"{seen} read, {kept} kept", flush=True)
    c.executemany("insert or ignore into puzzles values (?,?,?,?,?,?)", rows)
    c.executemany("insert into theme values (?,?,?)", trows)
    c.execute("create index theme_rating on theme (theme, rating)")
    c.commit()
    c.execute("vacuum")
    c.close()
    print(f"done: {seen} read, {kept} kept")


def pick(themes, lo, hi, n, exclude=()):
    """n random puzzles with any of `themes`, rated lo..hi. Returns dicts."""
    c = con()
    if not c or n <= 0:
        return []
    ids = []
    with _lock:
        for t in themes:
            ids += [r[0] for r in c.execute(
                "select id from theme where theme=? and rating between ? and ? order by random() limit ?",
                (t, lo, hi, n * 3))]
        ids = [i for i in dict.fromkeys(ids) if "li:" + i not in exclude]
        random.shuffle(ids)
        out = []
        for i in ids[:n]:
            r = c.execute("select id, fen, line, rating, plays, themes from puzzles where id=?", (i,)).fetchone()
            if r:
                out.append({"id": r[0], "fen": r[1], "line": r[2].split(), "rating": r[3], "plays": r[4],
                            "themes": r[5].split()})
    return out


def get(pid):
    c = con()
    if not c:
        return None
    with _lock:
        r = c.execute("select id, fen, line, rating, plays, themes from puzzles where id=?", (pid,)).fetchone()
    return r and {"id": r[0], "fen": r[1], "line": r[2].split(), "rating": r[3], "plays": r[4], "themes": r[5].split()}


if __name__ == "__main__":
    build(sys.argv[1])
