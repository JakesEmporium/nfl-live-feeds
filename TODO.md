# To do

Owner's to-do list. Not part of the feed's design (that's README.md).

**On hold (2026-12-20):** everything below waits for the decision on the single feeds
repo (README, "On hold").

## Now

- [ ] Let the listener keep collecting; check the Pi's free space now and then (`df -h /var/lib`).
- [ ] Decide the single feeds repo; then decide which of this repo's two builds (`main`,
      `nfl-framework`) it starts from, or neither.

## Before going live

- [ ] Set up the second Tailscale node `nfl-feeds` on the Pi (README, "The public hostname").
- [ ] Review the feed names in `feed/server.py` (permanent once published).
- [ ] Add the `GITLEAKS_LOCAL_CONFIG` secret to this repo (same contents as the NBA repo's).
- [ ] Clone on the desktop and run `pre-commit install`.
- [ ] Pi setup (README, "First-time setup on the Pi"); let the listener run a few days first.
- [ ] Seeds and team accounts per team in `/etc/nfl-live-feeds/accounts.local.toml`.
- [ ] Publish (README, "Going live"): the Lions first, then the rest. Revoke the app password after.

## Later

- [ ] Take over the Lions' words by hand, as with the Pistons (README, Open items).
- [ ] Re-run `tools/build_rules.py` weekly in season for practice-squad and roster moves.
- [ ] Test the model check on NFL posts after the NBA trial picks a model.
- [ ] Revisit before the 2027 preseason (offseason tiers, new rosters).
