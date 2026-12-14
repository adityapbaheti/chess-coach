"""Download a player's recent games from chess.com or lichess as normalised dicts."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

UA = "chess-coach/0.1 (local study tool)"


class FetchError(Exception):
    pass


def _get(url, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise FetchError("No player with that username.") from e
        if e.code == 429:
            raise FetchError("The site is rate-limiting us. Wait a minute and try again.") from e
        raise FetchError(f"The site answered with an error ({e.code}).") from e
    except urllib.error.URLError as e:
        raise FetchError("Couldn't reach the site. Check your internet connection.") from e


def _result_for(color, white_result, black_result):
    mine = white_result if color == "white" else black_result
    if mine == "win":
        return "win"
    if mine in ("agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"):
        return "draw"
    return "loss"


def _opening_from_pgn(pgn):
    m = re.search(r'\[ECOUrl "[^"]*/openings/([^"]+)"\]', pgn)
    if m:
        name = urllib.parse.unquote(m.group(1)).replace("-", " ")
        # chess.com appends the moves ("...Defense 2.Nf3 d6"): keep the name only
        name = re.split(r"\s*\.*\d+\.", name)[0]
        return name.strip(" .")
    m = re.search(r'\[Opening "([^"]+)"\]', pgn)
    return m.group(1) if m else "Unknown opening"


def chesscom_games(username, limit=40, time_classes=None):
    user = username.strip().lower()
    archives = json.loads(_get(f"https://api.chess.com/pub/player/{urllib.parse.quote(user)}/games/archives"))["archives"]
    games = []
    for url in reversed(archives):
        try:
            month = json.loads(_get(url)).get("games", [])
        except FetchError:
            continue  # chess.com sometimes 404s the current month while it's listed
        for g in reversed(month):
            if g.get("rules") != "chess" or "pgn" not in g:
                continue
            if time_classes and g.get("time_class") not in time_classes:
                continue
            color = "white" if g["white"]["username"].lower() == user else "black"
            opp = g["black"] if color == "white" else g["white"]
            me = g[color]
            games.append({
                "id": "chesscom:" + g["url"].rsplit("/", 1)[-1],
                "site": "chesscom",
                "url": g["url"],
                "pgn": g["pgn"],
                "color": color,
                "opponent": opp["username"],
                "my_rating": me.get("rating"),
                "opp_rating": opp.get("rating"),
                "result": _result_for(color, g["white"]["result"], g["black"]["result"]),
                "how": me["result"] if me["result"] != "win" else opp["result"],
                "time_class": g.get("time_class"),
                "time_control": g.get("time_control"),
                "end_time": g.get("end_time"),
                "opening": _opening_from_pgn(g["pgn"]),
            })
            if len(games) >= limit:
                return games
    if not games:
        raise FetchError("That player has no standard chess games we can read.")
    return games


def lichess_games(username, limit=40, time_classes=None):
    user = username.strip()
    params = {"max": limit, "clocks": "true", "opening": "true", "pgnInJson": "true", "rated": "true"}
    if time_classes:
        params["perfType"] = ",".join(time_classes)
    body = _get(f"https://lichess.org/api/games/user/{urllib.parse.quote(user)}?{urllib.parse.urlencode(params)}",
                accept="application/x-ndjson")
    games = []
    for line in body.splitlines():
        if not line.strip():
            continue
        g = json.loads(line)
        if g.get("variant") != "standard":
            continue
        w = g["players"]["white"].get("user", {}).get("name", "")
        color = "white" if w.lower() == user.lower() else "black"
        opp_color = "black" if color == "white" else "white"
        winner = g.get("winner")
        result = "draw" if not winner else ("win" if winner == color else "loss")
        clock = g.get("clock") or {}
        games.append({
            "id": "lichess:" + g["id"],
            "site": "lichess",
            "url": "https://lichess.org/" + g["id"],
            "pgn": g["pgn"],
            "color": color,
            "opponent": g["players"][opp_color].get("user", {}).get("name", "Anonymous"),
            "my_rating": g["players"][color].get("rating"),
            "opp_rating": g["players"][opp_color].get("rating"),
            "result": result,
            "how": g.get("status"),
            "time_class": g.get("speed"),
            "time_control": f'{clock.get("initial", 0)}+{clock.get("increment", 0)}' if clock else None,
            "end_time": (g.get("lastMoveAt") or 0) // 1000,
            "opening": (g.get("opening") or {}).get("name", "Unknown opening"),
        })
    if not games:
        raise FetchError("That player has no rated standard games we can read.")
    return games


def fetch_games(site, username, limit=40, time_classes=None):
    if site == "lichess":
        return lichess_games(username, limit, time_classes)
    return chesscom_games(username, limit, time_classes)


def puzzle_rating(site, username):
    """The player's puzzle rating on the site, as a starting point for puzzle difficulty here.
    lichess publishes the current one. chess.com only publishes the highest and lowest ever, so take
    the peak minus a margin (peaks overstate). Returns (rating, note) or (None, None)."""
    try:
        if site == "lichess":
            d = json.loads(_get(f"https://lichess.org/api/user/{urllib.parse.quote(username)}"))
            p = (d.get("perfs") or {}).get("puzzle")
            if p and p.get("games", 0) >= 10:
                return int(p["rating"]), "lichess puzzle rating"
            return None, None
        d = json.loads(_get(f"https://api.chess.com/pub/player/{urllib.parse.quote(username.lower())}/stats"))
        hi = ((d.get("tactics") or {}).get("highest") or {}).get("rating")
        if hi:
            return int(hi) - 150, "chess.com best puzzle rating minus 150"
    except (FetchError, ValueError, KeyError):
        pass
    return None, None
