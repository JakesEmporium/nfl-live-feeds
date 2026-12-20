# To do

For the owner, in order. Details are in the README.

## Review (this branch, `nfl-framework`)

- [ ] Read "NFL decisions (proposed, for review)" in the README and accept or change each.
- [ ] Settle the 32 feed names (they're part of each feed's link; can't change after publishing).
- [ ] Skim `rules/teams/*.toml`, the Lions' first. Anything to move between 1, 2, 4 and 5?
- [ ] Optional: hand-picked player nicknames in `rules/players.toml`.
- [ ] Merge `nfl-framework` into `main`.

## Repo setup (once)

- [ ] Add the repository secret `GITLEAKS_LOCAL_CONFIG` (Settings > Secrets and variables >
      Actions): the whole `.gitleaks.local.toml`, as for the NBA repo. Until then the
      `pii-scan` Action fails on every push.
- [ ] In your clone: `pre-commit install`, copy `.gitleaks.local.example.toml` to
      `.gitleaks.local.toml` with your real values, then `tools/pii_scan.sh --all`.

## Hosting

- [ ] Choose how the NFL feeds get their own public hostname (README, "Hosting"):
      a second Tailscale name on the Pi (proposed), one server for both, or another machine.

## Pi

- [ ] First-time setup (README, "On the Pi"): the `nflfeed` user, `/opt`, `/etc` and the
      units. Start the listener and the timers.
- [ ] Optional: `/etc/nfl-live-feeds/accounts.local.toml` for team accounts, pins and blocks
      (copy `accounts.local.example.toml`).
- [ ] Let the listener run through a Sunday; check `journalctl -u nfl-feed-listener`.
- [ ] `feed.env` with the NFL hostname and port 3001; start `nfl-feed-server`; Funnel.

## Going live

- [ ] Dry run of `tools/publish_feeds.py`, then `--only DET --apply`, check it in the app,
      then `--apply` for all 32. Revoke the app password after.
- [ ] Aim: before wild card weekend (early January).

## After launch

- [ ] Model check for the NFL after the NBA trial's review (2026-12-29): set
      `FEED_MODEL_URL`, enable `nfl-feed-checker`, and watch how far behind it falls.
- [ ] Copy over any scoring changes the NBA feeds get after their trial.
- [ ] After the first Sunday or two: is the 6-hour gametime window right? Which teams'
      everyday names (Lions, Bears, Giants…) let in too much or too little?
