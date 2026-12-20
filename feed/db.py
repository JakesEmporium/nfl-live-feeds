"""SQLite access for the feed. All SQL is written out here or in schema.sql.

Functions take an open connection, so tests can use a temporary database.
"""

import os
import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# Where the database lives. Set FEED_DB to put it somewhere else (the Pi will).
DEFAULT_DB = Path(os.environ.get("FEED_DB", "data/feed.sqlite"))


class OldDatabaseError(RuntimeError):
    """The file was made by an older layout that isn't migrated."""


def connect(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    """Open (creating if needed) the database and make sure the tables exist."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    _refuse_old_layout(conn, path)
    # WAL lets the feed server read while the listener writes.
    conn.execute("PRAGMA journal_mode = WAL")
    # If the other program is mid-write, wait up to 5 seconds instead of failing.
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA foreign_keys = ON")
    _add_missing_columns(conn)
    conn.executescript(SCHEMA_PATH.read_text())
    return conn


def connect_readonly(path: Path = DEFAULT_DB) -> sqlite3.Connection:
    """Open the database read-only (the feed server): it can't change anything.

    The file must already exist; the listener creates it. Doesn't run the schema.
    """
    if not path.exists():
        raise FileNotFoundError(f"{path} doesn't exist yet: start the listener first.")
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """Bring a step 4b part 1 database up to date (CREATE TABLE IF NOT EXISTS doesn't add
    columns to a table that already exists)."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(post_teams)")}
    if existing and "game_id" not in existing:
        with conn:
            conn.execute("ALTER TABLE post_teams ADD COLUMN game_id TEXT")


def _refuse_old_layout(conn: sqlite3.Connection, path: Path) -> None:
    """Stop with a clear message on a database from before step 4b.

    The layout was replaced, not migrated (README, decision 7): no real data existed yet.
    """
    posts = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    accounts = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
    if "score" in posts or "tier" in accounts:
        conn.close()
        raise OldDatabaseError(
            f"{path} uses an older layout. Move it aside "
            "(or set FEED_DB to a new file) and start again; it isn't migrated."
        )


def save_post(conn: sqlite3.Connection, post: dict, scores: dict, via: dict[str, str],
              games: dict[str, str] | None = None) -> bool:
    """Save a post, the teams it's about and its matched phrases.

    `post` has the keys of the posts table (except deleted_at). `scores` is
    {team: TeamScore} from scoring.score; `via` is {team: tier} for the teams whose
    tier let it in; `games` is {team: game_id} for teams whose game windows it came in.
    Returns False if the post was already saved.
    """
    games = games or {}
    with conn:  # one transaction: the post, its teams and its matches are saved together
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO posts
                (uri, author_did, created_at, seen_at, text, extra_text, is_reply,
                 reply_root, langs)
            VALUES
                (:uri, :author_did, :created_at, :seen_at, :text, :extra_text, :is_reply,
                 :reply_root, :langs)
            """,
            post,
        )
        if cur.rowcount == 0:
            return False  # already saved (e.g. replayed after a reconnect)
        uri = post["uri"]
        teams = sorted(set(scores) | set(via))
        conn.executemany(
            "INSERT INTO post_teams (uri, team, score, via_tier, game_id) VALUES (?, ?, ?, ?, ?)",
            [(uri, t, scores[t].points if t in scores else 0, via.get(t), games.get(t))
             for t in teams],
        )
        conn.executemany(
            "INSERT INTO post_matches (uri, team, phrase, points) VALUES (?, ?, ?, ?)",
            [(uri, team, phrase, points)
             for team, team_score in scores.items()
             for phrase, points in team_score.matched.items()],
        )
    return True


def save_near_misses(conn: sqlite3.Connection, post: dict, scores: dict,
                     games: dict[str, str]) -> None:
    """Save a post that isn't in `posts` once per team it just missed (scoring.near_misses).
    `post` and `games` are as in save_post. Does nothing for a post it already has."""
    with conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO near_misses
                (uri, team, score, matched, held, game_id, author_did, created_at, seen_at,
                 text, extra_text, is_reply, reply_root, langs)
            VALUES
                (:uri, :team, :score, :matched, :held, :game_id, :author_did, :created_at, :seen_at,
                 :text, :extra_text, :is_reply, :reply_root, :langs)
            """,
            [{**post, "team": team, "score": s.points, "held": s.held, "game_id": games.get(team),
              "matched": ", ".join(f"{p} {n}" for p, n in s.matched.items())}
             for team, s in scores.items()],
        )


def replace_scores(conn: sqlite3.Connection, new_scores: dict[str, dict], changed_at: str) -> None:
    """Replace saved posts' scores and matched phrases: {uri: {team: TeamScore}}.

    For tools/rescore.py --apply after a rules change. No post is deleted: a team
    that no longer scores drops to 0, so the post leaves its feed, and its via_tier and
    game_id stay. Each changed score is logged in score_changes with what matched before.
    Posts not in `new_scores` aren't touched.
    """
    with conn:  # one transaction: the feeds see all the old scores or all the new ones
        uris = [(uri,) for uri in new_scores]
        changes = []
        for uri, scores in new_scores.items():
            for team, old in conn.execute(
                    "SELECT team, score FROM post_teams WHERE uri = ?", (uri,)).fetchall():
                new = scores[team].points if team in scores else 0
                if new != old:
                    matches = conn.execute(
                        "SELECT phrase, points FROM post_matches WHERE uri = ? AND team = ? "
                        "ORDER BY points DESC, phrase", (uri, team)).fetchall()
                    changes.append((uri, team, old, new,
                                    ", ".join(f"{p} {n}" for p, n in matches), changed_at))
        conn.executemany("INSERT INTO score_changes VALUES (?, ?, ?, ?, ?, ?)", changes)
        conn.executemany("UPDATE post_teams SET score = 0 WHERE uri = ?", uris)
        conn.executemany("DELETE FROM post_matches WHERE uri = ?", uris)
        conn.executemany(
            """
            INSERT INTO post_teams (uri, team, score) VALUES (?, ?, ?)
            ON CONFLICT (uri, team) DO UPDATE SET score = excluded.score
            """,
            [(uri, team, s.points) for uri, scores in new_scores.items()
             for team, s in scores.items()],
        )
        conn.executemany(
            "INSERT INTO post_matches (uri, team, phrase, points) VALUES (?, ?, ?, ?)",
            [(uri, team, phrase, points) for uri, scores in new_scores.items()
             for team, s in scores.items() for phrase, points in s.matched.items()],
        )


def mark_deleted(conn: sqlite3.Connection, uri: str, deleted_at: str) -> bool:
    """Handle an author deleting a post: hide it and drop its text. Returns True if we had it.

    Most deletes on Bluesky are for posts we never saved, so check first with a
    read; that avoids a write to the SD card for every delete in the stream.
    """
    for table in ("posts", "near_misses"):  # a post is only ever in one of them
        row = conn.execute(
            f"SELECT 1 FROM {table} WHERE uri = ? AND deleted_at IS NULL", (uri,)
        ).fetchone()
        if row:
            with conn:
                conn.execute(
                    f"UPDATE {table} SET text = NULL, extra_text = NULL, deleted_at = ? WHERE uri = ?",
                    (deleted_at, uri),
                )
            return True
    return False


def get_state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO state (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )


# --- Accounts and tiers ---------------------------------------------------------------

def load_tiers(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    """Return {did: {team: tier}} for every account with a tier for at least one team."""
    tiers: dict[str, dict[str, str]] = {}
    for did, team, tier in conn.execute(
        "SELECT did, team, tier FROM account_tiers WHERE tier IS NOT NULL"
    ):
        tiers.setdefault(did, {})[team] = tier
    return tiers


def _rows(conn: sqlite3.Connection, sql: str, params) -> list[dict]:
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, params)]
    finally:
        conn.row_factory = None


def get_account(conn: sqlite3.Connection, did: str) -> dict | None:
    rows = _rows(conn, "SELECT * FROM accounts WHERE did = ?", (did,))
    return rows[0] if rows else None


def get_account_tiers(conn: sqlite3.Connection, did: str) -> dict[str, dict]:
    """{team: account_tiers row} for one account."""
    rows = _rows(conn, "SELECT * FROM account_tiers WHERE did = ?", (did,))
    return {row["team"]: row for row in rows}


def save_account(conn: sqlite3.Connection, account: dict) -> None:
    """Insert or update one account row (all columns of the accounts table)."""
    with conn:
        conn.execute(
            """
            INSERT INTO accounts
                (did, handle, posts_30d, last_post_at, found_via, checked_at)
            VALUES
                (:did, :handle, :posts_30d, :last_post_at, :found_via, :checked_at)
            ON CONFLICT (did) DO UPDATE SET
                handle = excluded.handle, posts_30d = excluded.posts_30d,
                last_post_at = excluded.last_post_at, checked_at = excluded.checked_at
            """,
            account,
        )


def save_account_tier(conn: sqlite3.Connection, row: dict) -> None:
    """Insert or update one account's tier for one team."""
    with conn:
        conn.execute(
            """
            INSERT INTO account_tiers
                (did, team, tier, team_posts_30d, share, runs_below)
            VALUES
                (:did, :team, :tier, :team_posts_30d, :share, :runs_below)
            ON CONFLICT (did, team) DO UPDATE SET
                tier = excluded.tier, team_posts_30d = excluded.team_posts_30d,
                share = excluded.share, runs_below = excluded.runs_below
            """,
            row,
        )


def log_tier_change(conn: sqlite3.Connection, change: dict) -> None:
    with conn:
        conn.execute(
            """
            INSERT INTO tier_changes
                (did, handle, team, old_tier, new_tier, share, team_posts_30d, reason,
                 changed_at)
            VALUES
                (:did, :handle, :team, :old_tier, :new_tier, :share, :team_posts_30d,
                 :reason, :changed_at)
            """,
            change,
        )


def frequent_authors(conn: sqlite3.Connection, since: str, limit: int) -> list[str]:
    """Authors with the most saved posts since a date, who aren't in any team's tier yet."""
    rows = conn.execute(
        """
        SELECT p.author_did
        FROM posts AS p
        WHERE p.seen_at >= ?
          AND NOT EXISTS (
              SELECT 1 FROM account_tiers AS t
              WHERE t.did = p.author_did AND t.tier IS NOT NULL
          )
        GROUP BY p.author_did
        HAVING COUNT(*) >= 3
        ORDER BY COUNT(*) DESC
        LIMIT ?
        """,
        (since, limit),
    )
    return [row[0] for row in rows]


# --- Games, windows and rosters (feed/games.py) -----------------------------------------

def save_game(conn: sqlite3.Connection, game: dict, windows: list[dict], fetched_at: str) -> None:
    """Insert or update one game and replace its windows (none if it's postponed)."""
    with conn:
        conn.execute(
            """
            INSERT INTO games
                (game_id, kickoff, time_known, home, away, season_type, status, fetched_at)
            VALUES
                (:game_id, :kickoff, :time_known, :home, :away, :season_type, :status, :fetched_at)
            ON CONFLICT (game_id) DO UPDATE SET
                kickoff = excluded.kickoff, time_known = excluded.time_known,
                home = excluded.home, away = excluded.away,
                season_type = excluded.season_type, status = excluded.status,
                fetched_at = excluded.fetched_at
            """,
            {**game, "fetched_at": fetched_at},
        )
        conn.execute("DELETE FROM game_windows WHERE game_id = ?", (game["game_id"],))
        conn.executemany(
            """
            INSERT INTO game_windows
                (game_id, team, opponent, gameday_start, gameday_end, gametime_start, gametime_end)
            VALUES
                (:game_id, :team, :opponent, :gameday_start, :gameday_end, :gametime_start,
                 :gametime_end)
            """,
            windows,
        )


def load_windows(conn: sqlite3.Connection, since: str, until: str) -> list[dict]:
    """Game windows that overlap the time from `since` to `until` (UTC ISO 8601)."""
    return _rows(
        conn,
        """
        SELECT * FROM game_windows
        WHERE MAX(gameday_end, COALESCE(gametime_end, '')) > ? AND gameday_start < ?
        """,
        (since, until),
    )


def save_roster(conn: sqlite3.Connection, team: str, players: list[str], fetched_at: str) -> None:
    """Replace one team's roster."""
    with conn:
        conn.execute("DELETE FROM rosters WHERE team = ?", (team,))
        conn.executemany(
            "INSERT INTO rosters (team, player, fetched_at) VALUES (?, ?, ?)",
            [(team, player, fetched_at) for player in players],
        )


def load_rosters(conn: sqlite3.Connection) -> dict[str, dict] | None:
    """{team: {"players": [...]}} from ESPN's daily rosters, or None until there are any.

    The shape matches rules/rosters.toml, so scoring.load_rules can use either.
    """
    rosters: dict[str, dict] = {}
    for team, player in conn.execute("SELECT team, player FROM rosters ORDER BY team, player"):
        rosters.setdefault(team, {"players": []})["players"].append(player)
    return rosters or None


# --- What a team's feed shows ------------------------------------------------------------

def unlabelled(conn: sqlite3.Connection, since: str, threshold: int, limit: int) -> list[dict]:
    """The newest posts the model hasn't labelled, one row per post and team scoring
    `threshold`+. Posts from the team's accounts and writers are always in, so they're skipped."""
    return _rows(conn, """
        SELECT p.uri, t.team, p.text, p.extra_text, p.seen_at
        FROM posts AS p JOIN post_teams AS t ON t.uri = p.uri
        WHERE p.seen_at >= ? AND p.deleted_at IS NULL AND t.score >= ?
          AND (t.via_tier IS NULL OR t.via_tier NOT IN ('team', 'writer'))
          AND NOT EXISTS (SELECT 1 FROM post_labels AS l WHERE l.uri = t.uri AND l.team = t.team)
        ORDER BY p.seen_at DESC, t.team LIMIT ?""", (since, threshold, limit))


def games_near(conn: sqlite3.Connection, since: str) -> list[tuple[str, str, str]]:
    """[(kickoff, home, away)] for games with a known time, from a day before `since` on."""
    return conn.execute("SELECT kickoff, home, away FROM games WHERE time_known = 1 "
                        "AND datetime(kickoff) >= datetime(?, '-1 day')", (since,)).fetchall()


def save_label(conn: sqlite3.Connection, uri: str, team: str, label: str, who: str, model: str,
               prompt: int, checked_at: str) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO post_labels "
                     "(uri, team, label, who, model, prompt, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (uri, team, label, who, model, prompt, checked_at))


def team_feed(conn: sqlite3.Connection, team: str, threshold: int = 3, limit: int = 50,
              before: tuple[str, str] | None = None, open_threshold: int = 5,
              use_labels: bool = False) -> list[tuple[str, str]]:
    """A team's feed, newest first: [(uri, seen_at)]. Deleted posts are skipped.

    In, always: posts from the team's accounts and writers, posts scoring `threshold`+
    from any account with a tier for the team (gameday and gametime ones too, outside
    their windows), and posts scoring `open_threshold`+ from everyone else. During the team's own windows for a game (in its own time):
    its gameday accounts (gameday window, which includes gametime, so a late game runs
    past midnight) and gametime accounts (gametime window). The opponent only during the
    gametime window: its posts, by the same two thresholds, and its team, writer, gameday and
    gametime accounts' posts (owner's call, 2026-12-19: opponents at gametime, not all day).

    A reply is in only if its thread's first post is saved for the same team, scoring
    `threshold`+ or from a tiered account (owner's call, 2026-12-19): the app shows a
    reply's parent above it, so a Lions reply under a Packers thread would show a
    Packers post in the Lions feed.

    With `use_labels`, a post the model has labelled (feed/checker.py) goes by its label
    instead of its points: "main" and "shared" are in at `threshold`+, the rest are out.
    What tiers let in stays in, and unlabelled posts go by points as above.

    `before` is the last row (uri, seen_at) of the previous page, to page back from: the
    feed server's cursor. Both parts are needed because two posts can share a seen_at.
    """
    before_uri, before_at = before or (None, None)
    # The author's tier now, not when the post was saved: a new regular's posts count at once.
    scores_enough = """(t.score >= :open_threshold OR (t.score >= :threshold AND EXISTS (
                SELECT 1 FROM account_tiers AS a
                WHERE a.did = p.author_did AND a.team = t.team AND a.tier IS NOT NULL)))"""
    labels_join = ""
    if use_labels:
        labels_join = "LEFT JOIN post_labels AS l ON l.uri = t.uri AND l.team = t.team"
        scores_enough = f"""((l.label IN ('main', 'shared') AND t.score >= :threshold)
                OR (l.label IS NULL AND {scores_enough}))"""
    in_gametime = "(p.seen_at >= w.gametime_start AND p.seen_at < w.gametime_end)"
    in_gameday = f"((p.seen_at >= w.gameday_start AND p.seen_at < w.gameday_end) OR {in_gametime})"
    rows = conn.execute(
        f"""
        SELECT DISTINCT p.uri, p.seen_at
        FROM posts AS p
        JOIN post_teams AS t ON t.uri = p.uri
        LEFT JOIN game_windows AS w ON w.game_id = t.game_id AND w.team = :team
        {labels_join}
        WHERE p.deleted_at IS NULL
          AND (p.is_reply = 0 OR EXISTS (
                SELECT 1 FROM post_teams AS r
                WHERE r.uri = p.reply_root AND r.team = t.team
                  AND (r.score >= :threshold OR r.via_tier IS NOT NULL)))
          AND (:before_at IS NULL OR p.seen_at < :before_at
               OR (p.seen_at = :before_at AND p.uri < :before_uri))
          AND (
                (t.team = :team AND ({scores_enough} OR t.via_tier IN ('team', 'writer')))
             OR (t.team = :team AND t.via_tier = 'gameday' AND {in_gameday})
             OR (t.team = :team AND t.via_tier = 'gametime' AND {in_gametime})
             OR (t.team = w.opponent AND ({scores_enough} OR t.via_tier IS NOT NULL)
                 AND {in_gametime})
          )
        ORDER BY p.seen_at DESC, p.uri DESC
        LIMIT :limit
        """,
        {"team": team, "threshold": threshold, "open_threshold": open_threshold, "limit": limit,
         "before_at": before_at, "before_uri": before_uri},
    )
    return rows.fetchall()
