#!/usr/bin/env bash
# First-time Pi setup for the NFL feeds (README, "On the Pi"), as one script so it can be
# typed from a phone. From your normal login (it asks for sudo when needed):
#
#   git clone -b nfl-framework https://github.com/JakesEmporium/nfl-live-feeds ~/nfl
#   bash ~/nfl/deploy/setup_pi.sh
#
# As root (Tailscale SSH from a phone logs in as root), name your normal login, which then
# owns the code so `git pull` works without sudo, as for the NBA feeds:
#
#   bash ~/nfl/deploy/setup_pi.sh your-username
#
# Safe to run again: steps already done are skipped. Starts the listener and the timers,
# not the feed server (that waits for hosting).
set -euo pipefail

REPO=https://github.com/JakesEmporium/nfl-live-feeds.git
BRANCH=$(git -C "$(dirname "$0")" rev-parse --abbrev-ref HEAD 2>/dev/null || echo main)
CODE=/opt/nfl-live-feeds

OWNER=${1:-$(id -un)}
if [ "$OWNER" = root ]; then
  echo "Name your normal login: bash $0 your-username (it will own $CODE)." >&2
  exit 1
fi
id "$OWNER" >/dev/null 2>&1 || { echo "No user called $OWNER." >&2; exit 1; }
as_owner() { if [ "$(id -un)" = "$OWNER" ]; then "$@"; else sudo -u "$OWNER" -H "$@"; fi; }

id nflfeed >/dev/null 2>&1 || sudo useradd --system --no-create-home \
  --home-dir /var/lib/nfl-live-feeds --shell /usr/sbin/nologin nflfeed

if [ ! -d "$CODE/.git" ]; then
  sudo mkdir -p "$CODE"
  sudo chown "$OWNER": "$CODE"
  as_owner git clone -b "$BRANCH" "$REPO" "$CODE"
fi

[ -d "$CODE/.venv" ] || as_owner python3 -m venv "$CODE/.venv"
as_owner "$CODE/.venv/bin/pip" install -q -r "$CODE/requirements.txt"

sudo install -d -o root -g nflfeed -m 750 /etc/nfl-live-feeds
sudo install -m 644 "$CODE"/deploy/nfl-feed-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start nfl-feed-games.service
sudo systemctl enable --now nfl-feed-listener.service nfl-feed-games.timer nfl-feed-tiers.timer

echo
systemctl is-active nfl-feed-listener.service
echo "Done. The clone in $(dirname "$0")/.. can be deleted: rm -rf ~/nfl"
