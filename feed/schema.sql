-- Database layout for the NFL feeds (SQLite): the same tables and columns as the NBA
-- feeds' (nba-live-feeds), so howardDB reads both the same way.
-- The listener writes it; the feed server (later) and howardDB's ingest read it.
-- Safe to run more than once: every statement is IF NOT EXISTS.

-- One row per saved post: one that scored 3+ for a team, or whose author's tier let it in.
CREATE TABLE IF NOT EXISTS posts (
    uri          TEXT PRIMARY KEY,   -- at://did/app.bsky.feed.post/rkey
    author_did   TEXT NOT NULL,
    created_at   TEXT NOT NULL,      -- when the author posted (from the post), as written
    seen_at      TEXT NOT NULL,      -- when Jetstream saw it, UTC ISO 8601
    text         TEXT,               -- set to NULL if the author deletes the post
    extra_text   TEXT,               -- link card title/description and image alt text,
                                     -- scored with the text; NULL after a delete too
    is_reply     INTEGER NOT NULL,   -- 0 or 1
    reply_root   TEXT,               -- the thread's first post, if this is a reply
    langs        TEXT,               -- e.g. "en" or "en,es"
    deleted_at   TEXT                -- UTC ISO 8601, set when the author deletes it
);

-- The feed server will list newest posts first, skipping deleted ones.
CREATE INDEX IF NOT EXISTS posts_by_seen ON posts (seen_at DESC);

-- Which teams each saved post is about: every team it scored 1+ for, and every team
-- whose tier let it in. A team's feed takes rows with score >= 3 or a via_tier.
CREATE TABLE IF NOT EXISTS post_teams (
    uri       TEXT NOT NULL REFERENCES posts(uri),
    team      TEXT NOT NULL,         -- DET, GB, ...
    score     INTEGER NOT NULL,
    via_tier  TEXT,                  -- the tier ('team', 'writer', 'gameday', 'gametime') that
                                     -- let it in for this team; NULL if it's here on its score
    game_id   TEXT,                  -- this team's game, if the post came during its windows
                                     -- (either team's, so the feed query can pick)
    PRIMARY KEY (uri, team)
);

CREATE INDEX IF NOT EXISTS post_teams_by_team ON post_teams (team, uri);

-- Which phrases matched each post, per team (one row per team and phrase).
CREATE TABLE IF NOT EXISTS post_matches (
    uri      TEXT NOT NULL REFERENCES posts(uri),
    team     TEXT NOT NULL,
    phrase   TEXT NOT NULL,
    points   INTEGER NOT NULL,
    PRIMARY KEY (uri, team, phrase)
);

-- What each re-score (tools/rescore.py --apply) changed, so the posts that got into a feed
-- under old rules and don't fit the new ones can still be found (owner's call, 2026-12-19).
CREATE TABLE IF NOT EXISTS score_changes (
    uri          TEXT NOT NULL REFERENCES posts(uri),
    team         TEXT NOT NULL,
    old_score    INTEGER NOT NULL,
    new_score    INTEGER NOT NULL,
    old_matches  TEXT,               -- what matched before, e.g. "lions 2, detroit 1"
    changed_at   TEXT NOT NULL       -- UTC ISO 8601, the same for a whole run
);

-- What the model check (feed/checker.py) said about a post for a team. No row = not checked,
-- and the feeds go by points.
CREATE TABLE IF NOT EXISTS post_labels (
    uri         TEXT NOT NULL REFERENCES posts(uri),
    team        TEXT NOT NULL,
    label       TEXT NOT NULL,       -- main, shared, passing, roundup, ad or other
    who         TEXT NOT NULL,       -- person, news or automated
    model       TEXT NOT NULL,       -- e.g. "qwen3.5:4b"
    prompt      INTEGER NOT NULL,    -- feed/labels.py PROMPT_VERSION
    checked_at  TEXT NOT NULL,       -- UTC ISO 8601
    PRIMARY KEY (uri, team)
);

-- Posts that just missed: one point short for a team, with one of that team's own words
-- (scoring.near_misses), and not in `posts` for any team. Only for finding what the rules
-- miss and for howardDB: the feed server and the model check never read it.
CREATE TABLE IF NOT EXISTS near_misses (
    uri          TEXT NOT NULL,
    team         TEXT NOT NULL,
    score        INTEGER NOT NULL,
    matched      TEXT NOT NULL,      -- e.g. "lions 2, win 1"
    held         TEXT,               -- why its points were capped: 'weak' or 'crowded'; else NULL
    game_id      TEXT,               -- this team's game, if the post came during its windows
    author_did   TEXT NOT NULL,      -- this and the rest are as in posts
    created_at   TEXT NOT NULL,
    seen_at      TEXT NOT NULL,
    text         TEXT,
    extra_text   TEXT,
    is_reply     INTEGER NOT NULL,
    reply_root   TEXT,
    langs        TEXT,
    deleted_at   TEXT,
    PRIMARY KEY (uri, team)
);

CREATE INDEX IF NOT EXISTS near_misses_by_team ON near_misses (team, seen_at);

-- Small values the listener keeps between runs. The Jetstream cursor lives here.
CREATE TABLE IF NOT EXISTS state (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Accounts the weekly job (feed/tiers.py) has checked.
CREATE TABLE IF NOT EXISTS accounts (
    did           TEXT PRIMARY KEY,
    handle        TEXT,               -- latest known; can change, so match on did
    posts_30d     INTEGER,            -- posts in the 30 days before checked_at
    last_post_at  TEXT,               -- newest post seen, as written by Bluesky
    found_via     TEXT,               -- seed, team, tier, saved_posts, follows
    checked_at    TEXT                -- UTC ISO 8601 of the last weekly check
);

-- Each account's tier for each team it posts about (one row per account and team).
CREATE TABLE IF NOT EXISTS account_tiers (
    did             TEXT NOT NULL REFERENCES accounts(did),
    team            TEXT NOT NULL,
    tier            TEXT,             -- 'team', 'writer', 'gameday', 'gametime', 'regular' or NULL
    team_posts_30d  INTEGER,          -- posts in the 30 days scoring 3+ for this team
    share           REAL,             -- team_posts_30d / accounts.posts_30d
    runs_below      INTEGER NOT NULL DEFAULT 0,  -- weekly runs in a row below its tier
    PRIMARY KEY (did, team)
);

-- Every tier change, for the weekly report and for howardDB.
CREATE TABLE IF NOT EXISTS tier_changes (
    did             TEXT NOT NULL,
    handle          TEXT,
    team            TEXT NOT NULL,
    old_tier        TEXT,
    new_tier        TEXT,
    share           REAL,
    team_posts_30d  INTEGER,
    reason          TEXT,
    changed_at      TEXT NOT NULL
);

-- NFL games from ESPN (feed/games.py), from yesterday to a week ahead, kept afterwards.
CREATE TABLE IF NOT EXISTS games (
    game_id      TEXT PRIMARY KEY,   -- ESPN's game id
    tipoff       TEXT NOT NULL,      -- kickoff, UTC ISO 8601 (named as in the NBA feeds)
    time_known   INTEGER NOT NULL,   -- 0 while ESPN has only the date
    home         TEXT NOT NULL,
    away         TEXT NOT NULL,
    season_type  TEXT NOT NULL,      -- regular or playoffs
    status       TEXT NOT NULL,      -- ESPN's, e.g. STATUS_SCHEDULED, STATUS_POSTPONED
    fetched_at   TEXT NOT NULL
);

-- Each team's two windows for each game, in UTC (worked out in the team's own time zone).
-- None for postponed or cancelled games.
CREATE TABLE IF NOT EXISTS game_windows (
    game_id         TEXT NOT NULL REFERENCES games(game_id),
    team            TEXT NOT NULL,
    opponent        TEXT NOT NULL,
    gameday_start   TEXT NOT NULL,   -- 8am local on game day
    gameday_end     TEXT NOT NULL,   -- midnight local
    gametime_start  TEXT,            -- 1 hour before kickoff; NULL until the time is known
    gametime_end    TEXT,            -- 6 hours after that
    PRIMARY KEY (game_id, team)
);

CREATE INDEX IF NOT EXISTS game_windows_by_end ON game_windows (gameday_end);

-- Today's rosters from ESPN (feed/games.py). When present, these replace the committed
-- snapshot in rules/rosters.toml, so a traded player's words move with him that day.
CREATE TABLE IF NOT EXISTS rosters (
    team        TEXT NOT NULL,
    player      TEXT NOT NULL,       -- as ESPN writes it
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (team, player)
);
