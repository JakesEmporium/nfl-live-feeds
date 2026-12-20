"""Readers' "Show more / Show less like this" taps, kept for the moderation review.

When a feed record says it accepts interactions, the Bluesky app adds those two choices to
each post's menu in that feed and sends the tap to the feed server
(app.bsky.feed.sendInteractions). The server keeps only those two kinds, in a small
database of its own, so the main database stays read-only for it. Who tapped isn't kept.
Nothing acts on the taps automatically: they're for the owner to review.

The report lists the posts with the most taps and why each got in (its score and matched
phrases, or the account tier), read from both databases:

    .venv/bin/python -m feed.feedback                # last 30 days
    .venv/bin/python -m feed.feedback --days 7 --team DET
"""

import argparse
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from feed import db

DEFAULT_FEEDBACK_DB = Path(os.environ.get("FEED_FEEDBACK_DB", "data/feedback.sqlite"))

# The two events kept, by the names Bluesky sends; everything else is ignored.
EVENTS = {
    "app.bsky.feed.defs#requestMore": "more",
    "app.bsky.feed.defs#requestLess": "less",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    id          INTEGER PRIMARY KEY,
    received_at TEXT NOT NULL,          -- UTC, when the server got it
    team        TEXT NOT NULL,          -- whose feed it was tapped in (from feedContext)
    uri         TEXT NOT NULL,          -- the post
    event       TEXT NOT NULL CHECK (event IN ('more', 'less'))
);
CREATE INDEX IF NOT EXISTS feedback_by_post ON feedback (uri, team);
"""


def connect(path: Path = DEFAULT_FEEDBACK_DB) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(SCHEMA)
    return conn


def save(conn: sqlite3.Connection, items: list[dict], teams, received_at: str) -> int:
    """Keep the more/less taps among `items`; returns how many were kept.

    An item counts only if its post is an at:// link and its feedContext names a team
    (the server sets feedContext to the team code on every post it serves).
    """
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        event = EVENTS.get(item.get("event"))
        uri = item.get("item")
        team = item.get("feedContext")
        if event and isinstance(uri, str) and uri.startswith("at://") and len(uri) < 500 \
                and team in teams:
            rows.append((received_at, team, uri, event))
    if rows:
        with conn:
            conn.executemany(
                "INSERT INTO feedback (received_at, team, uri, event) VALUES (?, ?, ?, ?)", rows)
    return len(rows)


def report(feedback_path: Path, feed_path: Path, since: str, team: str | None = None,
           limit: int = 50) -> list[dict]:
    """Posts with taps since `since`, most "less" first, with why each got in."""
    conn = sqlite3.connect(f"file:{feedback_path.resolve()}?mode=ro", uri=True)
    conn.execute("ATTACH DATABASE ? AS feed",
                 (f"file:{feed_path.resolve()}?mode=ro",))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT f.team, f.uri,
               SUM(f.event = 'less') AS less,
               SUM(f.event = 'more') AS more,
               p.text, p.author_did, t.score, t.via_tier,
               (SELECT group_concat(m.phrase || ' ' || m.points, ', ')
                  FROM feed.post_matches AS m
                 WHERE m.uri = f.uri AND m.team = f.team) AS phrases
        FROM feedback AS f
        LEFT JOIN feed.posts AS p ON p.uri = f.uri
        LEFT JOIN feed.post_teams AS t ON t.uri = f.uri AND t.team = f.team
        WHERE f.received_at >= :since AND (:team IS NULL OR f.team = :team)
        GROUP BY f.team, f.uri
        ORDER BY less DESC, more DESC
        LIMIT :limit
        """,
        {"since": since, "team": team, "limit": limit},
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def main() -> None:
    parser = argparse.ArgumentParser(description="Show more / show less taps, for review.")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--team", help="one team code, e.g. DET")
    args = parser.parse_args()
    if not DEFAULT_FEEDBACK_DB.exists():
        raise SystemExit(f"No feedback yet ({DEFAULT_FEEDBACK_DB} doesn't exist).")
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).isoformat()
    rows = report(DEFAULT_FEEDBACK_DB, db.DEFAULT_DB, since,
                  args.team.upper() if args.team else None)
    if not rows:
        print("No taps in that time.")
    for row in rows:
        why = f"tier {row['via_tier']}" if row["via_tier"] else f"score {row['score']}"
        text = (row["text"] or "(deleted or not saved)").replace("\n", " ")[:140]
        print(f"{row['team']}  less {row['less']}  more {row['more']}  {why}  "
              f"[{row['phrases'] or ''}]\n    {text}\n    {row['uri']}")


if __name__ == "__main__":
    main()
