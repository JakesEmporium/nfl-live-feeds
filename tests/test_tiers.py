"""Tests for feed/tiers.py, using made-up accounts and a fake Bluesky API (no network)."""

from datetime import datetime, timedelta, timezone

import pytest

from feed import db, tiers
from feed.tiers import Level, Settings, classify, next_tier

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
SETTINGS = Settings(levels=[Level("writer", 0.50, 5), Level("gameday", 0.25, 10),
                            Level("gametime", 0.10, 10)])


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.sqlite")
    yield c
    c.close()


def days_ago(n):
    return (NOW - timedelta(days=n)).isoformat()


# --- classify: which tier the 30-day numbers earn ----------------------------------------

@pytest.mark.parametrize("posts, team_posts, expected", [
    (10, 5, "writer"),      # 50%, 5 team posts
    (8, 4, None),           # 50% but only 4 team posts
    (40, 10, "gameday"),    # 25%
    (100, 10, "gametime"),  # 10%
    (200, 19, None),        # 9.5%
    (20, 9, None),          # 45% but under 10 team posts for gameday
    (0, 0, None),
])
def test_classify(posts, team_posts, expected):
    assert classify(posts, team_posts, SETTINGS.levels) == expected


# --- next_tier: up right away, down after two runs, quiet accounts kept 90 days ----------

def test_promotion_is_immediate():
    assert next_tier("gametime", "writer", 1, 20, days_ago(1), NOW, SETTINGS)[:2] == ("writer", 0)
    assert next_tier(None, "gameday", 0, 40, days_ago(1), NOW, SETTINGS)[:2] == ("gameday", 0)


def test_demotion_waits_for_two_runs_in_a_row():
    tier, below, _ = next_tier("writer", "gameday", 0, 40, days_ago(1), NOW, SETTINGS)
    assert (tier, below) == ("writer", 1)
    tier, below, _ = next_tier("writer", "gameday", below, 40, days_ago(1), NOW, SETTINGS)
    assert (tier, below) == ("gameday", 0)


def test_a_good_week_resets_the_count():
    assert next_tier("writer", "writer", 1, 10, days_ago(1), NOW, SETTINGS)[:2] == ("writer", 0)


def test_quiet_account_keeps_its_tier_for_90_days():
    assert next_tier("writer", None, 0, 0, days_ago(60), NOW, SETTINGS)[:2] == ("writer", 0)
    assert next_tier("writer", None, 0, 0, days_ago(91), NOW, SETTINGS)[:2] == (None, 0)


# --- a whole run against a fake API ----------------------------------------------------

class FakeBluesky:
    """Stands in for feed/bsky.py. Accounts are {handle: [post texts]}."""

    def __init__(self, accounts, follows=None):
        self.accounts = accounts
        self.follows_of = follows or {}

    def did(self, handle):
        return "did:plc:" + handle.split(".")[0]

    def profiles(self, actors):
        by_did = {self.did(h): h for h in self.accounts}
        out = []
        for a in actors:
            handle = by_did.get(a, a)
            if handle in self.accounts:
                out.append({"did": self.did(handle), "handle": handle})
        return out

    def recent_posts(self, did, since):
        handle = next(h for h in self.accounts if self.did(h) == did)
        return [{"text": t, "createdAt": days_ago(1)} for t in self.accounts[handle]]

    def follows(self, did):
        return [self.did(h) for h in self.follows_of.get(did, [])]

    def starter_pack_members(self, did):
        return []


def run(conn, api, seed=(), pin=None, block=(), team=(), settings=SETTINGS):
    """One run with these Lions seeds, pins, blocks and team accounts."""
    local = {"block": [], "teams": {"DET": {
        "seed": list(seed), "pin": pin or {}, "block": list(block), "team": list(team)}}}
    return tiers.run(conn, api, local, settings, NOW)


def det_tiers(conn):
    return {did: t["DET"] for did, t in db.load_tiers(conn).items() if "DET" in t}


def test_seed_accounts_are_sorted_into_tiers(conn):
    api = FakeBluesky({
        "writer.example.com": ["#OnePride notes"] * 6 + ["lunch"] * 4,
        "fan.example.com": ["#OnePride!"] * 10 + ["other stuff"] * 30,
        "casual.example.com": ["#OnePride"] * 2 + ["other stuff"] * 30,
    })
    changes = run(conn, api, seed=api.accounts)
    assert db.load_tiers(conn) == {"did:plc:writer": {"DET": "writer"},
                                   "did:plc:fan": {"DET": "gameday"}}
    assert {(c["handle"], c["team"], c["new_tier"]) for c in changes} == {
        ("writer.example.com", "DET", "writer"), ("fan.example.com", "DET", "gameday")}
    assert db.get_account_tiers(conn, "did:plc:casual")["DET"]["share"] == pytest.approx(2 / 32)


def test_pins_and_blocks_override_the_numbers(conn):
    api = FakeBluesky({
        "quiet.example.com": ["lunch"] * 10,
        "loud.example.com": ["#OnePride"] * 10,
    })
    run(conn, api, pin={"quiet.example.com": "writer"}, block=["loud.example.com"])
    assert db.load_tiers(conn) == {"did:plc:quiet": {"DET": "writer"}}


def test_accounts_in_a_tier_are_rechecked_and_demoted_after_two_runs(conn):
    api = FakeBluesky({"writer.example.com": ["#OnePride"] * 10})
    run(conn, api, seed=["writer.example.com"])
    api.accounts["writer.example.com"] = ["#OnePride"] * 3 + ["lunch"] * 7  # 30%, only 3
    run(conn, api)  # no seed this time: found because it's already in a tier
    assert det_tiers(conn) == {"did:plc:writer": "writer"}
    run(conn, api)
    assert db.load_tiers(conn) == {}
    assert [r[0] for r in conn.execute("SELECT reason FROM tier_changes ORDER BY rowid")] == [
        "earned", "below writer for 2 runs"]


def test_new_accounts_are_found_through_shared_follows(conn):
    api = FakeBluesky(
        {"one.example.com": ["#OnePride"] * 10, "two.example.com": ["#OnePride"] * 10,
         "found.example.com": ["#OnePride"] * 10, "solo.example.com": ["#OnePride"] * 10},
        follows={"did:plc:one": ["found.example.com", "solo.example.com"],
                 "did:plc:two": ["found.example.com"]},
    )
    run(conn, api, seed=["one.example.com", "two.example.com"])
    run(conn, api)  # follows are read from accounts already in a top tier
    assert db.get_account(conn, "did:plc:found")["found_via"] == "follows"
    assert db.get_account(conn, "did:plc:solo") is None  # only one top account follows it


def test_one_account_gets_a_tier_per_team(conn):
    api = FakeBluesky({"both.example.com": ["#OnePride"] * 5 + ["Packers"] * 5})
    run(conn, api, seed=["both.example.com"])
    assert db.load_tiers(conn) == {"did:plc:both": {"DET": "writer", "GB": "writer"}}


def test_team_accounts_are_in_unless_irrelevant(conn):
    api = FakeBluesky({
        "mirror.example.com": ["Goff 300 yards", "", "", "Final: Detroit Lions 31"],  # images count
        "spam.example.com": ["buy now", "great deals", "Detroit"],
    })
    run(conn, api, team=["mirror.example.com", "spam.example.com"])
    assert det_tiers(conn) == {"did:plc:mirror": "team"}
    reasons = dict(conn.execute("SELECT handle, reason FROM tier_changes"))
    assert reasons == {"mirror.example.com": "team account"}


def test_per_team_cutoffs(conn):
    api = FakeBluesky({"fan.example.com": ["Packers"] * 3 + ["lunch"] * 7})
    strict = Settings(levels=SETTINGS.levels, team_levels={"GB": [Level("writer", 0.25, 3)]})
    run(conn, api, seed=["fan.example.com"], settings=strict)
    assert db.load_tiers(conn) == {"did:plc:fan": {"GB": "writer"}}


def test_settings_load_from_shared_rules():
    settings = tiers.load_settings()
    assert [lvl.name for lvl in settings.levels] == ["writer", "gameday", "gametime", "regular"]
    assert settings.max_accounts_per_run == 3000


def test_regulars_are_focused_on_the_team(conn):
    lunch = ["lunch"] * 90
    api = FakeBluesky({
        "local.example.com": ["#OnePride tonight"] * 5 + lunch,
        "league.example.com": [f"#{t} final" for t in
                               ("OnePride", "GoPackGo", "BillsMafia", "ChiefsKingdom", "FlyEaglesFly")] * 5 + lunch,
        "thin.example.com": ["Goff"] * 5 + lunch,                 # 3 points: not solid posts
        "rare.example.com": ["#OnePride tonight"] * 4 + lunch,
    })
    run(conn, api, seed=api.accounts, settings=tiers.load_settings())
    assert db.load_tiers(conn) == {"did:plc:local": {"DET": "regular"}}
