"""The feed server (step 5): answers Bluesky's requests for the team feeds.

Bluesky's app asks this server for a feed and gets back a list of post links (a
"skeleton"); the app fetches the posts themselves. The server only reads the database
the listener fills, through `db.team_feed`.

Three requests, all GET:

- `/.well-known/did.json`: who this server is (`did:web:<hostname>`) and where to reach it.
- `/xrpc/app.bsky.feed.describeFeedGenerator`: the feeds it offers (the published ones).
- `/xrpc/app.bsky.feed.getFeedSkeleton?feed=...&limit=...&cursor=...`: one page of a feed.

And one POST: `/xrpc/app.bsky.feed.sendInteractions`, readers' "Show more / Show less like
this" taps, kept in a separate feedback database for the owner's review (feed/feedback.py).

It listens on 127.0.0.1 only; Tailscale Funnel passes public requests to it (step 7).
It doesn't read the viewer's login token, so it knows and stores nothing about readers.

Run it with: python -m feed.server
Settings come from feed.env (see feed.env.example) or the environment.
"""

import json
import os
import re
import signal
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from feed import db, feedback, scoring

SETTINGS_FILE = Path(os.environ.get("FEED_SETTINGS", "feed.env"))

DEFAULT_LIMIT = 30
MAX_LIMIT = 100
MAX_BODY = 64 * 1024        # bytes; a sendInteractions call is far smaller
MAX_INTERACTIONS = 100

# Each team's feed name: the last part of its feed link, set by hand so a long name can
# be shortened without touching anything else. The same style as the NBA feeds: the full
# team name where it fits in 15 characters (a limit Bluesky's app may enforce), a common
# short form otherwise. They sit on the same account as the NBA feeds, so none may match an
# NBA feed's name (NBA_FEED_NAMES; tests check it), or publishing would overwrite it.
FEED_NAMES = {
    "ARI": "az-cardinals",
    "ATL": "atlanta-falcons",
    "BAL": "bmore-ravens",
    "BUF": "buffalo-bills",
    "CAR": "clt-panthers",
    "CHI": "chicago-bears",
    "CIN": "cincy-bengals",
    "CLE": "cle-browns",
    "DAL": "dallas-cowboys",
    "DEN": "denver-broncos",
    "DET": "detroit-lions",
    "GB": "gb-packers",
    "HOU": "houston-texans",
    "IND": "indy-colts",
    "JAX": "jax-jaguars",
    "KC": "kc-chiefs",
    "LAC": "la-chargers",
    "LAR": "la-rams",
    "LV": "lv-raiders",
    "MIA": "miami-dolphins",
    "MIN": "mn-vikings",
    "NE": "ne-patriots",
    "NO": "nola-saints",
    "NYG": "ny-giants",
    "NYJ": "ny-jets",
    "PHI": "philly-eagles",
    "PIT": "pgh-steelers",
    "SEA": "sea-seahawks",
    "SF": "sf-49ers",
    "TB": "tb-buccaneers",
    "TEN": "tn-titans",
    "WSH": "dc-commanders",
}
# The NBA feeds' names (nba-live-feeds, feed/server.py), published on the same account.
NBA_FEED_NAMES = frozenset({
    "atlanta-hawks", "brooklyn-nets", "boston-celtics", "clt-hornets", "chicago-bulls",
    "cleveland-cavs", "dallas-mavs", "denver-nuggets", "detroit-pistons", "gs-warriors",
    "houston-rockets", "indiana-pacers", "la-clippers", "la-lakers", "memphis-grizz",
    "miami-heat", "milwaukee-bucks", "mn-timberwolves", "nola-pelicans", "new-york-knicks",
    "okc-thunder", "orlando-magic", "philly-sixers", "phoenix-suns", "pdx-blazers",
    "sac-kings", "sa-spurs", "toronto-raptors", "utah-jazz", "dc-wizards",
})
TEAMS_BY_FEED = {name: team for team, name in FEED_NAMES.items()}

FEED_COLLECTION = "app.bsky.feed.generator"
DID_PATTERN = re.compile(r"did:(plc|web):[a-zA-Z0-9._:%-]+")
HOSTNAME_PATTERN = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


class SettingsError(ValueError):
    """A missing or malformed setting; the message says which."""


@dataclass
class Settings:
    hostname: str            # public name, e.g. PI_HOST.example.ts.net; never change it once published
    publisher: str           # the owner's account DID (did:plc:...)
    db_path: Path = db.DEFAULT_DB
    feedback_path: Path = feedback.DEFAULT_FEEDBACK_DB
    port: int = 3001
    published: tuple[str, ...] = tuple(FEED_NAMES)   # team codes listed by describeFeedGenerator
    threshold: int = scoring.THRESHOLD
    open_threshold: int = scoring.RULES.open_threshold  # for accounts without a tier
    use_labels: bool = False   # go by the model's labels where a post has one (feed/checker.py)

    @property
    def service_did(self) -> str:
        return f"did:web:{self.hostname}"

    def feed_uri(self, team: str) -> str:
        return f"at://{self.publisher}/{FEED_COLLECTION}/{FEED_NAMES[team]}"


def read_settings_file(path: Path) -> dict[str, str]:
    """KEY=value lines; blank lines and # comments skipped. The same format systemd reads."""
    values = {}
    if not path.exists():
        return values
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise SettingsError(f"{path} line {number}: expected KEY=value")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_settings(path: Path = SETTINGS_FILE, environ=os.environ) -> Settings:
    """Settings from the file, with environment variables taking precedence."""
    values = read_settings_file(path)
    values.update({k: v for k, v in environ.items() if k.startswith("FEED_")})

    hostname = values.get("FEED_HOSTNAME", "").lower()
    if not HOSTNAME_PATTERN.fullmatch(hostname):
        raise SettingsError("FEED_HOSTNAME must be set to the server's public hostname")
    publisher = values.get("FEED_PUBLISHER_DID", "")
    if not DID_PATTERN.fullmatch(publisher):
        raise SettingsError("FEED_PUBLISHER_DID must be set to your account's DID (did:plc:...)")
    try:
        port = int(values.get("FEED_PORT", "3001"))
    except ValueError:
        raise SettingsError("FEED_PORT must be a number") from None

    published_text = values.get("FEED_PUBLISHED", "all").strip()
    if published_text.lower() == "all":
        published = tuple(FEED_NAMES)
    else:
        published = tuple(code.strip().upper() for code in published_text.split(",") if code.strip())
        unknown = [code for code in published if code not in FEED_NAMES]
        if unknown:
            raise SettingsError(f"FEED_PUBLISHED has unknown team codes: {', '.join(unknown)}")

    use_labels = values.get("FEED_USE_LABELS", "off").strip().lower()
    if use_labels not in ("on", "off"):
        raise SettingsError("FEED_USE_LABELS must be on or off")

    return Settings(hostname=hostname, publisher=publisher,
                    db_path=Path(values.get("FEED_DB", str(db.DEFAULT_DB))),
                    feedback_path=Path(values.get("FEED_FEEDBACK_DB",
                                                  str(feedback.DEFAULT_FEEDBACK_DB))),
                    port=port, published=published, use_labels=use_labels == "on")


# --- Answers (plain functions, so tests don't need a running server) -----------------

class RequestError(Exception):
    """An answer of 400 with an XRPC error name, e.g. UnknownFeed."""

    def __init__(self, error: str, message: str):
        super().__init__(message)
        self.error = error
        self.message = message


def did_document(settings: Settings) -> dict:
    return {
        "@context": ["https://www.w3.org/ns/did/v1"],
        "id": settings.service_did,
        "service": [{
            "id": "#bsky_fg",
            "type": "BskyFeedGenerator",
            "serviceEndpoint": f"https://{settings.hostname}",
        }],
    }


def describe(settings: Settings) -> dict:
    return {"did": settings.service_did,
            "feeds": [{"uri": settings.feed_uri(team)} for team in settings.published]}


def team_for(settings: Settings, feed: str) -> str:
    """The team code for a feed link: at://<publisher>/app.bsky.feed.generator/<name>.

    Any team's feed is answered, published or not (so a feed can be tried before its
    record exists); only describeFeedGenerator is limited to the published ones.
    """
    prefix = f"at://{settings.publisher}/{FEED_COLLECTION}/"
    if not feed.startswith(prefix) or feed[len(prefix):] not in TEAMS_BY_FEED:
        raise RequestError("UnknownFeed", "Unknown feed")
    return TEAMS_BY_FEED[feed[len(prefix):]]


def make_cursor(uri: str, seen_at: str) -> str:
    """The last post on a page, as text: "<seen_at>|<uri>"."""
    return f"{seen_at}|{uri}"


def read_cursor(cursor: str) -> tuple[str, str]:
    """Back to (uri, seen_at), the form db.team_feed's `before` takes."""
    seen_at, sep, uri = cursor.partition("|")
    if not sep or not seen_at or not uri.startswith("at://"):
        raise RequestError("BadCursor", "Malformed cursor")
    return uri, seen_at


def read_limit(text: str | None) -> int:
    if text is None:
        return DEFAULT_LIMIT
    if not text.isdigit() or not 1 <= int(text) <= MAX_LIMIT:
        raise RequestError("InvalidRequest", f"limit must be 1 to {MAX_LIMIT}")
    return int(text)


def feed_skeleton(conn: sqlite3.Connection, settings: Settings, query: dict[str, list[str]]) -> dict:
    """One page of a feed, newest first, with a cursor for the next page if it's full."""
    feed = query.get("feed", [None])[0]
    if not feed:
        raise RequestError("InvalidRequest", "feed is required")
    team = team_for(settings, feed)
    limit = read_limit(query.get("limit", [None])[0])
    cursor = query.get("cursor", [None])[0]
    before = read_cursor(cursor) if cursor else None

    rows = db.team_feed(conn, team, threshold=settings.threshold, limit=limit, before=before,
                        open_threshold=settings.open_threshold, use_labels=settings.use_labels)
    # feedContext comes back with a reader's tap, saying which team's feed it was in.
    answer = {"feed": [{"post": uri, "feedContext": team} for uri, _ in rows]}
    if len(rows) == limit:
        answer["cursor"] = make_cursor(*rows[-1])
    return answer


def interactions(conn: sqlite3.Connection, body: bytes, received_at: str) -> dict:
    """Keep the more/less taps from a sendInteractions body. Answers {} (Bluesky's reply)."""
    try:
        items = json.loads(body).get("interactions", [])
    except (ValueError, AttributeError):
        raise RequestError("InvalidRequest", "Expected JSON with interactions") from None
    if not isinstance(items, list) or len(items) > MAX_INTERACTIONS:
        raise RequestError("InvalidRequest", f"interactions must be a list of at most {MAX_INTERACTIONS}")
    feedback.save(conn, items, FEED_NAMES, received_at)
    return {}


# --- HTTP ----------------------------------------------------------------------------

def make_handler(settings: Settings):
    class Handler(BaseHTTPRequestHandler):
        server_version = "nfl-live-feeds"
        sys_version = ""

        def do_GET(self):
            # Headers, including the viewer's Authorization token, are never read.
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            try:
                if url.path == "/.well-known/did.json":
                    self.send_json(200, did_document(settings))
                elif url.path == "/xrpc/app.bsky.feed.describeFeedGenerator":
                    self.send_json(200, describe(settings))
                elif url.path == "/xrpc/app.bsky.feed.getFeedSkeleton":
                    conn = db.connect_readonly(settings.db_path)
                    try:
                        self.send_json(200, feed_skeleton(conn, settings, query))
                    finally:
                        conn.close()
                else:
                    self.send_json(404, {"error": "NotFound", "message": "Not found"})
            except RequestError as e:
                self.send_json(400, {"error": e.error, "message": e.message})
            except Exception as e:  # keep serving; the detail goes to the log only
                self.log_error("error: %r", e)
                self.send_json(500, {"error": "InternalServerError",
                                     "message": "Internal server error"})

        def do_POST(self):
            # As with GET, the viewer's token isn't read: who tapped isn't kept.
            try:
                if urlsplit(self.path).path != "/xrpc/app.bsky.feed.sendInteractions":
                    self.send_json(404, {"error": "NotFound", "message": "Not found"})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= MAX_BODY:
                    raise RequestError("InvalidRequest", "Body missing or too large")
                body = self.rfile.read(length)
                conn = feedback.connect(settings.feedback_path)
                try:
                    received_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
                    self.send_json(200, interactions(conn, body, received_at))
                finally:
                    conn.close()
            except RequestError as e:
                self.send_json(400, {"error": e.error, "message": e.message})
            except Exception as e:
                self.log_error("error: %r", e)
                self.send_json(500, {"error": "InternalServerError",
                                     "message": "Internal server error"})

        def send_json(self, status: int, body: dict):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def make_server(settings: Settings, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, settings.port), make_handler(settings))


def main() -> None:
    # systemd stops services with SIGTERM; treat it like Ctrl+C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        settings = load_settings()
        db.connect_readonly(settings.db_path).close()
    except (SettingsError, FileNotFoundError) as e:
        sys.exit(f"Can't start: {e}")
    server = make_server(settings)
    print(f"Serving {len(settings.published)} feeds as {settings.service_did} "
          f"on http://127.0.0.1:{settings.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
