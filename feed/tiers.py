"""Weekly job: sort accounts into tiers, per team, by how much of what they post is about it.

For each candidate account it reads the last 30 days of their posts from Bluesky's public
API once, scores each post for every team with feed/scoring.py, and works out a share per
team: posts scoring 3+ for that team out of all their posts. The default cutoffs live in
rules/shared.toml under [tiers]; a team's file can set its own:

    writer    share 50%+ and 5+ team posts    -> every post auto-in
    gameday   share 25%+ and 10+ team posts   -> auto-in 8am-midnight on game days
    gametime  share 10%+ and 10+ team posts   -> auto-in around the game itself
    regular   share 3%+ and 5+ team posts     -> never auto-in, but its posts need 3 points
                                                 where a stranger's need 5

For regulars only solid posts count (scoring open_threshold+), and the team must be 30%+ of
the account's solid posts about any team, so league-wide accounts aren't every team's regular.

Moving up happens on the run that earns it. Moving down waits until an account has been
below its tier for `demote_after_runs` runs in a row. An account with no posts at all
keeps its tiers until it's been quiet for `keep_quiet_days`.

Team accounts (official ones, and copies or mirrors of them) are listed by hand and get
the `team` tier whatever the numbers say, since they often post images with little text,
unless their posts are irrelevant: they must have posted in the last 30 days, and most of
their posts that have text must score at least 1 for their team.

Which accounts get checked (at most `max_accounts_per_run`), in this order:
  1. pinned, seed and team accounts from accounts.local.toml, and everyone in a tier
  2. authors with several saved posts in the database who aren't in a tier yet
  3. accounts followed by, or in starter packs made by, two or more writer/gameday accounts

Real account handles never go in the repo: seeds, pins, team accounts and blocks are read
from the gitignored accounts.local.toml (see accounts.local.example.toml).

Run it from the repo root (on the Pi, a systemd timer runs it Tuesdays around 4:30am Eastern):

    .venv/bin/python -m feed.tiers
"""

import logging
import os
import sqlite3
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from feed import bsky, db
from feed import scoring
from feed.scoring import RULES, post_text, score

log = logging.getLogger("tiers")

LOCAL_ACCOUNTS = Path(os.environ.get("FEED_ACCOUNTS", "accounts.local.toml"))
TIER_ORDER = ["team", "writer", "gameday", "gametime", "regular"]  # best first
TOP_TIERS = ("team", "writer", "gameday")  # whose follows and starter packs are read


@dataclass
class Level:
    name: str
    min_share: float
    min_posts: int
    min_focus: float = 0.0   # above 0: count solid posts, this fraction about this team


@dataclass
class Settings:
    levels: list[Level]                       # the default cutoffs
    lookback_days: int = 30
    demote_after_runs: int = 2
    keep_quiet_days: int = 90
    max_accounts_per_run: int = 3000
    team_levels: dict[str, list[Level]] = field(default_factory=dict)  # per-team cutoffs

    def levels_for(self, team: str) -> list[Level]:
        return self.team_levels.get(team, self.levels)


def load_settings(rules=RULES) -> Settings:
    tiers = dict(rules.shared["tiers"])
    levels = [Level(**level) for level in tiers.pop("level")]
    team_levels = {
        code: [Level(**level) for level in team["tiers"]["level"]]
        for code, team in rules.teams.items()
        if "level" in team.get("tiers", {})
    }
    return Settings(levels=levels, team_levels=team_levels, **tiers)


def load_local(path: Path = LOCAL_ACCOUNTS) -> dict:
    """Read the local accounts file.

    Returns {"block": [handles blocked for every team],
             "teams": {team: {"seed": [...], "team": [...], "pin": {handle: tier},
                              "block": [...]}}}.
    """
    if not path.exists():
        return {"block": [], "teams": {}}
    local = tomllib.loads(path.read_text())
    teams = {}
    for code, entry in local.get("teams", {}).items():
        teams[code] = {
            "seed": entry.get("seed", []),
            "team": entry.get("team", []),
            "pin": entry.get("pin", {}),
            "block": entry.get("block", []),
        }
    return {"block": local.get("block", []), "teams": teams}


def rank(tier: str | None) -> int:
    """Lower is better; no tier ranks below every tier."""
    return TIER_ORDER.index(tier) if tier in TIER_ORDER else len(TIER_ORDER)


def classify(posts: int, team_posts: int, levels: list[Level],
             solid: int = 0, solid_all: int = 0) -> str | None:
    """The best tier these 30-day numbers earn for one team, or None. `solid` is its posts
    scoring open_threshold+ for the team, `solid_all` the same summed over every team."""
    if posts == 0:
        return None
    for level in levels:
        count = solid if level.min_focus else team_posts
        if count / posts < level.min_share or count < level.min_posts:
            continue
        if level.min_focus and solid / solid_all < level.min_focus:
            continue
        return level.name
    return None


def next_tier(
    old: str | None,
    earned: str | None,
    runs_below: int,
    posts: int,
    last_post_at: str | None,
    now: datetime,
    settings: Settings,
) -> tuple[str | None, int, str]:
    """Decide an account's tier for one team after this run. Returns (tier, runs_below, reason)."""
    if posts == 0 and old is not None:
        quiet_since = _parse(last_post_at)
        if quiet_since and now - quiet_since < timedelta(days=settings.keep_quiet_days):
            return old, runs_below, "no posts; kept"
        return None, 0, f"no posts in {settings.keep_quiet_days} days"

    if rank(earned) <= rank(old):
        return earned, 0, "earned" if earned != old else "unchanged"

    runs_below += 1
    if runs_below >= settings.demote_after_runs:
        return earned, 0, f"below {old} for {runs_below} runs"
    return old, runs_below, f"below {old} ({runs_below} of {settings.demote_after_runs})"


def _parse(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def gather_candidates(conn, api, local_dids: dict[str, str], since: str, limit: int) -> dict[str, str]:
    """Pick which accounts to check this run. Returns {did: how it was found}."""
    found: dict[str, str] = {}

    def add(dids, via):
        for did in dids:
            if len(found) >= limit:
                return
            found.setdefault(did, via)

    for did, via in local_dids.items():
        add([did], via)
    tiers = db.load_tiers(conn)
    add(tiers, "tier")
    add(db.frequent_authors(conn, since, limit), "saved_posts")

    # Accounts that two or more of the top tiers (any team) follow or list in a starter pack.
    top = [did for did, by_team in tiers.items()
           if any(tier in TOP_TIERS for tier in by_team.values())]
    counts: Counter = Counter()
    for did in top:
        if len(found) >= limit:
            break
        try:
            shared = set(api.follows(did)) | set(api.starter_pack_members(did))
        except Exception as exc:  # one account's lists failing shouldn't stop the run
            log.warning("couldn't read follows for %s: %s", did, exc)
            continue
        counts.update(shared)
    add([did for did, n in counts.most_common() if n >= 2], "follows")
    return found


@dataclass
class Check:
    """One account's last 30 days, scored for every team."""
    posts: int = 0                                         # all posts
    team_posts: Counter = field(default_factory=Counter)   # team -> posts scoring 3+
    solid: Counter = field(default_factory=Counter)        # team -> posts scoring 5+ (open_threshold)
    with_text: int = 0                                     # posts with any text to score
    mentions: Counter = field(default_factory=Counter)     # team -> posts with text scoring 1+
    newest: str | None = None


def check_account(api, did: str, since: str, rules=RULES) -> Check:
    """Read an account's recent posts once and score each for every team."""
    records = api.recent_posts(did, since)
    check = Check(posts=len(records))
    for record in records:
        text, extra = post_text(record)
        full = (text + "\n" + extra).strip()
        scores = score(full, rules)
        if full:
            check.with_text += 1
        for team, team_score in scores.items():
            check.mentions[team] += 1
            if team_score.points >= rules.threshold:
                check.team_posts[team] += 1
            if team_score.points >= rules.open_threshold:
                check.solid[team] += 1
    check.newest = max((r.get("createdAt", "") for r in records), default=None)
    return check


def team_account_relevant(check: Check, team: str) -> bool:
    """A listed team account stays in if it posted in the last 30 days and most of its
    posts that have text score at least 1 for its team (image-only posts don't count)."""
    if check.posts == 0:
        return False
    return check.with_text == 0 or check.mentions[team] * 2 > check.with_text


def run(conn: sqlite3.Connection, api=bsky, local: dict | None = None,
        settings: Settings | None = None, now: datetime | None = None) -> list[dict]:
    """Do one weekly re-sort. Returns the tier changes made (also saved to tier_changes)."""
    settings = settings or load_settings()
    local = local if local is not None else load_local()
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=settings.lookback_days)).isoformat()

    # The local file names accounts by handle; everything else works on DIDs.
    named = set(local["block"])
    for entry in local["teams"].values():
        named |= set(entry["seed"]) | set(entry["team"]) | set(entry["pin"]) | set(entry["block"])
    profiles = {p["handle"]: p for p in api.profiles(sorted(named))} if named else {}
    for handle in sorted(named - set(profiles)):
        log.warning("local account not found: %s", handle)

    def dids(handles):
        return [profiles[h]["did"] for h in handles if h in profiles]

    blocked_everywhere = set(dids(local["block"]))
    pins: dict[str, dict[str, str]] = {}          # did -> {team: tier}
    team_accounts: dict[str, set[str]] = {}       # did -> {team}
    blocks: dict[str, set[str]] = {}              # did -> {team}
    local_dids: dict[str, str] = {}               # did -> how it was found
    for code, entry in local["teams"].items():
        for h, tier in entry["pin"].items():
            if h in profiles:
                pins.setdefault(profiles[h]["did"], {})[code] = tier
                local_dids.setdefault(profiles[h]["did"], "pin")
        for did in dids(entry["team"]):
            team_accounts.setdefault(did, set()).add(code)
            local_dids.setdefault(did, "team")
        for did in dids(entry["block"]):
            blocks.setdefault(did, set()).add(code)
        for did in dids(entry["seed"]):
            local_dids.setdefault(did, "seed")

    # Score with today's rosters from ESPN when feed/games.py has saved them.
    rosters = db.load_rosters(conn)
    rules = scoring.load_rules(rosters=rosters) if rosters else RULES

    candidates = gather_candidates(conn, api, local_dids, since, settings.max_accounts_per_run)
    handles = {p["did"]: p["handle"] for p in api.profiles(list(candidates))}

    changes = []
    for did, via in candidates.items():
        try:
            check = check_account(api, did, since, rules)
        except Exception as exc:
            log.warning("couldn't read posts for %s: %s", handles.get(did, did), exc)
            continue

        old_account = db.get_account(conn, did) or {}
        last_post_at = check.newest or old_account.get("last_post_at")
        handle = handles.get(did, old_account.get("handle"))
        db.save_account(conn, {
            "did": did, "handle": handle, "posts_30d": check.posts,
            "last_post_at": last_post_at, "found_via": via, "checked_at": now.isoformat(),
        })

        old_tiers = db.get_account_tiers(conn, did)
        teams = (set(check.team_posts) | set(old_tiers) | set(pins.get(did, {}))
                 | team_accounts.get(did, set()))
        for team in sorted(teams):
            old = old_tiers.get(team, {})
            old_tier = old.get("tier")
            if old_tier == "team" and team not in team_accounts.get(did, set()):
                old_tier = None  # taken off the team-account list
            team_posts = check.team_posts[team]
            earned = classify(check.posts, team_posts, settings.levels_for(team),
                              check.solid[team], check.solid.total())

            if did in blocked_everywhere or team in blocks.get(did, set()):
                tier, runs_below, reason = None, 0, "blocked"
            elif team in team_accounts.get(did, set()):
                if team_account_relevant(check, team):
                    tier, runs_below, reason = "team", 0, "team account"
                else:
                    tier, runs_below, reason = None, 0, "team account; posts not relevant"
            elif team in pins.get(did, {}):
                tier, runs_below, reason = pins[did][team], 0, "pinned"
            else:
                tier, runs_below, reason = next_tier(
                    old_tier, earned, old.get("runs_below", 0), check.posts,
                    last_post_at, now, settings,
                )

            share = team_posts / check.posts if check.posts else None
            db.save_account_tier(conn, {
                "did": did, "team": team, "tier": tier, "team_posts_30d": team_posts,
                "share": share, "runs_below": runs_below,
            })
            if tier != old.get("tier"):
                change = {
                    "did": did, "handle": handle, "team": team, "old_tier": old.get("tier"),
                    "new_tier": tier, "share": share, "team_posts_30d": team_posts,
                    "reason": reason, "changed_at": now.isoformat(),
                }
                db.log_tier_change(conn, change)
                changes.append(change)

    report(conn, len(candidates), changes)
    return changes


def report(conn: sqlite3.Connection, checked: int, changes: list[dict]) -> None:
    """Write the weekly summary to the log (the journal, on the Pi)."""
    counts: dict[str, Counter] = {}
    for by_team in db.load_tiers(conn).values():
        for team, tier in by_team.items():
            counts.setdefault(team, Counter())[tier] += 1
    log.info("checked %d accounts", checked)
    for team in sorted(counts):
        log.info("  %s: %s", team,
                 ", ".join(f"{t} {counts[team].get(t, 0)}" for t in TIER_ORDER))
    for c in changes:
        share = f"{c['share']:.0%}" if c["share"] is not None else "-"
        log.info("  %s %s: %s -> %s (share %s, %s team posts; %s)", c["team"], c["handle"],
                 c["old_tier"] or "none", c["new_tier"] or "none", share,
                 c["team_posts_30d"], c["reason"])
    if not changes:
        log.info("  no tier changes")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    conn = db.connect()
    try:
        run(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
