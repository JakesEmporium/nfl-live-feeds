# nfl-live-feeds

Bluesky custom feeds (a "feed generator") for NFL chatter, one per team: posts about the
team from fans, writers and the team itself, opening up on game days to the whole
conversation, opposing fans included. All 32 teams are scored from the start.

Status: **on hold** (2026-12-20); see "On hold" below. Previously: built, not live yet. The engine, the 32 teams' word lists, the
games job and the Pi units are done and tested; going live needs a public hostname of its
own (see "Hosting plan") and then the same steps as the NBA feeds' launch. Built now so
the feeds can run through the playoffs (Wild Card weekend is mid-January, the Super Bowl
in February).

This is the NBA feeds' engine ([nba-live-feeds](https://github.com/JakesEmporium/nba-live-feeds)),
copied and set up for football, in its own repo (owner's call, 2026-12-20: the NBA repo's
scope doesn't change). **Where this file is silent, the NBA README's decisions apply**, and
NFL decisions follow the NBA ones wherever they fit, so the two read the same way in
howardDB. This file records what is different and why.

## On hold (owner's call, 2026-12-20)

**Everything here is paused and kept for reference only.** How the NFL feeds are built,
and whether they live in this repo at all, will follow the decision on the planned single
**feeds** repo: one engine with every league's settings. Until then:

- The listener keeps running on the Pi (owner's call, 2026-12-20), with its games and
  tier timers, building up a database of NFL posts (`/var/lib/nfl-live-feeds/`) for the
  feeds repo to start from. It runs `main`'s build, so posts are saved by `main`'s rules;
  `tools/rescore.py` can rescore them under whatever rules come next. Nothing is published
  and the feed server isn't running. Watch the SD card's space: the NBA database grows
  about 1 GB a month.
- Two builds exist, both unmerged into anything live and kept as reference:
  - `main` (this branch): the first build, merged from the project thread. Lions 2 points,
    very rare first names 3, practice squads included, kickoff in the `tipoff` column, the
    `nfl-feeds` hostname chosen, with `deploy/tailscaled-nfl.service`.
  - `nfl-framework`: a second build from a separate session. Lions 1 point, no first
    names, no practice squad, a `kickoff` column, `deploy/setup_pi.sh`, and the Goff,
    Gibbs and St. Brown last-name overrides.
- Lessons from the first Sunday evening of listening (Lions at Vikings, 2026-12-20): rare
  first names pulled in non-English posts about other people ("Segun"), and some full
  names are common names ("Mike Brown", also the Bengals' owner). Worth carrying into the
  feeds repo's NFL rules.

Nothing below is current until the feeds-repo decision is made.

## How it fits together

```
                ┌──► NBA listener ──► NBA SQLite ◄── NBA feed server ◄── nba-feeds hostname
Jetstream ──────┤
(one stream)    └──► NFL listener ──► NFL SQLite ◄── NFL feed server ◄── nfl-feeds hostname
                                         │
                                         └──(howardDB ingest, read-only)──► bronze_bluesky
```

**One stream, two listeners.** Jetstream is a public broadcast: each listener opens its own
connection and gets the same posts. The NFL listener asks only for posts, as the NBA one
does, so a second connection is light for the Pi. Nothing is shared at run time: each
league has its own listener, database, feed server, settings and system user, so a
restart, crash or bad deploy on one side can't touch the other.

**Reconnecting by itself.** As in the NBA listener: when the stream drops, goes silent for
30 seconds, or is over a minute behind live and not catching up, the listener reconnects
from 2 minutes before the last point known to be good. Added after 2026-12-22, when both
listeners stalled while their services still looked fine.

### Sharing one Jetstream connection later

The owner's idea (2026-12-20): later, one shared service holds the Jetstream connection and
hands posts to each league. The listener is already split along that line, so nothing here
needs to change for it:

- **What the listener needs from the stream:** Jetstream's own message format, posts only
  (`wantedCollections=app.bsky.feed.post`), and resuming from a cursor (a timestamp in
  microseconds). Nothing else.
- **Where it connects:** the `JETSTREAM_URL` setting. A shared service that speaks
  Jetstream's protocol locally (for example `ws://127.0.0.1:6008/subscribe`) takes over by
  changing that one setting in each league's unit, with no code change.
- **The filtering:** all in `feed/listener.py`'s `handle_message` (one raw message in:
  language check, scoring for every team, tiers and windows, saving) and `feed/scoring.py`.
  It takes a message from anywhere, which is how the tests feed it.

Two connections cost the Pi little, so this is worth doing only with a third league or if
Jetstream starts limiting connections.

Everything else works as in the NBA feeds: the listener scores each post for all 32 teams
and saves the ones that match; the feed server answers Bluesky's `getFeedSkeleton` with
post links; a weekly job sorts accounts into tiers; a twice-daily job reads ESPN's games
and rosters; an optional model check labels posts with a small model on the mini PC.

## What's the same as the NBA feeds

Deliberately unchanged, so both leagues behave alike and howardDB reads them the same way:

- **The database layout**: the same tables and columns (`posts`, `post_teams`,
  `post_matches`, `accounts`, `account_tiers`, `tier_changes`, `games`, `game_windows`,
  `rosters`, `post_labels`, `score_changes`, `near_misses`, `state`). Kickoff is stored in
  the `tipoff` column, as named in the NBA layout.
- **The 5-point scale** (NBA README, "Scoring since 2026-12-19"): team and writer accounts
  always in; accounts with a tier need 3; everyone else needs 5. Weak, crowded and selling
  posts are held below 3.
- **Tiers** (writer, gameday, gametime, regular, team), their cutoffs and the weekly
  up-quickly, down-slowly rules.
- **Game windows**: gameday 8am to midnight local; gametime from 1 hour before kickoff for
  6 hours; the opponent's side only during gametime. Each team on its own clock.
- **Replies** need their thread's first post in the same team's feed.
- **Feed server**: the same three answers, read-only database, show more / show less taps
  kept for review, no reader data kept.
- **Titles and descriptions**: the plain team name ("Detroit Lions"); "Not affiliated with
  the NFL or the Lions."
- **Feed names** in the same style (full name where it fits in 15 characters, a common
  short form otherwise), checked in the tests never to match an NBA feed's name.
- **Account names never in the repo**: seeds, pins, team accounts and blocks live in the
  gitignored `accounts.local.toml`.
- **The model check**: the same labels and code, the prompt with football examples. Off
  until set up (`FEED_MODEL_URL`), and the feeds go by points unless `FEED_USE_LABELS=on`.

## What's different for the NFL

| What | NBA | NFL | Why |
|---|---|---|---|
| Teams | 30 | 32, codes as ESPN writes them (`WSH`, `LAR`, `JAX`) | No translation table to keep |
| Rosters | ~15 a team | ~80 a team: active, injured reserve and practice squad (2,595 players) | Fans talk about injured and practice-squad players too |
| Team names | 4 clean, 1 everyday | 4 clean ("Packers"), **2 shared** ("Lions", "Eagles"), 1 everyday or another big team's ("Bills", "Giants", "Panthers") | Most NFL names are animals or words other sports use; see below |
| First names | 1 if uncommon and unique | **3 if very rare and unique** ("Saquon", "Ja'Marr", "Jahmyr"), 1 if uncommon | NFL fans use first names far more; the scale already says "distinctive last or first name" |
| Last names in other languages | Called one by one | Automatic: common in Spanish, French, German, Portuguese, Italian or Dutch means 1 | 2,600 players is too many to call by hand |
| Names with dots | Aliases by hand | "A.J. Brown" also matches "AJ Brown", automatically | Fans rarely type the dots |
| Shared full names | 4, by hand | 11: two NFL players with one name (Justin Jefferson), or an NBA player's | A shared name gives both teams 3, not 5 |
| Game words | Basketball | Football (touchdown, sack, red zone, SNF...) plus the same plain words (win, fans, season) | |
| Gametime window | 1h before tipoff, 6h | 1h before kickoff, 6h | A game runs about 3 1/4 hours; the same length covers it and the reaction |
| Season types | Regular, play-in, playoffs | Regular, playoffs (Super Bowl included); not preseason or the Pro Bowl | |
| Games job | 6am and noon Eastern | 6:30am and 12:30pm | Not at the same moment as the NBA job |
| Tier job | Sundays 4am | **Tuesdays** 4am | After Monday Night Football closes the week, and not the NBA's morning |
| Hand-set team | Pistons | None yet: all 32 generated | The owner can set any team by hand later (`HAND_TEAMS`) |
| Nickname registry | Basketball Reference | None yet | Pro Football Reference isn't reachable from the build machine; see Open items |
| Port | 3000 | 3001 | Both servers run on the Pi |
| Old-database check | Refuses pre-step-4b files | Removed | No old NFL databases exist |

### Team names

Claude's calls (2026-12-20), in `tools/build_rules.py`. Two of the NBA's levels plus one
new one in between, all on the 5-point scale:

| Points | Meaning | Names |
|---|---|---|
| 4 | Almost always the team | Packers, Steelers, Seahawks, Bengals, Buccaneers, 49ers, Niners, Phins, "Bills Mafia", "Da Bears" |
| 2 | Mostly the team on Bluesky, but shared | Lions, Bears, Eagles, Falcons, Ravens, Cowboys, Broncos, Colts, Jaguars, Jags, Chiefs, Raiders, Rams, Dolphins, Vikings, Vikes, Saints, Jets, Titans, Bucs, G-Men, Gang Green |
| 1 | An everyday word or another big team's name | Bills, Browns, Chargers, Bolts, Commanders, Texans, Cardinals, Cards, Patriots, Pats, Giants (baseball), Panthers (hockey), Hawks (NBA), Big Blue, Pack, Birds, Fins |

City + name is 5 ("Detroit Lions", "Buffalo Bills", "NY Giants"), as are team hashtags
(`#DetroitLions`, `#OnePride`, `#GoPackGo`, `#BillsMafia`...). `#<Name>` is 5 for a clean
name and 3 for a shared one (`#Lions`). City alone 1, except LA and New York, which two
teams share. Head coaches' full names 5; stadiums 1.

What this means in practice: "Lions win" (2 + 1) is in from an account with a Lions tier and
out from a stranger; "Detroit Lions win" or "Goff to St. Brown" is in from anyone; "the
lions at the zoo" is out (2).

### Rebuilding the word lists

After trades, signings and practice-squad moves (weekly in season; the games job already
moves a traded player's words the same day, but a new player scores only on his full name
until the generator runs):

```sh
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python tools/build_rules.py
git diff rules/
```

It prints any new full name two players share; add it to `shared_full_names` in
`rules/shared.toml` and run it again. `rules/name_calls.csv` lists every call and why.

## howardDB integration

As the NBA feeds (NBA README, "howardDB integration"), with topic **`nfl_feed`** beside
`nba_feed` in the same `bluesky` domain:

| Feed table | Raw files | Bronze model |
|---|---|---|
| posts | `domain=bluesky/source=nfl_feed/dataset=posts` | `bronze_bluesky.brz_nfl_feed__posts` |
| post_matches | `…/dataset=post_matches` | `brz_nfl_feed__post_matches` |
| post_teams | `…/dataset=post_teams` | `brz_nfl_feed__post_teams` |
| accounts, weekly snapshot | `…/dataset=accounts/fetched_at=…` | `brz_nfl_feed__accounts` |
| tier_changes | `…/dataset=tier_changes` | `brz_nfl_feed__tier_changes` |

The same columns as the NBA tables, so one ingest script can read both databases with a
different path and topic. Things to keep in mind there:

- **Team codes overlap between leagues** (`DET` is the Lions here and the Pistons there).
  Within a topic they're unique; anything joining both leagues needs the league (the
  topic) in the key.
- **One post can be in both databases**: "Pistons and Lions both win" is saved by each
  listener, with the same `uri`. Not a duplicate within a topic; a gold model counting
  posts across leagues should count distinct `uri`s.
- **One account can have tiers in both** (a Detroit writer covering both teams), stored
  by the same DID in each database.
- Not copied, as in the NBA feeds: `state`, and the ESPN games and rosters (howardDB
  fetches ESPN itself, into an `nfl` domain when it has one).

## Code

The layout is the NBA feeds' (NBA README, "Layout"), less the NBA-only parts:

```
feed/       listener, scoring, db, tiers, games (NFL), server (NFL feed names), checker,
            labels (NFL prompt), feedback, schema.sql
rules/      shared.toml (football game words), teams/<CODE>.toml (all generated),
            players.toml (hand-set, empty), players.generated.toml, rosters.toml,
            nicknames.csv (empty), name_calls.csv
tools/      build_rules.py (NFL), publish_feeds.py, rescore.py, label_report.py,
            near_misses.py, pii_scan.sh
tests/      the NBA tests, rewritten with football posts
guides/     nfl-live-feeds-map.html: the visual map, in Lions colours
deploy/     nfl-feed-* systemd units for the Pi, and tailscaled-nfl.service (nfl-feeds)
```

The model server's unit and setup stay in the NBA repo: both leagues' checkers ask the
same Ollama on the mini PC.

### Running it

As in the NBA README ("Running it"), from this repo:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m feed.listener        # saves to data/feed.sqlite
.venv/bin/python -m feed.games           # games and rosters
cp accounts.local.example.toml accounts.local.toml && .venv/bin/python -m feed.tiers
cp feed.env.example feed.env && .venv/bin/python -m feed.server   # port 3001
```

A page of the Lions feed, from the Pi:

```sh
curl 'http://127.0.0.1:3001/xrpc/app.bsky.feed.getFeedSkeleton?limit=5&feed=at://<DID>/app.bsky.feed.generator/detroit-lions'
```

Tests (development machines only): `.venv/bin/pip install -r requirements-dev.txt`, then
`.venv/bin/python -m pytest`. Scoring a post for all 32 teams takes about 0.03 ms.

## Hosting plan

The same Pi as the NBA feeds, side by side:

| What | NBA | NFL |
|---|---|---|
| Code and venv | `/opt/nba-live-feeds` | `/opt/nfl-live-feeds` |
| Settings | `/etc/nba-live-feeds/` | `/etc/nfl-live-feeds/` |
| Database and feedback | `/var/lib/nba-live-feeds/` | `/var/lib/nfl-live-feeds/` |
| System user | `nbafeed` | `nflfeed` |
| Units | `nba-feed-*` | `nfl-feed-*` |
| Feed server port | 3000 | 3001 |

The NBA listener needs about 2% of one Pi core and 50 MB; the NFL one should be about the
same (more phrases, the same stream). Disk: the NBA database grows about 1 GB a month; the
NFL one likely less outside game days. Check the card's space after the first week.

### The public hostname (decide before going live)

**The NFL server needs its own public hostname.** Bluesky finds a feed server through
`did:web:<hostname>`, and atproto allows only a bare hostname there: no path, no port
(checked 2026-12-20, [atproto DID spec](https://atproto.com/specs/did)). Funnel serves
one machine name per Tailscale node, on ports 443, 8443 or 10000 only. So the NBA's
`nba-feeds.<tailnet>.ts.net` can't also serve the NFL feeds without putting a router in
front of the NBA server. Options:

1. **A second Tailscale node on the Pi** (chosen, 2026-12-20, named `nfl-feeds`): a second
   `tailscaled` in userspace mode with its own state folder, joining the tailnet as its own
   device and funneling to port 3001. No change to the NBA setup, and no cost: the free
   plan includes Funnel and many more devices than this uses.
2. A small router in front of both servers on the NBA hostname, sending each request by
   feed name. One hostname, but NBA traffic would pass through NFL code, against keeping
   the two apart.
3. A custom domain with a tunnel (for example Cloudflare's). Needs a domain; NBA decided
   against one (2026-12-19).

Setting up `nfl-feeds` (not yet tried; `deploy/tailscaled-nfl.service` is the second node):

```sh
sudo install -m 644 /opt/nfl-live-feeds/deploy/tailscaled-nfl.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now tailscaled-nfl.service
NFL_TS="tailscale --socket=/run/tailscale-nfl/tailscaled.sock"
sudo $NFL_TS up --hostname=nfl-feeds      # prints a sign-in link: sign in as for the Pi
sudo $NFL_TS funnel --bg 3001             # may print a link to allow Funnel for this device
sudo $NFL_TS funnel status
```

In the Tailscale admin page it shows as a second machine, `nfl-feeds`. Check from outside
(the phone, Tailscale off): `https://nfl-feeds.<tailnet>.ts.net/.well-known/did.json`, once
the feed server runs. The Pi's own `tailscale` commands keep working on `nba-feeds` as before.

### First-time setup on the Pi

```sh
sudo useradd --system --no-create-home --home-dir /var/lib/nfl-live-feeds --shell /usr/sbin/nologin nflfeed
sudo mkdir /opt/nfl-live-feeds && sudo chown "$USER": /opt/nfl-live-feeds
git clone https://github.com/JakesEmporium/nfl-live-feeds.git /opt/nfl-live-feeds
python3 -m venv /opt/nfl-live-feeds/.venv
/opt/nfl-live-feeds/.venv/bin/pip install -r /opt/nfl-live-feeds/requirements.txt
sudo install -d -o root -g nflfeed -m 750 /etc/nfl-live-feeds
sudo install -m 644 /opt/nfl-live-feeds/deploy/nfl-feed-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start nfl-feed-games.service      # first games and rosters
sudo systemctl enable --now nfl-feed-listener.service nfl-feed-games.timer nfl-feed-tiers.timer
```

The listener can run for days before going live: the tier job learns from saved posts,
so the first published feeds already have tiers. Updating, checking on it and re-scoring
work as in the NBA README with `nfl` in place of `nba`.

### Going live

1. **Hostname**: set up `nfl-feeds` (above), so
   `https://nfl-feeds.<tailnet>.ts.net/.well-known/did.json` answers from outside.
2. **Feed server**: `sudoedit /etc/nfl-live-feeds/feed.env` with `FEED_HOSTNAME` (the NFL
   hostname, `nfl-feeds.<tailnet>.ts.net`), `FEED_PUBLISHER_DID` (the same account as the NBA feeds), `FEED_PORT=3001`;
   `chgrp nflfeed`, `chmod 640`; `sudo systemctl enable --now nfl-feed-server.service`.
3. **Publish from the desktop**, with an app password in `.env` as for the NBA feeds:

   ```sh
   .venv/bin/python tools/publish_feeds.py                     # dry run: read all 32
   .venv/bin/python tools/publish_feeds.py --only DET --apply  # Lions first; check it in the app
   .venv/bin/python tools/publish_feeds.py --apply             # then the rest
   ```

   The script only writes the 32 NFL feed names, and stops if a record already points at
   another server (such as the NBA one); `--move` allows that after this server moves
   hostname. Then revoke the app password.

**The feed names are permanent** once published (the end of each feed's link). Review
`FEED_NAMES` in `feed/server.py` before step 3.

## Open items

- **The public hostname**: `nfl-feeds` chosen; set it up (above).
- **Feed names**: review before publishing (`feed/server.py`).
- **The Lions by hand**: the NBA feeds' Pistons words are the owner's; the Lions are
  generated like every team. Add `DET` to `HAND_TEAMS` in `tools/build_rules.py` and
  edit `rules/teams/DET.toml` and `rules/players.toml` to take them over.
- **Shared full names**: Justin Jefferson is one of two on rosters, so he scores 3, not 5,
  with "Vikings" or a game word needed. A way to tell the star from the practice-squad
  player would need a change to the engine, in both repos.
- **Nicknames** ("Megatron"-style): none yet. Pro Football Reference isn't reachable from
  where the rules are built; a list could be made by hand or once by the owner.
- **The model check**: the prompt has football examples but isn't tested on NFL posts.
  Leave `FEED_USE_LABELS=off` until the NBA trial (2026-12-20 to 28) picks a model, then
  test the same way.
- **Team accounts and seeds** for the tier job, per team, in `accounts.local.toml` on the Pi.
- **The personal-info check's secret**: `GITLEAKS_LOCAL_CONFIG` must be added to this
  repo's Actions secrets (the same contents as the NBA repo's), or CI runs the generic
  rules only.
- **Offseason**: from February to September only the draft, free agency and camp.
  Windows close with the season; tiers keep quiet accounts for 90 days, so the tier lists
  thin out by summer. Revisit before preseason.
- **Merging the engines later**: the two repos share most of their code. Once both settle,
  one engine with a league setting (the NBA README's original idea) would mean fixing
  things once. Not before the NBA trial ends.

## Personal-info check

The same as the NBA feeds (NBA README, "Personal-info check"): a pre-commit hook and the
`pii-scan` GitHub Action run gitleaks with `.gitleaks.toml` plus the gitignored
`.gitleaks.local.toml`, rebuilt in CI from the `GITLEAKS_LOCAL_CONFIG` repository secret.

```sh
pre-commit install
cp .gitleaks.local.example.toml .gitleaks.local.toml   # then put your real values in it
tools/pii_scan.sh --all                                 # should end with "no leaks found"
```

## Never commit

- The Bluesky app password (or any `.env` file)
- `feed.env` (the feed server's hostname and the owner's DID)
- The SQLite database
- `.gitleaks.local.toml`
- `accounts.local.toml`, or any real account handle in any file
