"""Tests for the model check: the question, the checker and the labelled feed. No network."""

import io
import json
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import label_report  # noqa: E402
from feed import checker, db, labels, server  # noqa: E402

NOW = datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc)


@pytest.fixture
def conn(tmp_path):
    conn = db.connect(tmp_path / "feed.sqlite")
    yield conn
    conn.close()


def add(conn, rkey, score, team="DET", via=None, minutes_ago=5, text="a post", game_id=None):
    uri = f"at://did:plc:fan/app.bsky.feed.post/{rkey}"
    seen = (NOW - timedelta(minutes=minutes_ago)).isoformat()
    with conn:
        conn.execute("INSERT OR IGNORE INTO posts (uri, author_did, created_at, seen_at, text, is_reply) "
                     "VALUES (?, 'did:plc:fan', ?, ?, ?, 0)", (uri, seen, seen, text))
        conn.execute("INSERT INTO post_teams (uri, team, score, via_tier, game_id) VALUES (?, ?, ?, ?, ?)",
                     (uri, team, score, via, game_id))
    return uri


def label(conn, uri, value, team="DET"):
    db.save_label(conn, uri, team, value, "person", "m", 1, NOW.isoformat())


def short(uris):
    return [uri.rsplit("/", 1)[1] for uri in uris]


def feed(conn, use_labels=True, team="DET"):
    return set(short(uri for uri, _ in db.team_feed(conn, team, use_labels=use_labels)))


def test_labels_decide_where_there_is_one(conn):
    for rkey, score, value in [("low_main", 3, "main"), ("low_shared", 4, "shared"), ("high_other", 9, "other"),
                               ("high_ad", 5, "ad"), ("low_none", 3, None), ("high_none", 5, None),
                               ("too_low", 2, "main")]:
        uri = add(conn, rkey, score)
        if value:
            label(conn, uri, value)
    assert feed(conn) == {"low_main", "low_shared", "high_none"}
    assert feed(conn, use_labels=False) == {"high_other", "high_ad", "high_none"}


def test_a_label_for_one_team_doesnt_count_for_another(conn):
    uri = add(conn, "game", 6)
    add(conn, "game", 6, team="GB")
    label(conn, uri, "passing", team="GB")
    assert feed(conn) == {"game"}
    assert feed(conn, team="GB") == set()


def test_team_accounts_and_writers_stay_in_whatever_the_label(conn):
    label(conn, add(conn, "writer", 6, via="writer"), "other")
    assert feed(conn) == {"writer"}


def test_opponents_posts_at_gametime_go_by_label_too(conn):
    tip = NOW - timedelta(hours=1)
    def at(hours):
        return (tip + timedelta(hours=hours)).isoformat()
    with conn:
        conn.execute("INSERT INTO games VALUES ('g1', ?, 1, 'DET', 'GB', 'regular', 'x', 'x')", (at(0),))
        for team, other in (("DET", "GB"), ("GB", "DET")):
            conn.execute("INSERT INTO game_windows VALUES ('g1', ?, ?, ?, ?, ?, ?)",
                         (team, other, at(-9), at(5), at(-1), at(5)))
    label(conn, add(conn, "their_fan", 4, team="GB", game_id="g1"), "main", team="GB")
    label(conn, add(conn, "their_ad", 8, team="GB", game_id="g1"), "ad", team="GB")
    assert feed(conn) == {"their_fan"}


def test_unlabelled_is_newest_first_and_skips_what_doesnt_need_checking(conn):
    add(conn, "old", 5, minutes_ago=60 * 30)
    add(conn, "first", 5, minutes_ago=9)
    add(conn, "second", 3, minutes_ago=1)
    add(conn, "low", 2)
    add(conn, "writer", 5, via="writer")
    add(conn, "gametime", 5, via="gametime", minutes_ago=20)
    label(conn, add(conn, "done", 5), "main")
    db.mark_deleted(conn, add(conn, "deleted", 5), NOW.isoformat())
    rows = db.unlabelled(conn, (NOW - timedelta(hours=24)).isoformat(), 3, 10)
    assert short(r["uri"] for r in rows) == ["second", "first", "gametime"]


def test_game_status():
    names = {"DET": "Detroit Lions", "GB": "Green Bay Packers"}
    def at(hours, team="DET"):
        seen = datetime(2026, 12, 20, tzinfo=timezone.utc) + timedelta(hours=hours)
        return labels.game_status(team, seen.isoformat(), [("2026-12-20T00:00Z", "GB", "DET")], names)
    assert at(-4) == "no game on"
    assert at(-1) == "about to play the Green Bay Packers"
    assert at(0) == at(3) == "playing the Green Bay Packers now"     # a game runs about 3 1/4 hours
    assert at(2, "GB") == "playing the Detroit Lions now"
    assert at(4) == "just finished playing the Green Bay Packers"
    assert at(6) == "no game on"


def test_checker_asks_and_saves(conn):
    uri = add(conn, "p", 5, text="What a run by Gibbs")
    db.save_roster(conn, "DET", ["Jahmyr Gibbs"], NOW.isoformat())
    asked = []
    def ask(url, model, text):
        asked.append((url, model, text))
        return {"label": "main", "who": "person"}
    check = checker.Checker(conn, "http://mini:1", "some-model", ask=ask)
    assert check.step(NOW) == 1
    assert check.step(NOW) == 0     # nothing left
    url, model, text = asked[0]
    assert (url, model) == ("http://mini:1", "some-model")
    assert "Team: Detroit Lions\nPlayers: Jahmyr Gibbs\nRight now: no game on" in text
    assert "What a run by Gibbs" in text
    assert conn.execute("SELECT uri, team, label, who, model, prompt FROM post_labels").fetchall() == [
        (uri, "DET", "main", "person", "some-model", labels.PROMPT_VERSION)]


def test_checker_leaves_older_posts_alone(conn):
    add(conn, "new", 5, minutes_ago=50)
    add(conn, "old", 5, minutes_ago=70)
    check = checker.Checker(conn, "u", "m", ask=lambda *a: {"label": "main", "who": "person"})
    while check.step(NOW):
        pass
    assert short(u for u, in conn.execute("SELECT uri FROM post_labels")) == ["new"]


def test_checker_keeps_the_good_answer_when_the_model_drops_out(conn):
    add(conn, "a", 5, text="first", minutes_ago=1)
    add(conn, "b", 5, text="second", minutes_ago=2)
    def ask(url, model, text):
        if "first" in text:
            raise labels.ModelUnavailable("refused")
        return {"label": "main", "who": "person"}
    with pytest.raises(labels.ModelUnavailable):
        checker.Checker(conn, "u", "m", ask=ask).step(NOW)
    assert conn.execute("SELECT COUNT(*) FROM post_labels").fetchone() == (1,)


def test_checker_gives_up_on_posts_with_bad_answers(conn):
    for n in range(3):      # more than fit in one step, so they could block the rest
        add(conn, f"odd{n}", 5, text="odd", minutes_ago=1)
    add(conn, "fine", 5, text="fine", minutes_ago=9)
    def ask(url, model, text):
        if "odd" in text:
            raise labels.BadAnswer("?")
        return {"label": "main", "who": "person"}
    check = checker.Checker(conn, "u", "m", ask=ask)
    steps = 0
    while check.step(NOW):
        steps += 1
        assert steps < 20
    assert short(u for u, in conn.execute("SELECT uri FROM post_labels")) == ["fine"]


def reply(monkeypatch, content):
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps({"message": {"content": content}}).encode()))


def test_ask_reads_the_answer(monkeypatch):
    reply(monkeypatch, '{"label": "shared", "who": "news"}')
    assert labels.ask("http://x", "m", "q") == {"label": "shared", "who": "news"}


@pytest.mark.parametrize("content", ["", "not json", '{"label": "great", "who": "news"}', '{"label": "main"}', "[]"])
def test_ask_refuses_odd_answers(monkeypatch, content):
    reply(monkeypatch, content)
    with pytest.raises(labels.BadAnswer):
        labels.ask("http://x", "m", "q")


def test_ask_says_when_the_server_is_down(monkeypatch):
    def refuse(*a, **k):
        raise urllib.error.URLError("refused")
    monkeypatch.setattr("urllib.request.urlopen", refuse)
    with pytest.raises(labels.ModelUnavailable):
        labels.ask("http://x", "m", "q")


def test_the_switch_is_off_unless_turned_on(tmp_path):
    def load(**extra):
        return server.load_settings(tmp_path / "none", {
            "FEED_HOSTNAME": "pi.example.ts.net", "FEED_PUBLISHER_DID": "did:plc:000000000000000000000001", **extra})
    assert load().use_labels is False
    assert load(FEED_USE_LABELS="on").use_labels is True
    with pytest.raises(server.SettingsError):
        load(FEED_USE_LABELS="maybe")


def test_server_uses_the_switch(conn):
    label(conn, add(conn, "out", 9), "other")
    settings = server.Settings("pi.example.ts.net", "did:plc:me")
    query = {"feed": [settings.feed_uri("DET")]}
    assert len(server.feed_skeleton(conn, settings, query)["feed"]) == 1
    settings.use_labels = True
    assert server.feed_skeleton(conn, settings, query)["feed"] == []


def test_report_finds_both_kinds(conn):
    label(conn, add(conn, "out", 9), "other")
    label(conn, add(conn, "in", 3), "main")
    out, let_in = label_report.compare(conn, "DET", "2026-01-01")
    assert (short(out), short(let_in)) == (["out"], ["in"])
