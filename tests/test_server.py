"""Tests for feed/server.py: settings, the three answers, paging, and a real HTTP run on
a local port. Run with: .venv/bin/python -m pytest
"""

import json
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

from feed import db, scoring, server
from feed.listener import Live, handle_message

PUBLISHER = "did:plc:000000000000000000000001"
HOST = "feeds.example.com"


def settings(db_path, **changes):
    return server.Settings(hostname=HOST, publisher=PUBLISHER, db_path=db_path, port=0,
                           feedback_path=db_path.parent / "feedback.sqlite", **changes)


def feed_uri(name):
    return f"at://{PUBLISHER}/app.bsky.feed.generator/{name}"


def message(text, at, rkey):
    time_us = int(datetime.fromisoformat(at).replace(tzinfo=timezone.utc).timestamp() * 1e6)
    return json.dumps({"did": "did:plc:fan", "time_us": time_us, "kind": "commit",
                       "commit": {"operation": "create", "collection": "app.bsky.feed.post",
                                  "rkey": rkey,
                                  "record": {"text": text, "langs": ["en"]}}})


@pytest.fixture
def db_path(tmp_path):
    """Five Lions posts; three share a second, to check paging doesn't skip any."""
    path = tmp_path / "feed.sqlite"
    conn = db.connect(path)
    live = Live(tiers={}, windows=[])
    for at, rkey in [("2026-12-19T20:00:00", "a"), ("2026-12-19T21:00:00", "b"),
                     ("2026-12-19T21:00:00", "c"), ("2026-12-19T21:00:00", "d"),
                     ("2026-12-19T22:00:00", "e")]:
        handle_message(conn, message("Detroit Lions win", at, rkey), live)
    handle_message(conn, message("Miami Dolphins win", "2026-12-19T22:00:00", "heat"), live)
    conn.close()
    return path


def rkeys(answer):
    return [item["post"].rsplit("/", 1)[1] for item in answer["feed"]]


def skeleton(path, **query):
    conn = db.connect_readonly(path)
    try:
        return server.feed_skeleton(conn, settings(path),
                                    {k: [v] for k, v in query.items()})
    finally:
        conn.close()


# --- Feed names ---------------------------------------------------------------------

def test_every_team_has_a_short_unique_feed_name():
    assert set(server.FEED_NAMES) == set(scoring.RULES.teams)
    names = list(server.FEED_NAMES.values())
    assert len(set(names)) == 32
    assert all(len(name) <= 15 for name in names)
    assert server.FEED_NAMES["DET"] == "detroit-lions"


# --- Settings -----------------------------------------------------------------------

def test_settings_come_from_the_file_and_the_environment_wins(tmp_path):
    path = tmp_path / "feed.env"
    path.write_text(f"# comment\nFEED_HOSTNAME={HOST}\nFEED_PUBLISHER_DID=\"{PUBLISHER}\"\n"
                    "FEED_PORT=3000\nFEED_PUBLISHED=det, mia\n")
    loaded = server.load_settings(path, environ={"FEED_PORT": "3100"})
    assert loaded.service_did == f"did:web:{HOST}"
    assert loaded.port == 3100
    assert loaded.published == ("DET", "MIA")


def test_all_feeds_are_published_by_default(tmp_path):
    loaded = server.load_settings(tmp_path / "missing.env",
                                  environ={"FEED_HOSTNAME": HOST, "FEED_PUBLISHER_DID": PUBLISHER})
    assert len(loaded.published) == 32
    assert loaded.port == 3001          # the NBA feed server has 3000 on the same Pi


@pytest.mark.parametrize("environ, word", [
    ({"FEED_PUBLISHER_DID": PUBLISHER}, "FEED_HOSTNAME"),
    ({"FEED_HOSTNAME": HOST}, "FEED_PUBLISHER_DID"),
    ({"FEED_HOSTNAME": HOST, "FEED_PUBLISHER_DID": "jake.example.com"}, "FEED_PUBLISHER_DID"),
    ({"FEED_HOSTNAME": HOST, "FEED_PUBLISHER_DID": PUBLISHER, "FEED_PUBLISHED": "DET,XYZ"},
     "XYZ"),
])
def test_bad_settings_stop_the_server_with_a_reason(tmp_path, environ, word):
    with pytest.raises(server.SettingsError, match=word):
        server.load_settings(tmp_path / "missing.env", environ=environ)


# --- Answers ------------------------------------------------------------------------

def test_did_document_points_at_the_hostname(db_path):
    doc = server.did_document(settings(db_path))
    assert doc["id"] == f"did:web:{HOST}"
    assert doc["service"] == [{"id": "#bsky_fg", "type": "BskyFeedGenerator",
                               "serviceEndpoint": f"https://{HOST}"}]


def test_describe_lists_only_published_feeds(db_path):
    answer = server.describe(settings(db_path, published=("DET", "MIA")))
    assert answer == {"did": f"did:web:{HOST}", "feeds": [
        {"uri": feed_uri("detroit-lions")}, {"uri": feed_uri("miami-dolphins")}]}


def test_a_feed_page_is_newest_first(db_path):
    answer = skeleton(db_path, feed=feed_uri("detroit-lions"))
    assert rkeys(answer) == ["e", "d", "c", "b", "a"]
    assert "cursor" not in answer           # not a full page: nothing more to fetch


def test_paging_through_posts_that_share_a_second(db_path):
    seen, cursor = [], None
    while True:
        query = {"feed": feed_uri("detroit-lions"), "limit": "2"}
        if cursor:
            query["cursor"] = cursor
        answer = skeleton(db_path, **query)
        seen += rkeys(answer)
        cursor = answer.get("cursor")
        if not cursor:
            break
    assert seen == ["e", "d", "c", "b", "a"]


def test_other_teams_feeds_answer_too(db_path):
    assert rkeys(skeleton(db_path, feed=feed_uri("miami-dolphins"))) == ["heat"]


@pytest.mark.parametrize("query, error", [
    ({}, "InvalidRequest"),
    ({"feed": feed_uri("detroit-piston")}, "UnknownFeed"),
    ({"feed": "at://did:plc:someone-else/app.bsky.feed.generator/detroit-lions"},
     "UnknownFeed"),
    ({"feed": feed_uri("detroit-lions"), "limit": "101"}, "InvalidRequest"),
    ({"feed": feed_uri("detroit-lions"), "limit": "zero"}, "InvalidRequest"),
    ({"feed": feed_uri("detroit-lions"), "cursor": "nonsense"}, "BadCursor"),
])
def test_bad_requests_get_a_named_error(db_path, query, error):
    with pytest.raises(server.RequestError) as caught:
        skeleton(db_path, **query)
    assert caught.value.error == error


def test_the_server_cannot_write_to_the_database(db_path):
    import sqlite3
    conn = db.connect_readonly(db_path)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM posts")
    conn.close()


def test_no_database_means_no_start(tmp_path):
    with pytest.raises(FileNotFoundError, match="listener"):
        db.connect_readonly(tmp_path / "none.sqlite")


# --- Over HTTP ----------------------------------------------------------------------

@pytest.fixture
def running(db_path):
    srv = server.make_server(settings(db_path))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def get(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_over_http(running):
    status, doc = get(running + "/.well-known/did.json")
    assert status == 200 and doc["id"] == f"did:web:{HOST}"

    status, answer = get(running + "/xrpc/app.bsky.feed.describeFeedGenerator")
    assert status == 200 and len(answer["feeds"]) == 32

    # A viewer's login token is sent by Bluesky; it makes no difference to the answer.
    url = (running + "/xrpc/app.bsky.feed.getFeedSkeleton?limit=2&feed="
           + feed_uri("detroit-lions"))
    status, answer = get(url, {"Authorization": "Bearer not-a-real-token"})
    assert status == 200 and rkeys(answer) == ["e", "d"] and answer["cursor"]

    status, answer = get(running + "/xrpc/app.bsky.feed.getFeedSkeleton?feed=at://x")
    assert status == 400 and answer["error"] == "UnknownFeed"

    status, _ = get(running + "/somewhere-else")
    assert status == 404


def test_listens_on_this_machine_only(db_path):
    srv = server.make_server(settings(db_path))
    assert srv.server_address[0] == "127.0.0.1"
    srv.server_close()


# --- Show more / show less ------------------------------------------------------------

LESS = "app.bsky.feed.defs#requestLess"
MORE = "app.bsky.feed.defs#requestMore"


def post_uri(rkey):
    return f"at://did:plc:fan/app.bsky.feed.post/{rkey}"


def test_each_post_says_which_feed_it_came_from(db_path):
    answer = skeleton(db_path, feed=feed_uri("detroit-lions"))
    assert {item["feedContext"] for item in answer["feed"]} == {"DET"}


def post(url, body: bytes):
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer not-a-real-token"})
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_taps_are_kept_for_review(running, db_path):
    from feed import feedback
    body = {"interactions": [
        {"item": post_uri("a"), "event": LESS, "feedContext": "DET"},
        {"item": post_uri("a"), "event": LESS, "feedContext": "DET"},
        {"item": post_uri("b"), "event": MORE, "feedContext": "DET"},
        {"item": post_uri("e"), "event": "app.bsky.feed.defs#interactionSeen",
         "feedContext": "DET"},                                    # not kept
        {"item": post_uri("c"), "event": LESS, "feedContext": "XYZ"},  # no such feed
        {"item": "not a link", "event": LESS, "feedContext": "DET"},
    ]}
    status, answer = post(running + "/xrpc/app.bsky.feed.sendInteractions",
                          json.dumps(body).encode())
    assert status == 200 and answer == {}

    path = db_path.parent / "feedback.sqlite"
    rows = feedback.report(path, db_path, since="2000-01-01")
    assert [(r["team"], r["uri"].rsplit("/", 1)[1], r["less"], r["more"]) for r in rows] == [
        ("DET", "a", 2, 0), ("DET", "b", 0, 1)]
    assert rows[0]["text"] == "Detroit Lions win"
    assert rows[0]["score"] == 6 and sorted(rows[0]["phrases"].split(", ")) == ["detroit lions 5", "win 1"]
    # Who tapped isn't kept anywhere.
    conn = sqlite3.connect(path)
    assert [c[1] for c in conn.execute("PRAGMA table_info(feedback)")] == [
        "id", "received_at", "team", "uri", "event"]
    conn.close()


def test_bad_tap_requests_are_refused(running):
    url = running + "/xrpc/app.bsky.feed.sendInteractions"
    assert post(url, b"not json")[0] == 400
    assert post(url, json.dumps({"interactions": [{}] * 101}).encode())[0] == 400
    assert post(running + "/xrpc/somewhere-else", b"{}")[0] == 404


def test_the_record_turns_the_buttons_on():
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import publish_feeds
    rec = publish_feeds.record(settings(Path("x/feed.sqlite")), "DET", "2026-12-19T00:00:00Z")
    assert rec["acceptsInteractions"] is True
