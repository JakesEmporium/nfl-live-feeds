"""Tests for tools/rescore.py: comparing stored scores with re-scored ones. No network."""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import rescore  # noqa: E402
from feed import db, scoring  # noqa: E402


def test_compare_finds_leavers_and_joiners(tmp_path):
    conn = db.connect(tmp_path / "feed.sqlite")
    def save(rkey, text, team, old, via=None):
        uri = f"at://did:plc:fan/app.bsky.feed.post/{rkey}"
        conn.execute("INSERT INTO posts (uri, author_did, created_at, seen_at, text, is_reply, langs) "
                     "VALUES (?, 'did:plc:fan', '2026-12-19', '2026-12-19T12:00:00+00:00', ?, 0, 'en')",
                     (uri, text))
        conn.execute("INSERT INTO post_teams (uri, team, score, via_tier) VALUES (?, ?, ?, ?)",
                     (uri, team, old, via))
    save("engine", "Detroit, Ford Field, a touchdown", "DET", 3)   # only weak words
    save("win", "Detroit Lions win", "DET", 3)                     # still in, now 6
    save("names", "Jared Goff", "DET", 2)                            # now 5: joins
    save("writer", "lunch break", "DET", 0, via="writer")            # tiers aren't judged
    conn.commit()
    posts, tiered = rescore.load(conn, "2026-12-01")
    det = rescore.compare(posts, tiered, scoring.RULES, 3)["DET"]
    def keys(rows):
        return sorted(r[0].rsplit("/", 1)[1] for r in rows)
    assert keys(det["leave"]) == ["engine"]
    assert keys(det["join"]) == ["names"]
    assert keys(det["stay"]) == ["win"]
    assert keys(det["open"]) == ["names", "win"]


def test_apply_takes_old_posts_out_of_the_feed(tmp_path, monkeypatch):
    path = tmp_path / "feed.sqlite"
    conn = db.connect(path)
    now = datetime.now(timezone.utc).isoformat()
    for rkey, text, score, via in [("weak", "Detroit, Ford Field, a touchdown", 5, None),
                                   ("good", "#OnePride win", 3, None),
                                   ("writer", "lunch break", 0, "writer")]:
        uri = f"at://did:plc:fan/app.bsky.feed.post/{rkey}"
        conn.execute("INSERT INTO posts (uri, author_did, created_at, seen_at, text, is_reply, langs) "
                     "VALUES (?, 'did:plc:fan', ?, ?, ?, 0, 'en')", (uri, now, now, text))
        conn.execute("INSERT INTO post_teams (uri, team, score, via_tier, game_id) "
                     "VALUES (?, 'DET', ?, ?, 'g1')", (uri, score, via))
        conn.execute("INSERT INTO post_matches VALUES (?, 'DET', 'old phrase', 3)", (uri,))
    conn.commit()

    def in_feed():
        return {uri.rsplit("/", 1)[1] for uri, _ in db.team_feed(conn, "DET")}
    assert in_feed() == {"weak", "writer"}
    monkeypatch.setattr(db, "DEFAULT_DB", path)
    monkeypatch.setattr(sys, "argv", ["rescore.py"])
    rescore.main()
    assert in_feed() == {"weak", "writer"}                          # only looking
    monkeypatch.setattr(sys, "argv", ["rescore.py", "--apply"])
    rescore.main()
    assert in_feed() == {"good", "writer"}
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone() == (3,)   # nothing deleted
    assert conn.execute("SELECT COUNT(*) FROM post_teams WHERE game_id = 'g1'").fetchone() == (3,)
    assert not conn.execute("SELECT 1 FROM post_matches WHERE phrase = 'old phrase'").fetchall()
    # What wrongly got in can still be found, with the reason.
    assert conn.execute("SELECT team, old_score, old_matches FROM score_changes "
                        "WHERE uri LIKE '%/weak' AND new_score < old_score").fetchall() == [
        ("DET", 5, "old phrase 3")]
