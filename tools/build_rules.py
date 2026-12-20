"""Build the generated rules files for all 32 NFL teams.

    .venv/bin/pip install wordfreq        # development only; the Pi doesn't need it
    .venv/bin/python tools/build_rules.py

Reads ESPN's public team and roster data and rules/players.toml (hand-set player words),
and writes:

    rules/rosters.toml             every team's roster today (all 32 teams)
    rules/teams/<CODE>.toml        team words for every team not in HAND_TEAMS
    rules/players.generated.toml   player words for players not in rules/players.toml
    rules/name_calls.csv           every generated name call and why, for review

The judgments (README, "NFL decisions") are made here, so re-running it after a trade or a
new season gives the same kind of answers:

- Team names: clean names 4 ("Steelers"); team names that are everyday words 1 alone and
  5 with their city ("Detroit Lions"). City alone 1, except Los Angeles and New York,
  which two teams share.
- Hashtags: #<Name> (5 if the name is clean, 1 if not), #<City><Name> 5, and slogans.
- Players: full name 5 (rules/shared.toml). Last names 3 only if they mean only that player
  (rare in everyday English, and no other player or coach has it); otherwise nothing.
  No first names: NFL rosters are three times the NBA's, so first names collide.
  "Rare" is measured with wordfreq, with a few overrides below where the number is wrong.
- Head coaches: full name 5, last name judged like a player's. Stadiums: 1 (concerts,
  college games and other events share them).
"""

import csv
import json
import re
import sys
import tomllib
import unicodedata
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path

try:
    from wordfreq import zipf_frequency
except ImportError:
    sys.exit("wordfreq is needed to build the rules: .venv/bin/pip install wordfreq")

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "rules"
sys.path.insert(0, str(ROOT))
from feed.games import ESPN, ESPN_CODES, TEAM_TIMEZONES, roster_players  # noqa: E402

# Team files set by hand instead of generated. Empty to start: every team, the Lions
# included, gets a generated draft. Add "DET" here once the owner takes the Lions' file over.
HAND_TEAMS: set[str] = set()

# Zipf scale: about 1 = once per billion words, 3 = once per million, 5 = once per 10,000.
UNIQUE_BELOW = 2.5        # a last name rarer than this means the player (3 points)

# Where the number gets it wrong. 3 = means the player, 0 = too common elsewhere.
LAST_NAME_CALLS: dict[str, int] = {
    # Lions stars the frequency test misses (first pass, 2026-12-20; to tune later)
    "goff": 3,        # 2.97, just over the cutoff; the only Goff in the NFL
    "gibbs": 3,       # 3.65; the only Gibbs in the NFL
    "st. brown": 3,   # read as a common phrase; only Amon-Ra St. Brown
}

# Per team, Claude's calls (to review; README, "NFL decisions").
#   city: 1 point each (none for Los Angeles / New York, which two teams share)
#   names: team names and short forms: 4 if clean, 2 if likely, 1 if an everyday word
#   full: city + everyday name phrases, 5
#   tags: slogan hashtags, with points (5 only when the tag means the team)
#   stadium: current stadium name(s), 1 point (shared with concerts and other events)
TEAMS = {
    "ARI": dict(city=["arizona"], names={"cardinals": 1, "cards": 1}, full=["arizona cardinals"],
                tags={"#birdcityfootball": 5, "#redsea": 1}, stadium=["state farm stadium"]),
    "ATL": dict(city=["atlanta"], names={"falcons": 1}, full=["atlanta falcons"],
                tags={"#dirtybirds": 5, "#riseup": 1}, stadium=["mercedes-benz stadium"]),
    "BAL": dict(city=["baltimore"], names={"ravens": 1}, full=["baltimore ravens"],
                tags={"#ravensflock": 5}, stadium=["m&t bank stadium"]),
    "BUF": dict(city=["buffalo"], names={"bills": 1}, full=["buffalo bills"],
                tags={"#billsmafia": 5, "#gobills": 5}, stadium=["highmark stadium"]),
    "CAR": dict(city=["carolina", "charlotte"], names={"panthers": 1}, full=["carolina panthers"],
                tags={"#keeppounding": 5}, stadium=["bank of america stadium"]),
    "CHI": dict(city=["chicago"], names={"bears": 1}, full=["chicago bears"],
                tags={"#dabears": 5, "#beardown": 5}, stadium=["soldier field"]),
    "CIN": dict(city=["cincinnati", "cincy"], names={"bengals": 4}, full=[],
                tags={"#whodey": 5, "#rulethejungle": 5}, stadium=["paycor stadium"]),
    "CLE": dict(city=["cleveland"], names={"browns": 1}, full=["cleveland browns"],
                tags={"#dawgpound": 5}, stadium=["huntington bank field"]),
    "DAL": dict(city=["dallas"], names={"cowboys": 1}, full=["dallas cowboys"],
                tags={"#dallascowboys": 5, "#cowboysnation": 5}, stadium=["at&t stadium"]),
    "DEN": dict(city=["denver"], names={"broncos": 1}, full=["denver broncos"],
                tags={"#broncoscountry": 5}, stadium=["empower field at mile high", "mile high"]),
    "DET": dict(city=["detroit"], names={"lions": 1}, full=["detroit lions"],
                tags={"#onepride": 5}, stadium=["ford field"]),
    "GB": dict(city=["green bay"], names={"packers": 4, "pack": 0}, full=[],
               tags={"#gopackgo": 5}, stadium=["lambeau field", "lambeau"]),
    "HOU": dict(city=["houston"], names={"texans": 1}, full=["houston texans"],
                tags={"#wearetexans": 5, "#htownmade": 1}, stadium=["nrg stadium"]),
    "IND": dict(city=["indianapolis", "indy"], names={"colts": 1}, full=["indianapolis colts"],
                tags={"#fortheshoe": 5}, stadium=["lucas oil stadium"]),
    "JAX": dict(city=["jacksonville"], names={"jaguars": 1, "jags": 2},
                full=["jacksonville jaguars"], tags={"#duuuval": 5, "#duval": 1},
                stadium=["everbank stadium"]),
    "KC": dict(city=["kansas city"], names={"chiefs": 1}, full=["kansas city chiefs", "kc chiefs"],
               tags={"#chiefskingdom": 5}, stadium=["arrowhead", "geha field at arrowhead stadium"]),
    "LV": dict(city=["las vegas"], names={"raiders": 4}, full=[],
               tags={"#raidernation": 5}, stadium=["allegiant stadium"]),
    "LAC": dict(city=[], names={"chargers": 4, "bolts": 1},
                full=["la chargers", "los angeles chargers"], tags={"#boltup": 5},
                stadium=["sofi stadium"]),
    "LAR": dict(city=[], names={"rams": 1}, full=["la rams", "los angeles rams"],
                tags={"#ramshouse": 5}, stadium=["sofi stadium"]),
    "MIA": dict(city=["miami"], names={"dolphins": 1, "phins": 2, "fins": 1},
                full=["miami dolphins"], tags={"#finsup": 5, "#phinsup": 5},
                stadium=["hard rock stadium"]),
    "MIN": dict(city=["minnesota"], names={"vikings": 1, "vikes": 2}, full=["minnesota vikings"],
                tags={"#skol": 1}, stadium=["u.s. bank stadium", "us bank stadium"]),
    "NE": dict(city=["new england"], names={"patriots": 1, "pats": 2},
               full=["new england patriots"], tags={"#foreverne": 5},
               stadium=["gillette stadium"]),
    "NO": dict(city=["new orleans", "nola"], names={"saints": 1}, full=["new orleans saints"],
               tags={"#whodat": 5}, stadium=["caesars superdome", "superdome"]),
    "NYG": dict(city=[], names={"giants": 1}, full=["new york giants", "ny giants"],
                tags={"#togetherblue": 5}, stadium=["metlife stadium"]),
    "NYJ": dict(city=[], names={"jets": 1}, full=["new york jets", "ny jets"],
                tags={"#takeflight": 1, "#jetsnation": 5}, stadium=["metlife stadium"]),
    "PHI": dict(city=["philadelphia", "philly"], names={"eagles": 1, "birds": 0},
                full=["philadelphia eagles", "philly eagles"],
                tags={"#flyeaglesfly": 5, "#goeagles": 5}, stadium=["lincoln financial field"]),
    "PIT": dict(city=["pittsburgh"], names={"steelers": 4}, full=[],
                tags={"#herewego": 1, "#steelernation": 5}, stadium=["acrisure stadium"]),
    "SF": dict(city=["san francisco"], names={"49ers": 4, "niners": 4}, full=[],
               tags={"#fttb": 5, "#niners": 5}, stadium=["levi's stadium"]),
    "SEA": dict(city=["seattle"], names={"seahawks": 4, "hawks": 0}, full=[],
                tags={"#gohawks": 1, "#12s": 5}, stadium=["lumen field"]),
    "TB": dict(city=["tampa bay", "tampa"], names={"buccaneers": 4, "bucs": 2},
               full=["tampa bay bucs"], tags={"#gobucs": 5}, stadium=["raymond james stadium"]),
    "TEN": dict(city=["tennessee", "nashville"], names={"titans": 1}, full=["tennessee titans"],
                tags={"#titanup": 5}, stadium=["nissan stadium"]),
    "WSH": dict(city=["washington"], names={"commanders": 4}, full=[],
                tags={"#httc": 5, "#raiseheartsandhands": 5}, stadium=["northwest stadium"]),
}

SUFFIX = re.compile(r"\s+(ii|iii|iv|v|jr\.?|sr\.?)$", re.IGNORECASE)


def plain(text: str) -> str:
    """Lowercase, accents removed (the same as feed/scoring.py does to posts)."""
    text = unicodedata.normalize("NFKD", text.replace("\u2019", "'"))
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def zipf(word: str) -> float:
    return zipf_frequency(word, "en")


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def fetch_teams() -> dict:
    """{code: {id, name, location, nick, players, coaches}} from ESPN."""
    out = {}
    for entry in get(f"{ESPN}/teams")["sports"][0]["leagues"][0]["teams"]:
        team = entry["team"]
        code = ESPN_CODES.get(team["abbreviation"], team["abbreviation"])
        roster = get(f"{ESPN}/teams/{team['id']}/roster")
        out[code] = {
            "id": int(team["id"]),
            "name": team["displayName"],
            "location": team["location"],
            "nick": team["name"],
            "players": roster_players(roster),
            "coaches": [f"{c['firstName']} {c['lastName']}" for c in roster.get("coach", [])],
        }
    if set(out) != set(TEAMS) or set(out) != set(TEAM_TIMEZONES):
        sys.exit(f"expected the 32 NFL teams from ESPN, got {sorted(out)}")
    return out


def split_name(full: str) -> tuple[str, str]:
    """('first', 'last') in plain lowercase, without II / Jr."""
    first, _, last = SUFFIX.sub("", plain(full)).partition(" ")
    return first, last


def judge_last(last: str, shared: bool) -> tuple[int, str]:
    if last in LAST_NAME_CALLS:
        return LAST_NAME_CALLS[last], "override"
    if shared:
        return 0, "shared with another player or coach"
    letters = last.replace(".", "").replace("'", "").replace("-", "")
    if len(letters) <= 3:
        return 0, "too short"
    z = zipf(last)
    return (3, f"rare ({z:.2f})") if z < UNIQUE_BELOW else (0, f"common ({z:.2f})")


def toml_list(items) -> str:
    return "[" + ", ".join(json.dumps(i, ensure_ascii=False) for i in items) + "]"


def words_block(words: dict[str, int]) -> list[str]:
    """TOML lines `5 = [...]` etc. for {phrase: points}; 0-point words are left out."""
    lines = []
    for points in (5, 4, 3, 2, 1):
        group = sorted(p for p, pts in words.items() if pts == points)
        if group:
            lines.append(f"{points} = {toml_list(group)}")
    return lines


def main() -> None:
    teams = fetch_teams()
    hand_players = tomllib.loads((RULES / "players.toml").read_text())
    today = date.today().isoformat()
    header = f"# GENERATED by tools/build_rules.py on {today}. Don't edit by hand: change the\n" \
             "# calls in the script and run it again.\n"

    # Rosters for all 32 teams.
    lines = [header, f'as_of = "{today}"', ""]
    for code in sorted(teams):
        lines += [f"[{code}]", f"players = {toml_list(teams[code]['players'])}", ""]
    (RULES / "rosters.toml").write_text("\n".join(lines))

    # Which last names more than one person in the league has.
    people = [(code, p) for code, t in teams.items() for p in t["players"]]
    coaches = [(code, c) for code, t in teams.items() for c in t["coaches"]]
    lasts = Counter(split_name(p)[1] for _, p in people + coaches)

    calls = []  # rows for name_calls.csv

    # Player words for everyone not set by hand. A player listed twice (traded mid-week in
    # ESPN's data) is written once.
    lines = [header, "# Keyed by player; the full name (5) is added automatically.", ""]
    seen = set()
    for code, player in sorted(people, key=lambda x: x[1]):
        if player in hand_players or player in seen:
            continue
        seen.add(player)
        last = split_name(player)[1]
        pts, why = judge_last(last, lasts[last] > 1)
        calls.append((code, player, "last name", last, pts, why))
        if pts:
            lines += [f"[{json.dumps(player, ensure_ascii=False)}]", *words_block({last: pts}), ""]
    (RULES / "players.generated.toml").write_text("\n".join(lines))

    # Team words.
    (RULES / "teams").mkdir(exist_ok=True)
    for code, info in sorted(TEAMS.items()):
        if code in HAND_TEAMS:
            continue
        team = teams[code]
        words: dict[str, int] = {}

        def add(phrase, pts, kind, why=""):
            phrase = plain(phrase)
            words[phrase] = max(pts, words.get(phrase, 0))
            calls.append((code, team["name"], kind, phrase, pts, why))

        for city in info["city"]:
            add(city, 1, "city")
        for name, pts in info["names"].items():
            kind = {4: "clean", 2: "likely", 1: "everyday word", 0: "too common, left out"}[pts]
            add(name, pts, "team name", kind)
            if pts:
                add("#" + name.replace(" ", ""), 5 if pts == 4 else pts, "hashtag")
        for full in info["full"]:
            add(full, 5, "city and team name")
        add("#" + plain(team["location"] + team["nick"]).replace(" ", "").replace(".", ""),
            5, "hashtag")
        for tag, pts in info["tags"].items():
            add(tag, pts, "slogan hashtag")
        for stadium in info["stadium"]:
            add(stadium, 1, "stadium", "shared with concerts and other events")
        for coach in team["coaches"]:
            name = SUFFIX.sub("", coach)
            add(name, 5, "head coach full name")
            last = split_name(coach)[1]
            pts, why = judge_last(last, lasts[last] > 1)
            add(last, pts, "head coach last name", why)

        out = [header, f'code = "{code}"', f'name = {json.dumps(team["name"])}',
               f"espn_id = {team['id']}", "", "[words]", *words_block(words), ""]
        (RULES / "teams" / f"{code}.toml").write_text("\n".join(out))

    with open(RULES / "name_calls.csv", "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["team", "who", "kind", "phrase", "points", "why"])
        writer.writerows(sorted(calls))

    print(f"wrote rosters for {len(teams)} teams, {len(TEAMS) - len(HAND_TEAMS)} team files, "
          f"{len(calls)} name calls")


if __name__ == "__main__":
    main()
