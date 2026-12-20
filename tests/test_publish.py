"""Tests for tools/publish_feeds.py: titles and descriptions within Bluesky's limits, the
record's shape, and publishing against a fake Bluesky. No network.
Run with: .venv/bin/python -m pytest
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import publish_feeds as pf  # noqa: E402
from feed import server  # noqa: E402

PUBLISHER = "did:plc:000000000000000000000001"
SETTINGS = server.Settings(hostname="feeds.example.com", publisher=PUBLISHER)


def test_titles_and_descriptions_fit_bluesky_limits():
    for team in server.FEED_NAMES:
        assert len(pf.title(team)) <= pf.MAX_TITLE, team
        assert len(pf.description(team)) <= pf.MAX_DESCRIPTION, team


def test_lions_record():
    assert pf.title("DET") == "Detroit Lions"
    assert pf.nickname("SF") == "49ers"
    assert pf.nickname("WSH") == "Commanders"
    rec = pf.record(SETTINGS, "DET", "2026-12-19T00:00:00.000Z")
    assert rec["did"] == "did:web:feeds.example.com"
    assert rec["$type"] == "app.bsky.feed.generator"
    assert rec["description"].startswith("Posts about the Lions from fans")
    assert "from an hour before kickoff" in rec["description"]
    assert rec["description"].endswith("\n\nNot affiliated with the NFL or the Lions.")


class FakeBluesky(pf.Bluesky):
    def __init__(self, existing=None):
        super().__init__("https://pds.example.com")
        self.did = PUBLISHER
        self.records = dict(existing or {})

    def get_record(self, rkey):
        return self.records.get(rkey)

    def put_record(self, rkey, value):
        self.records[rkey] = value

    def delete_record(self, rkey):
        self.records.pop(rkey, None)


def test_publishing_again_updates_in_place_and_keeps_the_creation_time():
    api = FakeBluesky({"detroit-lions": {"createdAt": "2026-12-19T00:00:00.000Z",
                                         "did": "did:web:feeds.example.com", "displayName": "Old"}})
    pf.publish(api, SETTINGS, ["DET", "MIA"])
    assert api.records["detroit-lions"]["createdAt"] == "2026-12-19T00:00:00.000Z"
    assert api.records["detroit-lions"]["displayName"] == "Detroit Lions"
    assert api.records["miami-dolphins"]["displayName"] == "Miami Dolphins"


def test_a_record_pointing_at_another_server_is_left_alone():
    # The NBA feeds share the account: a record another server answers for isn't touched.
    other = {"createdAt": "2026-12-19T00:00:00.000Z", "did": "did:web:nba.example.com"}
    api = FakeBluesky({"detroit-lions": dict(other)})
    with pytest.raises(pf.OtherServerError):
        pf.publish(api, SETTINGS, ["DET"])
    assert api.records["detroit-lions"] == other
    # After this server moves to a new hostname, --move updates its own records.
    pf.publish(api, SETTINGS, ["DET"], move=True)
    assert api.records["detroit-lions"]["did"] == "did:web:feeds.example.com"


def test_no_feed_name_is_an_nba_feeds_name(monkeypatch):
    assert not set(server.FEED_NAMES.values()) & server.NBA_FEED_NAMES
    monkeypatch.setitem(server.FEED_NAMES, "DET", "detroit-pistons")
    api = FakeBluesky()
    with pytest.raises(pf.OtherServerError):
        pf.publish(api, SETTINGS, ["DET"])
    assert api.records == {}


def test_remove_takes_a_feed_down():
    api = FakeBluesky({"miami-dolphins": {}})
    pf.remove(api, ["MIA"])
    assert api.records == {}


def test_dry_run_writes_nothing(tmp_path, monkeypatch, capsys):
    env = tmp_path / "feed.env"
    env.write_text(f"FEED_HOSTNAME=feeds.example.com\nFEED_PUBLISHER_DID={PUBLISHER}\n")
    monkeypatch.setattr(server, "SETTINGS_FILE", env)
    monkeypatch.setattr(server.load_settings, "__defaults__", (env, {}))

    def no_network(*args, **kwargs):
        raise AssertionError("the dry run went to the network")
    monkeypatch.setattr(pf.urllib.request, "urlopen", no_network)

    pf.main(["--only", "DET,SF"])
    out = capsys.readouterr().out
    assert "Title: Detroit Lions\n" in out and "Title: San Francisco 49ers\n" in out
    assert "Nothing was written" in out
