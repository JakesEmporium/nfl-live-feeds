"""Tests for the listener's connection: it reconnects by itself when the stream drops,
goes silent or falls behind, and leaves no gap. Uses a real websocket server on this
computer in place of Jetstream.
"""

import threading
import time
from urllib.parse import parse_qs, urlparse

import pytest
from websockets.sync.server import serve

from feed import db, listener
from tests.test_db_listener import message, rows

SECOND = 1_000_000  # Jetstream counts in microseconds


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.sqlite")
    yield c
    c.close()


@pytest.fixture
def jetstream(monkeypatch):
    """Start a fake Jetstream. Each connection runs the next function in `script`; the
    cursors clients asked for are collected in `cursors`."""
    script, cursors = [], []

    def handler(websocket):
        query = parse_qs(urlparse(websocket.request.path).query)
        cursors.append(int(query["cursor"][0]) if "cursor" in query else None)
        script[len(cursors) - 1](websocket)

    server = serve(handler, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(listener, "JETSTREAM_URL",
                        f"ws://127.0.0.1:{server.socket.getsockname()[1]}/subscribe")
    yield script, cursors
    server.shutdown()


def stop_at(monkeypatch, rkey):
    """End run() the way Ctrl+C does, once the post with this key has been handled."""
    real = listener.handle_message

    def handle(conn, raw, live=None):
        result = real(conn, raw, live)
        if f'"{rkey}"' in raw:
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(listener, "handle_message", handle)


def now_us():
    return int(time.time() * SECOND)


def wait_for_client_to_leave(websocket):
    for _ in websocket:
        pass


def test_keeping_up():
    assert listener.keeping_up(lag=1, advanced=60, elapsed=60)          # live
    assert listener.keeping_up(lag=14_000, advanced=900, elapsed=60)    # catching up
    assert not listener.keeping_up(lag=1_900, advanced=8, elapsed=60)   # 2026-12-22's stall
    assert not listener.keeping_up(lag=300, advanced=60, elapsed=60)    # behind and staying there


def test_silent_stream_reconnects(conn, jetstream, monkeypatch):
    script, cursors = jetstream
    monkeypatch.setattr(listener, "SILENCE_SECONDS", 0.3)
    stop_at(monkeypatch, "second")
    start = now_us()

    def goes_silent(ws):
        ws.send(message("Packers win", rkey="first", time_us=start))
        wait_for_client_to_leave(ws)

    script += [goes_silent, lambda ws: ws.send(message("Packers win", rkey="second", time_us=now_us()))]
    with pytest.raises(KeyboardInterrupt):
        listener.run(conn)
    assert cursors == [None, start - listener.RESUME_REWIND_US]
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(2,)]


def test_slow_stream_reconnects_without_a_gap(conn, jetstream, monkeypatch):
    """Messages keep trickling in, ever later and with posts missing (2026-12-22)."""
    script, cursors = jetstream
    monkeypatch.setattr(listener, "CHECK_SECONDS", 0.3)
    stop_at(monkeypatch, "last")
    healthy = now_us() - 600 * SECOND
    db.set_state(conn, "cursor", str(healthy))

    def trickles(ws):
        ws.send(message("Packers win", rkey="a", time_us=healthy))
        for i in range(1, 100):  # "b" is never sent
            time.sleep(0.05)
            ws.send(message("nothing", rkey=f"x{i}", time_us=healthy + i * 1000))

    def recovers(ws):
        for rkey in ("a", "b", "last"):
            ws.send(message("Packers win", rkey=rkey, time_us=healthy + SECOND))

    script += [trickles, recovers]
    with pytest.raises(KeyboardInterrupt):
        listener.run(conn)
    assert cursors == [healthy - listener.RESUME_REWIND_US] * 2
    assert rows(conn, "SELECT COUNT(*) FROM posts") == [(3,)]  # a, b, last: each once


def test_catching_up_is_left_alone(conn, jetstream, monkeypatch):
    script, cursors = jetstream
    monkeypatch.setattr(listener, "CHECK_SECONDS", 0.1)
    stop_at(monkeypatch, "last")
    start = now_us() - 3600 * SECOND
    db.set_state(conn, "cursor", str(start))

    def replays(ws):
        for i in range(20):  # ten seconds of posts every 0.05 seconds
            ws.send(message("nothing", rkey=f"x{i}", time_us=start + i * 10 * SECOND))
            time.sleep(0.05)
        ws.send(message("Packers win", rkey="last", time_us=start + 200 * SECOND))

    script += [replays]
    with pytest.raises(KeyboardInterrupt):
        listener.run(conn)
    assert len(cursors) == 1
    assert int(db.get_state(conn, "cursor")) > start


def test_drop_while_catching_up_keeps_the_progress(conn, jetstream, monkeypatch):
    """Jetstream drops long replays now and then; starting over each time would never end."""
    script, cursors = jetstream
    stop_at(monkeypatch, "last")
    start = now_us() - 3600 * SECOND
    db.set_state(conn, "cursor", str(start))

    def drops(ws):
        ws.send(message("nothing", rkey="x", time_us=start))
        ws.send(message("nothing", rkey="y", time_us=start + 1800 * SECOND))

    script += [drops, lambda ws: ws.send(message("nothing", rkey="last", time_us=now_us()))]
    with pytest.raises(KeyboardInterrupt):
        listener.run(conn)
    assert cursors[1] == start + 1800 * SECOND - listener.RESUME_REWIND_US


@pytest.mark.parametrize("behind, saved", [(0, True), (600, False)])
def test_stopping_saves_the_cursor_unless_stalled(conn, jetstream, monkeypatch, behind, saved):
    script, _ = jetstream
    old = now_us() - 900 * SECOND
    db.set_state(conn, "cursor", str(old))
    seen = now_us() - behind * SECOND

    def sends(ws):
        ws.send(message("nothing", rkey="x", time_us=seen))
        time.sleep(0.05)
        ws.send(message("nothing", rkey="last", time_us=seen))

    script += [sends]
    stop_at(monkeypatch, "last")
    with pytest.raises(KeyboardInterrupt):
        listener.run(conn)
    assert db.get_state(conn, "cursor") == str(seen if saved else old)
