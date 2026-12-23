"""Listener: read new Bluesky posts from Jetstream and save the NFL ones.

Jetstream is a public stream of everything happening on Bluesky, sent as JSON over a
websocket. We ask it for posts only (the `app.bsky.feed.post` collection), so each
message is one post being created, edited or deleted.

For each new English (or untagged) post, feed/scoring.py adds up its points for every
team (its text, link card and image alt text together); posts reaching the threshold for
any team are saved to SQLite (feed/db.py) with the teams and phrases that matched.
Posts by accounts in an active tier for a team (see feed/tiers.py) are saved whatever
they score or whatever language they're in, marked with via_tier for that team. Writer
and team accounts are always active; gameday and gametime accounts only during their
team's game windows (feed/games.py), counting both teams' windows for a game, since the
opponent's feed uses its own clock. A post that comes during a team's game windows is
tagged with that game, which is how the feed query finds opponent posts on game days.
Posts that just miss (one point short, with one of a team's own words) go in a separate
table, near_misses, which the feeds never read.
When an author deletes a saved post, its text is removed and it's marked deleted.
Edits are ignored, so a saved post keeps its original text.

The listener remembers how far it has read (Jetstream's "cursor", a timestamp). About
once a minute it checks that it's keeping up with the live stream, and saves the cursor
only if it is. If the connection drops, goes silent or falls behind, it reconnects,
resuming two minutes before the saved cursor; posts it already has are skipped.

Run it from the repo root:

    .venv/bin/python -m feed.listener

Stop it with Ctrl+C. Set FEED_DB to choose the database file (default data/feed.sqlite).
"""

import json
import logging
import os
import signal
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect as ws_connect

from feed import db, scoring
from feed.scoring import THRESHOLD, Rules, near_misses, post_text, score, wanted_language

log = logging.getLogger("listener")

# Which Jetstream server to read from. Bluesky runs a few public ones; set the
# JETSTREAM_URL environment variable to use a different one without editing code.
JETSTREAM_URL = os.environ.get(
    "JETSTREAM_URL", "wss://jetstream2.us-east.bsky.network/subscribe"
)

# Only send us posts, not likes, follows, reposts and so on.
WANTED_COLLECTION = "app.bsky.feed.post"

CHECK_SECONDS = 60                # how often to check we're keeping up and save the cursor
SILENCE_SECONDS = 30              # reconnect after this long without a message (normally
                                  # dozens arrive every second)
MAX_LAG_SECONDS = 60              # further behind live than this, we must be catching up
CATCH_UP_SPEED = 1.5              # catching up: stream time passes this much faster than ours
# Resume this far (microseconds) before the saved cursor. A stalling stream can skip posts,
# and a stall can start up to MAX_LAG_SECONDS before a check that still passes.
RESUME_REWIND_US = 120 * 1_000_000
MAX_RETRY_WAIT = 60               # longest wait between reconnect attempts, in seconds
RELOAD_SECONDS = 600              # how often to re-read tiers, windows and rosters


@dataclass
class Live:
    """What the listener re-reads from the database every 10 minutes."""
    tiers: dict[str, dict[str, str]] = field(default_factory=dict)  # did -> {team: tier}
    windows: list[dict] = field(default_factory=list)              # game_windows rows
    rules: Rules = field(default_factory=lambda: scoring.RULES)
    rosters: dict | None = None                                    # what rules was built from


def load_live(conn: sqlite3.Connection, now: datetime, old: Live | None = None) -> Live:
    """Re-read tiers, the game windows around now, and rosters (rebuilding the rules only
    when the rosters changed)."""
    rosters = db.load_rosters(conn)
    if old is not None and rosters == old.rosters:
        rules = old.rules
    else:
        rules = scoring.load_rules(rosters=rosters) if rosters else scoring.RULES
    day = timedelta(days=1)
    windows = db.load_windows(conn, (now - day).isoformat(), (now + day).isoformat())
    return Live(tiers=db.load_tiers(conn), windows=windows, rules=rules, rosters=rosters)


def games_now(windows: list[dict], when: str) -> dict[str, dict]:
    """{team: {"game_id", "gameday", "gametime"}} for teams with a game window open at
    `when` (UTC ISO 8601), counting both teams' windows for the game."""
    by_game: dict[str, list[dict]] = {}
    for w in windows:
        by_game.setdefault(w["game_id"], []).append(w)
    found: dict[str, dict] = {}
    for game_id, rows in by_game.items():
        gametime = any(w["gametime_start"] and w["gametime_start"] <= when < w["gametime_end"]
                       for w in rows)
        gameday = gametime or any(w["gameday_start"] <= when < w["gameday_end"] for w in rows)
        if gameday:
            for w in rows:
                found[w["team"]] = {"game_id": game_id, "gameday": True, "gametime": gametime}
    return found


def tier_active(tier: str | None, game: dict | None = None) -> bool:
    """Whether an account in this tier is auto-in right now, given its team's open game
    windows (`game` from games_now, or None if the team has no window open).

    Writers and team accounts always are; gameday accounts during the gameday window
    (which includes gametime); gametime accounts during the gametime window.
    Regulars never are: their tier only lowers the points their posts need (db.team_feed).
    """
    if tier in ("writer", "team"):
        return True
    if tier == "gameday":
        return bool(game and game["gameday"])
    if tier == "gametime":
        return bool(game and game["gametime"])
    return False


def post_uri(did: str, rkey: str) -> str:
    """Build a post's permanent address (its AT URI) from the author's ID and record key.

    This address is what the feed server will hand back to Bluesky later.
    """
    return f"at://{did}/{WANTED_COLLECTION}/{rkey}"


def iso_from_us(time_us: int) -> str:
    """Jetstream timestamps are microseconds since 1970; turn one into UTC ISO 8601."""
    return datetime.fromtimestamp(time_us / 1_000_000, tz=timezone.utc).isoformat()


def handle_message(conn: sqlite3.Connection, raw: str, live: Live | None = None) -> int | None:
    """Act on one Jetstream message. Returns its timestamp (for the cursor), if any."""
    live = live or Live()
    event = json.loads(raw)
    time_us = event.get("time_us")

    # Jetstream also sends account and identity events; we only want commits.
    if event.get("kind") != "commit":
        return time_us

    commit = event["commit"]
    operation = commit.get("operation")
    uri = post_uri(event["did"], commit["rkey"])

    if operation == "delete":
        if db.mark_deleted(conn, uri, iso_from_us(time_us)):
            log.info("deleted by author: %s", uri)
        return time_us

    # "update" (an edit) is ignored on purpose; only new posts are scored.
    if operation != "create":
        return time_us

    record = commit.get("record", {})
    seen_at = iso_from_us(time_us)
    open_games = games_now(live.windows, seen_at)
    author_tiers = live.tiers.get(event["did"], {})
    via = {team: tier for team, tier in author_tiers.items()
           if tier_active(tier, open_games.get(team))}
    if not via and not wanted_language(record.get("langs")):
        return time_us

    text, extra = post_text(record)
    scores = score(text + "\n" + extra if extra else text, live.rules)
    wanted = bool(via) or any(s.points >= live.rules.threshold for s in scores.values())
    missed = {} if wanted else near_misses(scores, live.rules)
    if not wanted and not missed:
        return time_us

    reply = record.get("reply")
    post = {
        "uri": uri,
        "author_did": event["did"],
        "created_at": record.get("createdAt", ""),
        "seen_at": seen_at,
        "text": text,
        "extra_text": extra or None,
        "is_reply": 1 if reply else 0,
        "reply_root": (reply or {}).get("root", {}).get("uri"),
        "langs": ",".join(record.get("langs") or []),
    }
    games = {team: open_games[team]["game_id"]
             for team in set(scores) | set(via) if team in open_games}
    if not wanted:
        db.save_near_misses(conn, post, missed, games)
        return time_us
    if db.save_post(conn, post, scores, via, games):
        teams = "; ".join(
            f"{team} {s.points} (" + ", ".join(f"{p} {pts}" for p, pts in s.matched.items()) + ")"
            for team, s in scores.items() if s.points >= live.rules.threshold
        )
        via_text = " via " + ", ".join(f"{t} {tier}" for t, tier in via.items()) if via else ""
        log.info("saved %s%s: %s", teams or "-", via_text, text[:100].replace("\n", " / "))
    return time_us


class StreamStalled(Exception):
    """The connection is open, but messages stopped or are arriving too slowly."""


def keeping_up(lag: float, advanced: float, elapsed: float) -> bool:
    """Whether the stream is healthy: close to live, or behind but catching up.

    `lag` is how far the last message is behind the clock; `advanced` is how much stream
    time went by in the last `elapsed` seconds of real time. All in seconds.
    """
    return lag <= MAX_LAG_SECONDS or advanced >= elapsed * CATCH_UP_SPEED


@dataclass
class Progress:
    """How far one connection has read, and where it was at the last check."""
    cursor: int | None = None   # the last message's timestamp, in microseconds
    checked: int | None = None  # the cursor at the last check (at first: the first message)
    checked_at: float = 0.0     # when that was, on time.monotonic()'s clock

    def read(self, time_us: int | None) -> None:
        self.cursor = time_us or self.cursor
        if self.checked is None:
            self.checked, self.checked_at = self.cursor, time.monotonic()

    def check(self, conn: sqlite3.Connection) -> None:
        """Save the cursor, or raise StreamStalled if the stream isn't keeping up."""
        if self.cursor is None:
            return
        now = time.monotonic()
        lag = time.time() - self.cursor / 1_000_000
        if not keeping_up(lag, (self.cursor - self.checked) / 1_000_000, now - self.checked_at):
            raise StreamStalled(f"{lag:.0f}s behind and not catching up")
        db.set_state(conn, "cursor", str(self.cursor))
        self.checked, self.checked_at = self.cursor, now

    def check_at_end(self, conn: sqlite3.Connection) -> None:
        """The same when the connection is over anyway: a stalled cursor just isn't saved."""
        try:
            self.check(conn)
        except StreamStalled as exc:
            log.warning("cursor not saved: %s", exc)


def run(conn: sqlite3.Connection) -> None:
    """Read Jetstream forever, reconnecting with growing waits when the connection drops
    or stalls.

    A cursor that's behind and not catching up is never saved, not even on shutdown: a
    stalling stream can skip posts, so resuming from its last message could leave a gap.
    """
    retry_wait = 1
    while True:
        saved = db.get_state(conn, "cursor")
        url = f"{JETSTREAM_URL}?wantedCollections={WANTED_COLLECTION}"
        if saved:
            url += f"&cursor={int(saved) - RESUME_REWIND_US}"
        progress = Progress()
        live, last_load = load_live(conn, datetime.now(timezone.utc)), time.monotonic()
        try:
            log.info("connecting%s", f" (resuming from {iso_from_us(int(saved))})" if saved else "")
            with ws_connect(url, max_size=2**22, open_timeout=20) as websocket:
                log.info("connected; saving posts scoring %d+ for any team", THRESHOLD)
                while True:
                    try:
                        raw = websocket.recv(timeout=SILENCE_SECONDS)
                    except TimeoutError:
                        raise StreamStalled(f"no messages for {SILENCE_SECONDS}s") from None
                    retry_wait = 1  # a message arrived, so the server is answering
                    if time.monotonic() - last_load >= RELOAD_SECONDS:
                        live = load_live(conn, datetime.now(timezone.utc), live)
                        last_load = time.monotonic()
                    progress.read(handle_message(conn, raw, live))
                    if time.monotonic() - progress.checked_at >= CHECK_SECONDS:
                        progress.check(conn)
        except StreamStalled as exc:
            if not saved and progress.checked:  # nothing to go back to but where we started
                db.set_state(conn, "cursor", str(progress.checked))
            log.warning("stream stalled (%s); reconnecting in %ds", exc, retry_wait)
        except (ConnectionClosed, OSError, TimeoutError) as exc:
            progress.check_at_end(conn)
            log.warning("connection lost (%s: %s); retrying in %ds",
                        exc.__class__.__name__, exc, retry_wait)
        except KeyboardInterrupt:
            progress.check_at_end(conn)
            raise
        time.sleep(retry_wait)
        retry_wait = min(retry_wait * 2, MAX_RETRY_WAIT)


def stop_on_terminate(signum, frame):
    # systemd stops services with SIGTERM; treat it like Ctrl+C so the cursor is saved.
    raise KeyboardInterrupt


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, stop_on_terminate)
    conn = db.connect()
    log.info("database: %s", db.DEFAULT_DB)
    try:
        run(conn)
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
