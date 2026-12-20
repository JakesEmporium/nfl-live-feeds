"""What the model check changes in the feeds. Run it on the Pi; it only reads the database.

  python tools/label_report.py [--hours 24] [--team DET] [--show 15]

For each team, how many posts points let in that the labels take out, and the other way
round. With --team, examples of each.
"""

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feed import db, scoring  # noqa: E402


def compare(conn, team: str, since: str) -> tuple[list[str], list[str]]:
    """(taken out, let in): post links that differ between points only and with labels, newest first."""
    def feed(use_labels):
        rows = db.team_feed(conn, team, scoring.RULES.threshold, 1_000_000,
                            open_threshold=scoring.RULES.open_threshold, use_labels=use_labels)
        return [uri for uri, seen_at in rows if seen_at >= since]
    before, after = feed(False), feed(True)
    return [u for u in before if u not in set(after)], [u for u in after if u not in set(before)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--team", type=str.upper, choices=sorted(scoring.RULES.teams),
                        help="show this team's posts")
    parser.add_argument("--show", type=int, default=15)
    args = parser.parse_args()
    conn = db.connect_readonly(Path(os.environ.get("FEED_DB", db.DEFAULT_DB)))
    since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)).isoformat()
    labelled = conn.execute("SELECT label, COUNT(*) FROM post_labels AS l JOIN posts AS p USING (uri) "
                            "WHERE p.seen_at >= ? GROUP BY label ORDER BY 2 DESC", (since,)).fetchall()
    print("Labels:", ", ".join(f"{label} {n}" for label, n in labelled) or "none yet")
    print("Waiting for a label:", len(db.unlabelled(conn, since, scoring.RULES.threshold, 1_000_000)))
    for team in [args.team] if args.team else sorted(scoring.RULES.teams):
        out, let_in = compare(conn, team, since)
        print(f"{team}: {len(out)} taken out, {len(let_in)} let in")
        if args.team:
            for title, uris in (("Taken out", out), ("Let in", let_in)):
                print(f"\n{title}:")
                for uri in uris[:args.show]:
                    text, label = conn.execute(
                        "SELECT p.text, l.label FROM posts AS p LEFT JOIN post_labels AS l "
                        "ON l.uri = p.uri AND l.team = ? WHERE p.uri = ?", (team, uri)).fetchone()
                    print(f"  [{label}] {' '.join((text or '').split())[:140]}")


if __name__ == "__main__":
    main()
