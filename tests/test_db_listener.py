"""Tests for feed/db.py and the listener's handling of Jetstream messages.

Each test uses its own temporary database. Run with: .venv/bin/python -m pytest
"""

import json

import pytest

from feed import db
from feed.listener import Live, handle_message


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.sqlite")
    yield c
    c.close()


def message(text, operation="create", rkey="3abc", langs=("en",), reply=False,
            time_us=1_766_000_000_000_000, embed=None):
    """Build a Jetstream message shaped like the real ones."""
    commit = {"operation": operation, "collection": "app.bsky.feed.post", "rkey": rkey}
    if operation == "create":
        record = {"text": text, "langs": list(langs), "createdAt": "2026-12-18T01:00:00.000Z"}
        if embed:
            record["embed"] = embed
        if reply:
            record["reply"] = {"root": {"uri": "at://did:plc:root/app.bsky.feed.post/1"},
                               "parent": {"uri": "at://did:plc:root/app.bsky.feed.post/1"}}
        commit["record"] = record
    return json.dumps({"did": "did:plc:example", "time_us": time_us, "kind": "commit", "commit": commit})


def rows(conn, sql):
    return conn.execute(sql).fetchall()


def test_matching_post_is_saved_with_its_matches(conn):
    handle_message(conn, message("Packers up 10 at halftime"))
    assert rows(conn, "SELECT text, is_reply FROM posts") == [("Packers up 10 at halftime", 0)]
    assert rows(conn, "SELECT team, score, via_tier FROM post_teams") == [("GB", 5, None)]
    assert sorted(rows(conn, "SELECT team, phrase, points FROM post_matches")) == [
        ("GB", "halftime", 1), ("GB", "packers", 4)]


def test_every_team_mentioned_is_linked(conn):
    handle_message(conn, message("Packers at the Detroit Lions tonight, Green Bay favored"))
    assert sorted(rows(conn, "SELECT team, score FROM post_teams")) == [("DET", 5), ("GB", 5)]


def test_other_team_posts_are_saved_too(conn):
    handle_message(conn, message("Miami Dolphins by 20"))
    assert rows(conn, "SELECT team, score FROM post_teams") == [("MIA", 5)]


def test_link_card_text_counts(conn):
    card = {"$type": "app.bsky.embed.external",
            "external": {"title": "Detroit Lions' secondary woes", "description": ""}}
    handle_message(conn, message("New column", embed=card))
    assert rows(conn, "SELECT extra_text FROM posts") == [("Detroit Lions' secondary woes",)]
    assert rows(conn, "SELECT team, score FROM post_teams") == [("DET", 6)]   # + "secondary"


def test_low_score_and_other_languages_are_not_saved(conn):
    handle_message(conn, message("Love Jared", rkey="a"))
    handle_message(conn, message("Detroit Lions vencem", rkey="b", langs=("pt",)))
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(0,)]


def test_near_miss_is_saved_apart_from_the_feeds(conn):
    live = Live(windows=[{"game_id": "g1", "team": "BUF", "gameday_start": "2025-01-01",
                          "gameday_end": "2027-01-01", "gametime_start": None, "gametime_end": None}])
    for _ in range(2):  # the second is a replay after a reconnect
        handle_message(conn, message("Bills win!"), live)
    assert rows(conn, "SELECT team, score, matched, held, game_id, text FROM near_misses") == [
        ("BUF", 2, "bills 1, win 1", "weak", "g1", "Bills win!")]
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(0,)]
    assert rows(conn, "SELECT COUNT(*) FROM post_teams") == [(0,)]


def test_what_is_not_a_near_miss(conn):
    handle_message(conn, message("Bills", rkey="a"))                          # 1 point
    handle_message(conn, message("Green curry", rkey="b"))                    # no team word
    handle_message(conn, message("Bills win, shirts $22.49", rkey="c"))       # an ad
    handle_message(conn, message("Bills vencem, win", rkey="d", langs=("pt",)))
    handle_message(conn, message("Detroit Lions win, Bills win", rkey="e"))   # saved for DET
    assert rows(conn, "SELECT uri FROM near_misses") == []
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(1,)]


def test_deleting_a_near_miss_drops_its_text(conn):
    handle_message(conn, message("Bills win!"))
    handle_message(conn, message(None, operation="delete"))
    (text, deleted_at), = rows(conn, "SELECT text, deleted_at FROM near_misses")
    assert text is None and deleted_at is not None


def test_reply_root_is_kept(conn):
    handle_message(conn, message("Detroit Lions block!", reply=True))
    assert rows(conn, "SELECT is_reply, reply_root FROM posts") == [(1, "at://did:plc:root/app.bsky.feed.post/1")]


def test_replayed_post_is_saved_once(conn):
    handle_message(conn, message("Detroit Lions win"))
    handle_message(conn, message("Detroit Lions win"))  # same post again after a reconnect
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(1,)]
    assert rows(conn, "SELECT COUNT(*) FROM post_matches") == [(2,)]   # detroit lions, win
    assert rows(conn, "SELECT COUNT(*) FROM post_teams") == [(1,)]


def test_delete_hides_post_and_drops_text(conn):
    handle_message(conn, message("Detroit Lions win"))
    handle_message(conn, message(None, operation="delete"))
    (text, extra, deleted_at), = rows(conn, "SELECT text, extra_text, deleted_at FROM posts")
    assert text is None and extra is None and deleted_at is not None


def test_delete_of_unknown_post_writes_nothing(conn):
    handle_message(conn, message(None, operation="delete", rkey="never-saved"))
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(0,)]


def test_edits_are_ignored(conn):
    handle_message(conn, message("Detroit Lions win"))
    edit = json.loads(message("Detroit Lions win big", operation="create"))
    edit["commit"]["operation"] = "update"
    handle_message(conn, json.dumps(edit))
    assert rows(conn, "SELECT text FROM posts") == [("Detroit Lions win",)]


def test_handle_message_returns_cursor(conn):
    assert handle_message(conn, message("anything", time_us=123)) == 123


def test_state_round_trip(conn):
    assert db.get_state(conn, "cursor") is None
    db.set_state(conn, "cursor", "100")
    db.set_state(conn, "cursor", "200")
    assert db.get_state(conn, "cursor") == "200"


# --- Account tiers in the listener ------------------------------------------------------

def test_writer_posts_are_saved_whatever_they_score(conn):
    tiers = Live(tiers={"did:plc:example": {"DET": "writer"}})
    handle_message(conn, message("New article up, link below", rkey="a"), tiers)
    handle_message(conn, message("Notas del partido", rkey="b", langs=("es",)), tiers)
    assert sorted(rows(conn, "SELECT team, score, via_tier FROM post_teams")) == [
        ("DET", 0, "writer"), ("DET", 0, "writer")]


def test_team_accounts_are_auto_in(conn):
    handle_message(conn, message("", rkey="a"), Live(tiers={"did:plc:example": {"GB": "team"}}))
    assert rows(conn, "SELECT team, via_tier FROM post_teams") == [("GB", "team")]


def test_tier_post_also_records_teams_it_scored_for(conn):
    handle_message(conn, message("Packers at the Detroit Lions tonight"), Live(tiers={"did:plc:example": {"DET": "writer"}}))
    assert sorted(rows(conn, "SELECT team, score, via_tier FROM post_teams")) == [
        ("DET", 5, "writer"), ("GB", 4, None)]


def test_gameday_and_gametime_tiers_are_off_without_a_game(conn):
    for tier in ("gameday", "gametime"):
        handle_message(conn, message("New article up", rkey=tier), Live(tiers={"did:plc:example": {"DET": tier}}))
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(0,)]


def test_posts_saved_on_words_have_no_tier(conn):
    handle_message(conn, message("Detroit Lions win"), Live(tiers={"did:plc:someone-else": {"DET": "writer"}}))
    assert rows(conn, "SELECT via_tier FROM post_teams") == [(None,)]


def test_regulars_are_never_auto_in(conn):
    handle_message(conn, message("lunch"), Live(tiers={"did:plc:example": {"DET": "regular"}}))
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(0,)]
