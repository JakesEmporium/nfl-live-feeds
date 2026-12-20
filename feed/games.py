"""Games and rosters job: read the next week's NFL games and all 32 rosters from ESPN.

Saves games (with each team's two windows) and today's rosters to the database. The
listener re-reads both every 10 minutes: windows decide when gameday and gametime
accounts get in, and rosters decide which team a player's words count for.

The two windows, in each team's own local time (README, "Game windows"):

    gameday    8am to midnight on the day of the game
    gametime   from 1 hour before kickoff, for 6 hours

A post counts as in the gameday window if it's in either, so a late kickoff's gametime
keeps it going past midnight. Postponed and cancelled games have no windows.

ESPN's public JSON is unofficial and can change, so if a fetch fails the last good data
is kept and a warning logged. Counted: regular season and playoffs. Skipped: preseason,
and the Pro Bowl (its "teams" are the AFC and NFC, not NFL teams).

NFL weeks: most games are on Sunday, plus Thursday and Monday nights (and Saturdays late in
the season), so a team usually has one game day a week.

Run it from the repo root (on the Pi, a systemd timer runs it about 6am and noon Eastern):

    .venv/bin/python -m feed.games
"""

import json
import logging
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from feed import db

log = logging.getLogger("games")

ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"

# ESPN's abbreviations are the codes used everywhere here (WSH, LAR, LAC, JAX...). Kept as a
# table so a renamed team or a changed abbreviation is a one-line fix.
ESPN_CODES: dict[str, str] = {}

# Each team's home time zone; its windows follow its own clock.
TEAM_TIMEZONES = {
    "ARI": "America/Phoenix", "ATL": "America/New_York", "BAL": "America/New_York",
    "BUF": "America/New_York", "CAR": "America/New_York", "CHI": "America/Chicago",
    "CIN": "America/New_York", "CLE": "America/New_York", "DAL": "America/Chicago",
    "DEN": "America/Denver", "DET": "America/Detroit", "GB": "America/Chicago",
    "HOU": "America/Chicago", "IND": "America/Indiana/Indianapolis", "JAX": "America/New_York",
    "KC": "America/Chicago", "LAC": "America/Los_Angeles", "LAR": "America/Los_Angeles",
    "LV": "America/Los_Angeles", "MIA": "America/New_York", "MIN": "America/Chicago",
    "NE": "America/New_York", "NO": "America/Chicago", "NYG": "America/New_York",
    "NYJ": "America/New_York", "PHI": "America/New_York", "PIT": "America/New_York",
    "SEA": "America/Los_Angeles", "SF": "America/Los_Angeles", "TB": "America/New_York",
    "TEN": "America/Chicago", "WSH": "America/New_York",
}

SEASON_TYPES = {2: "regular", 3: "playoffs"}  # ESPN's codes; 1 is preseason, 4 the offseason
NO_WINDOWS = {"STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_CANCELLED"}
EASTERN = ZoneInfo("America/New_York")  # ESPN's scoreboard dates are US dates

GAMEDAY_START = time(8, 0)
GAMETIME_BEFORE = timedelta(hours=1)
GAMETIME_LENGTH = timedelta(hours=6)  # as for the NBA; an NFL game runs about 3 hours 15 minutes
DAYS_AHEAD = 7
MIN_ROSTER = 40  # fewer players than this means ESPN sent something odd; keep the old one

# ESPN's roster groups that count as the team's players. The practice squad is left out:
# rarely talked about, and over 500 more names across the league.
ROSTER_GROUPS = ("offense", "defense", "specialTeam", "injuredReserveOrOut", "suspended")


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def code(espn_abbreviation: str) -> str | None:
    """Our team code for an ESPN abbreviation, or None if it isn't one of the 32 teams."""
    team = ESPN_CODES.get(espn_abbreviation, espn_abbreviation)
    return team if team in TEAM_TIMEZONES else None


def stamp(moment: datetime) -> str:
    """UTC ISO 8601 to the second, the same shape as posts.seen_at, so text compares work."""
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def parse_game(event: dict) -> dict | None:
    """One ESPN scoreboard event as a games row, or None if it isn't a counted game."""
    if event.get("season", {}).get("type") not in SEASON_TYPES:
        return None
    competition = event["competitions"][0]
    sides = {c["homeAway"]: code(c["team"]["abbreviation"]) for c in competition["competitors"]}
    if not sides.get("home") or not sides.get("away"):
        return None  # the Pro Bowl and other exhibitions
    kickoff = datetime.fromisoformat(event["date"].replace("Z", "+00:00"))
    return {
        "game_id": str(event["id"]),
        "kickoff": stamp(kickoff),
        "time_known": 1 if competition.get("timeValid", True) else 0,
        "home": sides["home"],
        "away": sides["away"],
        "season_type": SEASON_TYPES[event["season"]["type"]],
        "status": competition["status"]["type"]["name"],
    }


def windows(game: dict) -> list[dict]:
    """Both teams' windows for one game: game_windows rows (none if it's off)."""
    if game["status"] in NO_WINDOWS:
        return []
    kickoff = datetime.fromisoformat(game["kickoff"])
    rows = []
    for team, opponent in ((game["home"], game["away"]), (game["away"], game["home"])):
        local = ZoneInfo(TEAM_TIMEZONES[team])
        day = kickoff.astimezone(local).date() if game["time_known"] else \
            kickoff.astimezone(EASTERN).date()
        gameday_start = datetime.combine(day, GAMEDAY_START, local)
        gameday_end = datetime.combine(day + timedelta(days=1), time(0, 0), local)
        rows.append({
            "game_id": game["game_id"], "team": team, "opponent": opponent,
            "gameday_start": stamp(gameday_start), "gameday_end": stamp(gameday_end),
            # No kickoff time yet: no gametime window until ESPN has one.
            "gametime_start": stamp(kickoff - GAMETIME_BEFORE) if game["time_known"] else None,
            "gametime_end": stamp(kickoff - GAMETIME_BEFORE + GAMETIME_LENGTH)
            if game["time_known"] else None,
        })
    return rows


def fetch_games(today: date, fetch=get) -> list[dict] | None:
    """Games from yesterday to a week ahead (US dates). None if any day failed."""
    games = []
    for offset in range(-1, DAYS_AHEAD + 1):
        day = today + timedelta(days=offset)
        try:
            board = fetch(f"{ESPN}/scoreboard?dates={day:%Y%m%d}")
        except Exception as exc:
            log.warning("couldn't read ESPN's games for %s (%s); keeping the last good data",
                        day, exc)
            return None
        games += [g for g in map(parse_game, board.get("events", [])) if g]
    return games


def roster_players(roster: dict) -> list[str]:
    """Player names from one ESPN roster: its groups by position, without the practice squad."""
    return [a["fullName"] for group in roster["athletes"]
            if group.get("position") in ROSTER_GROUPS for a in group.get("items", [])]


def fetch_rosters(fetch=get) -> dict[str, list[str]]:
    """{team: players} for every team ESPN answered for sensibly; others are left out."""
    rosters = {}
    try:
        teams = fetch(f"{ESPN}/teams")["sports"][0]["leagues"][0]["teams"]
    except Exception as exc:
        log.warning("couldn't read ESPN's team list (%s); keeping the last good rosters", exc)
        return {}
    for entry in teams:
        team = code(entry["team"]["abbreviation"])
        if not team:
            continue
        try:
            players = roster_players(fetch(f"{ESPN}/teams/{entry['team']['id']}/roster"))
        except Exception as exc:
            log.warning("couldn't read the %s roster (%s); keeping the last good one", team, exc)
            continue
        if len(players) < MIN_ROSTER:
            log.warning("ESPN sent %d players for %s; keeping the last good roster", len(players), team)
            continue
        rosters[team] = players
    return rosters


def run(conn, fetch=get, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    games = fetch_games(now.astimezone(EASTERN).date(), fetch)
    if games is not None:
        for game in games:
            db.save_game(conn, game, windows(game), stamp(now))
        log.info("saved %d games", len(games))
    rosters = fetch_rosters(fetch)
    for team, players in rosters.items():
        db.save_roster(conn, team, players, stamp(now))
    log.info("saved rosters for %d teams", len(rosters))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    conn = db.connect()
    try:
        run(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
