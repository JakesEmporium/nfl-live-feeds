"""Re-score saved posts with the rules in this checkout and show what would change.

For reviewing a scoring change against real data before merging it: run it on the Pi from
a checkout of the branch under review, against the live database (opened read-only).
Each saved post's stored score (from the rules when it was saved) is compared with its
score under this checkout's rules.

    .venv/bin/python tools/rescore.py                    # all teams, last 7 days
    .venv/bin/python tools/rescore.py --team DET --show 30
    .venv/bin/python tools/rescore.py --days 3
    .venv/bin/python tools/rescore.py --days 30 --apply   # after deploying: save the new scores

Prints, per team: posts in on words before and after at the threshold for known accounts
(those with a tier for the team), how many would leave and join, and how many reach
`open_threshold`, what everyone else needs. Then, for --team, examples of each. Only saved posts can be checked:
a post no team scored 3 for when it arrived was never saved, so "join" undercounts.
Posts in by an account tier aren't affected by words and are left out.

The feeds go by the stored scores, so after a rules change old posts stay in until --apply
replaces their scores. It needs write access (on the Pi, run it as nflfeed) and the new rules
already running in the listener. Nothing is deleted: a post that no longer scores is kept,
out of the feeds, with its old score and matches in the score_changes table.
"""

import argparse
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feed import db, scoring  # noqa: E402


def load(conn: sqlite3.Connection, since: str, extra_limit: int | None = None):
    """Saved, undeleted posts since `since`: {uri: (text, {team: stored score})} for
    teams that didn't get the post through a tier."""
    posts = {}
    for uri, text, extra in conn.execute(
            "SELECT uri, text, extra_text FROM posts "
            "WHERE seen_at >= ? AND deleted_at IS NULL", (since,)):
        posts[uri] = ((text or "") + "\n" + (extra or "")[:extra_limit], {})
    tiered = set()
    for uri, team, score, via in conn.execute(
            "SELECT t.uri, t.team, t.score, t.via_tier FROM post_teams t "
            "JOIN posts p ON p.uri = t.uri WHERE p.seen_at >= ? AND p.deleted_at IS NULL",
            (since,)):
        if via:
            tiered.add((uri, team))
        elif uri in posts:
            posts[uri][1][team] = score
    return posts, tiered


def compare(posts, tiered, rules, threshold):
    """Per team: lists of (uri, text, old, new_score) for leave/join/stay, plus weak."""
    out = {}
    for uri, (text, old) in posts.items():
        new = scoring.score(text, rules)
        for team in set(old) | set(new):
            if (uri, team) in tiered:
                continue
            before = old.get(team, 0) >= threshold
            after_score = new.get(team)
            after = bool(after_score and after_score.points >= threshold)
            bucket = out.setdefault(team, {"leave": [], "join": [], "stay": [], "open": []})
            row = (uri, text, old.get(team, 0), after_score)
            if before and not after:
                bucket["leave"].append(row)
            elif after and not before:
                bucket["join"].append(row)
            elif after:
                bucket["stay"].append(row)
            if after and after_score.points >= rules.open_threshold:
                bucket["open"].append(row)
    return out


def show(rows, limit):
    for uri, text, old, new in rows[:limit]:
        matched = ", ".join(f"{p} {n}" for p, n in new.matched.items()) if new else ""
        flat = " ".join(text.split())[:130]
        held = f" {new.held}" if new and new.held else ""
        print(f"  {old} -> {new.points if new else 0}{held}  [{matched}]  {flat}")


def main() -> None:
    parser = argparse.ArgumentParser(description="What a scoring change would do to saved posts.")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--team", help="show examples for one team, e.g. DET")
    parser.add_argument("--show", type=int, default=20, help="examples per list")
    parser.add_argument("--apply", action="store_true", help="save the new scores (see above)")
    args = parser.parse_args()

    if not db.DEFAULT_DB.exists():
        sys.exit(f"{db.DEFAULT_DB} doesn't exist (set FEED_DB).")
    conn = db.connect_readonly(db.DEFAULT_DB)
    rules = scoring.load_rules(rosters=db.load_rosters(conn))
    since = (datetime.now(timezone.utc) - timedelta(days=args.days)).isoformat()
    posts, tiered = load(conn, since, rules.extra_text_limit)
    result = compare(posts, tiered, rules, rules.threshold)

    print(f"{len(posts)} saved posts in the last {args.days} days, re-scored with this checkout's rules.\n")
    print("team   in before  in after  leave  join  reach the open threshold")
    for team in sorted(result, key=lambda t: -len(result[t]["leave"])):
        b = result[team]
        before = len(b["leave"]) + len(b["stay"])
        after = len(b["stay"]) + len(b["join"])
        if before or after:
            print(f"{team:5}  {before:9}  {after:8}  {len(b['leave']):5}  {len(b['join']):4}  {len(b['open']):5}")

    if args.team:
        b = result.get(args.team.upper(), {"leave": [], "join": [], "stay": [], "open": []})
        for name, label in [("leave", "Would leave"), ("join", "Would join"),
                            ("open", "In from any account"),
                            ("stay", "Still in (below the open threshold: only from accounts with a tier)")]:
            print(f"\n{label} ({len(b[name])}), old -> new score:")
            show(b[name], args.show)

    if args.apply:
        conn.close()
        conn = db.connect(db.DEFAULT_DB)
        db.replace_scores(conn, {uri: scoring.score(text, rules) for uri, (text, _) in posts.items()},
                          datetime.now(timezone.utc).isoformat())
        conn.close()
        print(f"\nSaved the new scores of {len(posts)} posts.")


if __name__ == "__main__":
    main()
