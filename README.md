# nfl-live-feeds

Bluesky custom feeds (a "feed generator") for NFL chatter, one per team: posts about the
team from fans, writers and the team itself, opening up on game days to the whole
conversation, opposing fans included.

It is a copy of [nba-live-feeds](https://github.com/JakesEmporium/nba-live-feeds), which has been live
since 2026-12-19, changed for football: 32 teams, ESPN's NFL data, NFL words and windows
sized for a Sunday. The engine is the same: the listener, the 5-point scale and its holds,
account tiers, near misses, the model check and the feed server.

Status: **draft framework, for review (2026-12-20).** Built by Claude on the branch
`nfl-framework` while the owner was away; nothing is running or published. Every choice
below marked *proposed* is Claude's and is for the owner to accept or change. The aim is to
go live before the playoffs (wild card weekend is in early January).

| Step | What | State |
|---|---|---|
| 1 | Code copied from nba-live-feeds and changed for the NFL; 138 tests pass | done (this branch) |
| 2 | Owner's review of the decisions below | **next** |
| 3 | Hosting: how the NFL feeds get their own public address ("Hosting") | owner's call |
| 4 | Pi setup, listener running a few days before publishing | after 3 |
| 5 | Publish all 32 | after 4 |

The step-by-step list for the owner is in `TODO.md`.

## How it fits together

```
Jetstream ──► listener ──► SQLite ◄── feed server ◄── Tailscale ◄── Bluesky app ◄── readers
              (matching)   (posts)      (skeleton)      Funnel       servers
                             ▲             │
                             │             └──► feedback.sqlite (show more / show less taps)
                          checker ◄──► mini PC (Ollama, shared with the NBA feeds)
```

The same pieces as the NBA feeds, run separately: their own database, their own system
user and services, and their own listener on the same Jetstream. See the NBA README for how
each piece works; this file covers what is different.

## NFL decisions (proposed, for review)

### 1. A separate repo, plain ESPN codes

*Proposed:* keep the NFL in its own repo, as the owner suggested, and copy changes between
the two by hand. Sharing one engine would save copying fixes, but the two would then have
to change together, and the NBA feeds are live and mid-trial. If the copying gets tiresome,
the shared parts (`feed/scoring.py`, `feed/db.py`, `feed/server.py`) could move into a
package both use; not worth it before both are running.

Team codes are ESPN's own (ARI, ATL, … LAR, LAC, LV, WSH), so `ESPN_CODES` in
`feed/games.py` is empty: no renaming needed, unlike the NBA's GS/NY/SA.

### 2. Team names and hashtags (generated, Lions included)

`tools/build_rules.py` writes every team file from one table (`TEAMS`), the Lions too
(`HAND_TEAMS` is empty). *Proposed:* treat all 32 as drafts until the owner has read them;
move the Lions to a hand-written file only if the owner wants to tune it like the Pistons.

| Points | What | Examples |
|---|---|---|
| 5 | City + team name, team hashtags, the head coach's full name | Detroit Lions, #OnePride, #BillsMafia, Dan Campbell |
| 4 | A team name that means only the team | Packers, Steelers, Bengals, 49ers, Niners, Seahawks, Raiders, Chargers, Buccaneers, Commanders |
| 3 | The head coach's last name, if it's rare | McVay, Sirianni, Vrabel |
| 2 | Short names that are likely but not sure | Jags, Phins, Vikes, Pats, Bucs |
| 1 | Everyday team names, cities, stadiums, generic hashtags | Lions, Bears, Bills, Giants, Detroit, Ford Field, #Lions |

Calls worth a look:

- **Most NFL names are everyday words** (Lions, Bears, Eagles, Giants, Jets, Bills, Chiefs,
  Saints, Cardinals…), so they are 1 and need a second signal, exactly as "Heat" or
  "Magic" do. "Lions win" alone is held as weak; "Detroit Lions win" or "Lions win,
  Jared Goff with 3 TDs" gets in.
- **The 10 distinctive names are 4**, one short of a stranger's 5: "Steelers" alone needs a
  tiered account, "Steelers win" gets in.
- **"#Lions", "#Bears" and the like are 1**, because they're used for the animals and for
  other sports' teams too; "#OnePride", "#DaBears" and "#DetroitLions" are 5.
- **LA and New York:** "LA Rams", "NY Jets" and the full names are 5; "Los Angeles" and
  "New York" alone count for nothing, and the two shared stadiums (SoFi, MetLife) are 1 for
  both teams.
- **"#Packers", "#Steelers", "#Seahawks", "#49ers"** and the other distinctive names'
  hashtags are 5.

### 3. Players: full names 5, rare last names 3, no first names

*Proposed:*

- **Full names: 5**, for everyone on the roster.
- **Last names: 3 if rare and on one team only** (judged by word frequency, at least 4
  letters), else nothing. 656 of 2,144 last names score 3 (Mahomes, Kelce, LaPorta); the
  rest (Williams, Brown, Hutchinson) count for nothing alone. Where the frequency test
  misses a star, `LAST_NAME_CALLS` in `tools/build_rules.py` overrides it: Goff, Gibbs and
  St. Brown are 3 (accepted 2026-12-20 as a first pass, to tune later).
- **No first names.** NFL rosters are about three times the NBA's, so first names collide
  everywhere.
- **No practice squad.** ESPN lists it, but it's another 500+ names rarely talked about.
  Injured reserve and suspended players stay in.
- **No nicknames yet.** The NBA feeds have `rules/players.toml` for hand-picked nicknames
  It's empty here; the owner can add any worth having.

Two players can share a name (two Justin Jeffersons, on the Browns and Vikings): both
teams get the 5, and the model check can sort it out.

### 4. Game windows: one game day a week

| Window | NBA | NFL (*proposed*) |
|---|---|---|
| gameday | 8am to midnight, team's local time | the same |
| gametime | 1 hour before tip-off, for 6 hours | 1 hour before kickoff, for 6 hours |

Kept the same as the NBA's: an NFL game runs about 3¼ hours, so 6 hours covers the
pregame hour, the game and about 1¾ hours of reaction after. A shorter window (5 hours)
would cut the post-game talk; worth checking against saved posts after a Sunday or two. Each team's own time zone is used (Arizona doesn't change clocks;
Indianapolis has its own zone name). Counted: regular season and playoffs. Skipped:
preseason and the Pro Bowl.

The model check's "Right now" line calls a game over 3½ hours after kickoff (the NBA's is
2¾ hours after tip-off).

### 5. Game words

`rules/shared.toml` has an NFL list (touchdown, TD, interception, pick six, sack, fumble,
field goal, red zone, 4th down, QB, inactives, depth chart, MNF/TNF/SNF, wild card, Super
Bowl…) plus the shared result words (win, lost, beat, fans, playoffs, coach, season). As
for the NBA, game words only add 1 to a team the post already has a point for:
"touchdown interception halftime" alone scores nothing.

### 6. Feed names and titles

Titles are the plain team name ("Detroit Lions", "San Francisco 49ers"). Feed names are
part of each feed's link and are at most 15 characters; *proposed* (city or short city +
team, the same idea as `detroit-pistons`):

```
ari-cardinals   atlanta-falcons  bal-ravens      buffalo-bills
car-panthers    chicago-bears    cincy-bengals   cle-browns
dallas-cowboys  denver-broncos   detroit-lions   gb-packers
houston-texans  indy-colts       jax-jaguars     kc-chiefs
la-chargers     la-rams          lv-raiders      miami-dolphins
mn-vikings      ne-patriots      nola-saints     ny-giants
ny-jets         philly-eagles    pit-steelers    sea-seahawks
sf-49ers        tb-buccaneers    ten-titans      wsh-commanders
```

Feed names can't change once published without breaking the link, so this is the one
list to settle before publishing.

The description is the NBA one with "kickoff": "Posts about the Lions from fans, writers
and the team, all in one place. On game days it opens up to the whole conversation,
opposing fans included, from an hour before kickoff. Not affiliated with the NFL or the
Lions."

### 7. Everything else copied as is

The 5-point scale (stranger 5, tiered account 3), the holds (weak, crowded, selling), links
stripped before scoring, replies needing their thread in the feed, account tiers (team,
writer, gameday, gametime, regular), near misses and the model check all work as they do
for the NBA on 2026-12-20. Changes made there later (after the 9-day trial, say) need
copying here.

The tier job runs **Tuesdays 4:30am Eastern** (*proposed*): after Monday night's game, so
each run sees a whole football week, and on a different day from the NBA's Sunday run.

The model's examples in `feed/labels.py` are NFL ones (a Bears campground, Campbell going
for it on 4th down, a "Bills 27 Dolphins 24" bot, a Cowboys jacket ad).

## Hosting (open: the owner's call)

**The problem.** A feed's public address is `did:web:<hostname>`, and Bluesky asks that
hostname for every feed under it. The Pi's one Funnel hostname (`nba-feeds.<tailnet>.ts.net`)
already points at the NBA server on port 3000. Funnel routes by hostname and path, not by
which feed is asked for, so a second server on port 3001 can't share it as is.

Options:

| Option | How | For | Against |
|---|---|---|---|
| **A. A second Tailscale name on the Pi** (*proposed*) | Run a second `tailscaled` on the Pi with its own state folder, in userspace mode, named `nfl-feeds`; Funnel its port 443 to 3001 | Repos and services stay fully separate; one Pi | A second Tailscale machine to look after; needs a try on the Pi first |
| B. One server for both | Teach the NBA server to answer for NFL feed names too, reading the NFL database | One hostname, no new Tailscale setup | Ties the repos together, which separate repos were meant to avoid |
| C. Another machine | Host the NFL on the mini PC (already on Tailscale) | Clean | The mini PC also runs the model; one more machine that must stay up |

The NFL server defaults to port 3001 so it can run next to the NBA one whichever option is
chosen. `FEED_HOSTNAME` in `feed.env` names whichever hostname it ends up on.

**Other shared things:**

- **The model.** The NBA trial uses the mini PC through 2026-12-28. *Proposed:* leave the
  NFL checker off (no `FEED_MODEL_URL`) until after the NBA review on 2026-12-29; then run
  both, and watch how far behind the checker falls (2-3 seconds a post, NFL prompts are
  longer because rosters are). A team's prompt lists only that team's players, so it's
  manageable.
- **The Pi.** A second listener should cost about what the first does (about 2% of one
  core, 50 MB). Football's Sunday afternoons are busier than any NBA night, so watch the
  database's growth for the first few weeks.

## Code

Python 3.13 and plain SQL, as for the NBA.

```
feed/        listener, scoring, database, games, tiers, feed server, checker, labels
rules/       shared.toml (thresholds, game words, holds), teams/*.toml, players.toml,
             rosters.toml and players.generated.toml (from tools/build_rules.py)
tools/       build_rules.py, publish_feeds.py, rescore.py, near_misses.py, label_report.py,
             pii_scan.sh
deploy/      systemd units: nfl-feed-{listener,server,checker}.service,
             nfl-feed-{games,tiers}.timer
tests/       138 tests: scoring with NFL posts, the listener, games and windows, tiers,
             the server, publishing, labels, rescoring
```

Running the tests (from the repo root):

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

Rebuilding the rules from ESPN (rosters change weekly; the listener also reads the daily
rosters from the database once the games job has run):

```sh
.venv/bin/python tools/build_rules.py
```

## On the Pi

The NBA layout with `nfl` in place of `nba`:

| What | Where |
|---|---|
| Code and venv | `/opt/nfl-live-feeds`, owned by your login |
| Settings (`feed.env`, `accounts.local.toml`) | `/etc/nfl-live-feeds/` (root, group `nflfeed`, 750; files 640) |
| Database and feedback | `/var/lib/nfl-live-feeds/` (owned by `nflfeed`) |
| Units | `/etc/systemd/system/nfl-feed-*` |

| Unit | Runs |
|---|---|
| `nfl-feed-listener.service` | always |
| `nfl-feed-server.service` | always, once hosting is settled; needs `feed.env` |
| `nfl-feed-checker.service` | once the model check is turned on |
| `nfl-feed-games.timer` | 6am and noon Eastern |
| `nfl-feed-tiers.timer` | Tuesdays 4:30am Eastern |

First-time setup (from your login on the Pi). `deploy/setup_pi.sh` runs the same steps and
can be typed from a phone: `git clone -b nfl-framework https://github.com/JakesEmporium/nfl-live-feeds ~/nfl`,
then `bash ~/nfl/deploy/setup_pi.sh`. By hand:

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

Starting the listener before the feeds are published is useful: the tier job learns from
saved posts, so a few days of posts (a Sunday at least) give it something to work with.

Checking on it:

```sh
systemctl status nfl-feed-listener.service
journalctl -u nfl-feed-listener -f
systemctl list-timers 'nfl-feed-*'
```

Publishing works as for the NBA (`tools/publish_feeds.py`: dry run, then `--only DET
--apply`, then `--apply`), with `FEED_HOSTNAME` set to the NFL hostname.

## Personal-info check

The same gitleaks setup as the NBA repo: `.gitleaks.toml` (committed, generic rules) and
`.gitleaks.local.toml` (gitignored, the owner's real values). The `pii-scan` GitHub Action
needs the repository secret `GITLEAKS_LOCAL_CONFIG` (the whole `.gitleaks.local.toml`, as
for the NBA repo) before it can pass.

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
