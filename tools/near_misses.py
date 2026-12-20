"""Posts that just missed the feeds. Run it on the Pi; it only reads the database.

  python tools/near_misses.py [--hours 24] [--team POR] [--word blazers] [--show 40]

For each team, how many posts were one point short with one of the team's own words. With
--team, what matched most often, then a random sample of the posts. --word keeps only posts
where that word matched, e.g. the nickname and not the city.
"""

import argparse
import os
import random
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feed import db, scoring  # noqa: E402


def words(matched: str) -> list[str]:
    """The phrases in a `matched` value: "blazers 1, win 1" -> ["blazers", "win"]."""
    return [part.rsplit(" ", 1)[0] for part in matched.split(", ")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--team", type=str.upper, choices=sorted(scoring.RULES.teams),
                        help="show this team's posts")
    parser.add_argument("--word", type=scoring.plain, help="only posts where this matched")
    parser.add_argument("--show", type=int, default=40)
    args = parser.parse_args()
    conn = db.connect_readonly(Path(os.environ.get("FEED_DB", db.DEFAULT_DB)))
    since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)).isoformat()
    rows = [r for r in conn.execute("SELECT team, matched, text, extra_text FROM near_misses "
                                    "WHERE seen_at >= ? AND deleted_at IS NULL", (since,))
            if args.word is None or args.word in words(r[1])]
    if not args.team:
        for team, n in Counter(r[0] for r in rows).most_common():
            print(f"{team}: {n}")
        print(f"All teams: {len(rows)}")
        return
    rows = [r for r in rows if r[0] == args.team]
    common = Counter(word for r in rows for word in words(r[1])).most_common(15)
    print(f"{args.team}: {len(rows)} posts. Matched:", ", ".join(f"{w} {n}" for w, n in common) or "nothing")
    for _, matched, text, extra in random.sample(rows, min(args.show, len(rows))):
        whole = " ".join(((text or "") + " " + (extra or "")).split())
        print(f"  [{matched}] {whole[:200]}")


if __name__ == "__main__":
    main()
