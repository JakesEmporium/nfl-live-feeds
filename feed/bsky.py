"""Small reader for Bluesky's public API (no login). Used by the weekly tier job."""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("BSKY_PUBLIC_API", "https://public.api.bsky.app/xrpc/")


def get(method: str, **params) -> dict:
    """Call one public API method; retries twice on network errors, then raises."""
    url = API + method + "?" + urllib.parse.urlencode(params, doseq=True)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def profiles(actors: list[str]) -> list[dict]:
    """Profiles for up to any number of DIDs or handles, 25 per request."""
    found = []
    for i in range(0, len(actors), 25):
        found += get("app.bsky.actor.getProfiles", actors=actors[i:i + 25])["profiles"]
    return found


def recent_posts(did: str, since: str, cap: int = 600) -> list[dict]:
    """An account's own posts and replies newer than `since` (ISO date), newest first.

    Reposts of other people's posts are skipped.
    """
    posts, cursor = [], None
    while len(posts) < cap:
        params = {"actor": did, "limit": 100, "filter": "posts_with_replies"}
        if cursor:
            params["cursor"] = cursor
        page = get("app.bsky.feed.getAuthorFeed", **params)
        for item in page.get("feed", []):
            post = item["post"]
            if "reason" in item or post["author"]["did"] != did:
                continue  # a repost
            if post["record"].get("createdAt", "") < since:
                return posts
            posts.append(post["record"])
        cursor = page.get("cursor")
        if not cursor:
            break
        time.sleep(0.1)
    return posts


def follows(did: str) -> list[str]:
    """DIDs of everyone an account follows."""
    dids, cursor = [], None
    while True:
        params = {"actor": did, "limit": 100}
        if cursor:
            params["cursor"] = cursor
        page = get("app.bsky.graph.getFollows", **params)
        dids += [f["did"] for f in page.get("follows", [])]
        cursor = page.get("cursor")
        if not cursor:
            return dids


def starter_pack_members(did: str) -> list[str]:
    """DIDs of everyone in the starter packs an account has made."""
    members = []
    packs = get("app.bsky.graph.getActorStarterPacks", actor=did, limit=50)
    for pack in packs.get("starterPacks", []):
        full = get("app.bsky.graph.getStarterPack", starterPack=pack["uri"])["starterPack"]
        list_uri = full.get("list", {}).get("uri")
        cursor = None
        while list_uri:
            params = {"list": list_uri, "limit": 100}
            if cursor:
                params["cursor"] = cursor
            page = get("app.bsky.graph.getList", **params)
            members += [item["subject"]["did"] for item in page.get("items", [])]
            cursor = page.get("cursor")
            if not cursor:
                break
    return members
