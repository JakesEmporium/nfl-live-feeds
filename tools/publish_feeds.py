"""Publish the team feeds: write one app.bsky.feed.generator record per team to the
owner's Bluesky account (step 7). That record is what makes a feed appear in the app.

Dry run by default: prints every record and changes nothing. Then:

    .venv/bin/python tools/publish_feeds.py                 # dry run, all published teams
    .venv/bin/python tools/publish_feeds.py --only DET       # dry run, one team
    .venv/bin/python tools/publish_feeds.py --only DET --apply
    .venv/bin/python tools/publish_feeds.py --apply         # all published teams
    .venv/bin/python tools/publish_feeds.py --remove DET --apply   # take one feed down

Re-running is safe: a record that exists is updated in place (titles, descriptions, the
server's hostname) and keeps its creation time, so saved and pinned feeds keep working.

Settings:
- feed.env (the same file as the feed server): FEED_HOSTNAME, FEED_PUBLISHER_DID,
  FEED_PUBLISHED.
- .env (gitignored, apply only): BSKY_HANDLE and BSKY_APP_PASSWORD, an app password made
  in Bluesky's settings (Privacy and security, App passwords), never the main password.
  BSKY_PDS if the account isn't hosted by Bluesky (default https://bsky.social).
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from feed import scoring, server  # noqa: E402

COLLECTION = server.FEED_COLLECTION
SECRETS_FILE = Path(os.environ.get("FEED_SECRETS", ".env"))
MAX_TITLE = 24          # Bluesky's limits for a feed record, in characters
MAX_DESCRIPTION = 300

# Titles are the plain team name ("Detroit Lions"), as the NBA feeds' are (owner's call,
# 2026-12-19); the longest, "Washington Commanders", is 21. Change a title here and re-run
# with --apply.
TITLES: dict[str, str] = {}

# "the Lions": the team's name without its city. All are the last word.
NICKNAMES: dict[str, str] = {}

DESCRIPTION = (
    "Posts about the {nickname} from fans, writers and the team, all in one place. "
    "On game nights it opens up to the whole conversation, opposing fans included, "
    "from an hour before kickoff.\n\n"
    "Not affiliated with the NFL or the {nickname}."
)


def title(team: str) -> str:
    return TITLES.get(team, scoring.RULES.teams[team]["name"])


def nickname(team: str) -> str:
    return NICKNAMES.get(team, scoring.RULES.teams[team]["name"].rsplit(" ", 1)[1])


def description(team: str) -> str:
    return DESCRIPTION.format(nickname=nickname(team))


def record(settings: server.Settings, team: str, created_at: str) -> dict:
    return {
        "$type": COLLECTION,
        "did": settings.service_did,
        "displayName": title(team),
        "description": description(team),
        # Adds "Show more / Show less like this" to each post's menu in the app; the taps
        # go to the feed server's sendInteractions, kept for review (feed/feedback.py).
        "acceptsInteractions": True,
        "createdAt": created_at,
    }


# --- Bluesky, signed in -----------------------------------------------------------

class Bluesky:
    """The few signed-in calls the script needs, with Python's built-in urllib."""

    def __init__(self, pds: str):
        self.pds = pds.rstrip("/") + "/xrpc/"
        self.token = None
        self.did = None

    def call(self, method: str, body: dict | None = None, params: str = "") -> dict | None:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.pds + method + params, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                text = response.read()
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            if e.code == 400 and "RecordNotFound" in detail:
                return None
            raise SystemExit(f"Bluesky said {e.code} to {method}: {detail}") from None

    def sign_in(self, handle: str, app_password: str) -> None:
        session = self.call("com.atproto.server.createSession",
                            {"identifier": handle, "password": app_password})
        self.token, self.did = session["accessJwt"], session["did"]

    def get_record(self, rkey: str) -> dict | None:
        found = self.call("com.atproto.repo.getRecord",
                          params=f"?repo={self.did}&collection={COLLECTION}&rkey={rkey}")
        return found["value"] if found else None

    def put_record(self, rkey: str, value: dict) -> None:
        self.call("com.atproto.repo.putRecord",
                  {"repo": self.did, "collection": COLLECTION, "rkey": rkey, "record": value})

    def delete_record(self, rkey: str) -> None:
        self.call("com.atproto.repo.deleteRecord",
                  {"repo": self.did, "collection": COLLECTION, "rkey": rkey})


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class OtherServerError(SystemExit):
    """A record with this feed name already points at another feed server."""


def publish(api: Bluesky, settings: server.Settings, teams: list[str], move: bool = False) -> None:
    for team in teams:
        rkey = server.FEED_NAMES[team]
        if rkey in server.NBA_FEED_NAMES:
            raise OtherServerError(f"{rkey} is an NBA feed's name; nothing written for {team}.")
        existing = api.get_record(rkey)
        # The NBA feeds live on the same account: never overwrite a record another server
        # answers for, unless this server is moving to a new hostname (--move).
        if existing and existing.get("did") != settings.service_did and not move:
            raise OtherServerError(
                f"{rkey} already points at {existing.get('did')}, not {settings.service_did}. "
                "If this server moved to a new hostname, run again with --move.")
        created_at = existing.get("createdAt", now()) if existing else now()
        api.put_record(rkey, record(settings, team, created_at))
        print(f"{'updated' if existing else 'published'} {team}: {title(team)}  ({rkey})")


def remove(api: Bluesky, teams: list[str]) -> None:
    for team in teams:
        api.delete_record(server.FEED_NAMES[team])
        print(f"removed {team} ({server.FEED_NAMES[team]})")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Publish the team feeds' records.")
    parser.add_argument("--only", help="team codes, e.g. DET or DET,MIA (default: FEED_PUBLISHED)")
    parser.add_argument("--remove", help="team codes to take down instead")
    parser.add_argument("--apply", action="store_true", help="really write to Bluesky")
    parser.add_argument("--move", action="store_true",
                        help="allow updating records that point at another hostname (after a move)")
    args = parser.parse_args(argv)

    try:
        settings = server.load_settings()
    except server.SettingsError as e:
        sys.exit(f"Can't run: {e}")

    def codes(text):
        teams = [c.strip().upper() for c in text.split(",") if c.strip()]
        unknown = [c for c in teams if c not in server.FEED_NAMES]
        if unknown:
            sys.exit(f"Unknown team codes: {', '.join(unknown)}")
        return teams

    teams = codes(args.remove or args.only or ",".join(settings.published))

    if not args.apply:
        verb = "remove" if args.remove else "publish"
        print(f"Dry run: would {verb} {len(teams)} feeds as {settings.publisher}, "
              f"served by {settings.service_did}.\n")
        for team in teams:
            print(f"--- {team}  at://{settings.publisher}/{COLLECTION}/{server.FEED_NAMES[team]}")
            if not args.remove:
                print(f"Title: {title(team)}\n{description(team)}\n")
        print("\nNothing was written. Add --apply to do it.")
        return

    secrets = server.read_settings_file(SECRETS_FILE)
    secrets.update({k: v for k, v in os.environ.items() if k.startswith("BSKY_")})
    if not secrets.get("BSKY_HANDLE") or not secrets.get("BSKY_APP_PASSWORD"):
        sys.exit(f"Put BSKY_HANDLE and BSKY_APP_PASSWORD in {SECRETS_FILE} first.")
    api = Bluesky(secrets.get("BSKY_PDS", "https://bsky.social"))
    api.sign_in(secrets["BSKY_HANDLE"], secrets["BSKY_APP_PASSWORD"])
    if api.did != settings.publisher:
        sys.exit("The account signed in isn't FEED_PUBLISHER_DID in feed.env; nothing written.")

    if args.remove:
        remove(api, teams)
    else:
        publish(api, settings, teams, move=args.move)
        print("\nFind them on your profile's Feeds tab.")


if __name__ == "__main__":
    main()
