"""The model check: labels saved posts with a small model on the mini PC (feed/labels.py).

Runs on the Pi next to the listener. Every couple of seconds it takes the newest posts that
have no label yet, asks the model, and saves the labels in `post_labels`. Whether the feeds
use them is the feed server's switch (FEED_USE_LABELS). If the model can't be reached,
posts stay unlabelled and the feeds go by points; the checker keeps trying.

Posts from a team's own accounts and writers are always in, so they aren't checked.

Run it with: python -m feed.checker
Settings: FEED_MODEL_URL and FEED_MODEL in feed.env (see feed.env.example).
"""

import os
import signal
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from feed import db, labels, scoring
from feed.server import SETTINGS_FILE, read_settings_file

DEFAULT_MODEL = "qwen3.5:4b"
AT_ONCE = 2               # posts asked about at the same time
# Only new posts (owner's call, 2026-12-20). An hour lets it catch up after a busy stretch or a
# restart; anything older without a label stays on its points.
LOOK_BACK = timedelta(hours=1)
IDLE_SECONDS = 2
RETRY_SECONDS = 30        # after the model couldn't be reached
MAX_TRIES = 3             # bad answers before a post is left to its points
REPORT_EVERY = 900        # seconds between log lines


class Checker:
    def __init__(self, conn, url: str, model: str, rules=scoring.RULES, ask=labels.ask):
        self.conn, self.url, self.model, self.rules, self.ask = conn, url, model, rules, ask
        self.names = {code: team["name"] for code, team in rules.teams.items()}
        self.tries: Counter = Counter()     # (uri, team) -> bad answers so far
        self.done: Counter = Counter()      # label -> how many since the last log line

    def step(self, now: datetime) -> int:
        """Label the newest few posts. Returns how many were tried; 0 means all caught up."""
        since = (now - LOOK_BACK).isoformat()
        given_up = {key for key, tries in self.tries.items() if tries >= MAX_TRIES}
        rows = db.unlabelled(self.conn, since, self.rules.threshold, AT_ONCE + len(given_up))
        rows = [r for r in rows if (r["uri"], r["team"]) not in given_up][:AT_ONCE]
        if not rows:
            return 0
        rosters = db.load_rosters(self.conn) or {}
        games = db.games_near(self.conn, since)
        questions = []
        for row in rows:
            team = row["team"]
            text = (row["text"] or "") + ("\n" + row["extra_text"] if row["extra_text"] else "")
            questions.append(labels.question(
                self.names[team], rosters.get(team, {}).get("players", []),
                labels.game_status(team, row["seen_at"], games, self.names), text))
        with ThreadPoolExecutor(AT_ONCE) as pool:
            jobs = [pool.submit(self.ask, self.url, self.model, q) for q in questions]
        unavailable = None
        for row, job in zip(rows, jobs):
            try:
                answer = job.result()
            except labels.BadAnswer:
                self.tries[row["uri"], row["team"]] += 1
                continue
            except labels.ModelUnavailable as e:
                unavailable = e     # still save the other answer first
                continue
            db.save_label(self.conn, row["uri"], row["team"], answer["label"], answer["who"],
                          self.model, labels.PROMPT_VERSION, datetime.now(timezone.utc).isoformat())
            self.done[answer["label"]] += 1
        if unavailable:
            raise unavailable
        return len(rows)

    def run(self) -> None:
        last_report, down = time.monotonic(), False
        while True:
            try:
                wait = 0 if self.step(datetime.now(timezone.utc)) else IDLE_SECONDS
                if down and wait == 0:
                    print("The model is answering again.", flush=True)
                    down = False
            except labels.ModelUnavailable as e:
                if not down:    # say it once, not every 30 seconds
                    print(f"Can't reach the model, feeds go by points: {e}", flush=True)
                down, wait = True, RETRY_SECONDS
            if time.monotonic() - last_report >= REPORT_EVERY:
                counts = ", ".join(f"{label} {n}" for label, n in self.done.most_common()) or "none"
                print(f"Labelled in the last {REPORT_EVERY // 60} minutes: {counts}", flush=True)
                self.done.clear()
                last_report = time.monotonic()
            time.sleep(wait)


def main() -> None:
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    values = read_settings_file(SETTINGS_FILE)
    values.update({k: v for k, v in os.environ.items() if k.startswith("FEED_")})
    url = values.get("FEED_MODEL_URL", "")
    if not url.startswith(("http://", "https://")):
        sys.exit("Can't start: FEED_MODEL_URL must be set to the model server, e.g. http://MINI_PC:11434")
    conn = db.connect(Path(values.get("FEED_DB", str(db.DEFAULT_DB))))
    model = values.get("FEED_MODEL", DEFAULT_MODEL)
    print(f"Checking posts with {model}", flush=True)
    try:
        Checker(conn, url, model).run()
    except KeyboardInterrupt:
        pass
    finally:
        conn.close()


if __name__ == "__main__":
    main()
