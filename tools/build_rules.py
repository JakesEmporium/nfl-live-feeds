"""Build the generated rules files for the 32 NFL teams.

    .venv/bin/pip install wordfreq        # development only; the Pi doesn't need it
    .venv/bin/python tools/build_rules.py

Reads ESPN's public team and roster data, rules/nicknames.csv (nickname calls) and
rules/players.toml (hand-set player words), and writes:

    rules/rosters.toml             every team's roster today (all 32 teams, practice
                                   squads and injured reserve included)
    rules/teams/<CODE>.toml        team words for every team not in HAND_TEAMS
    rules/players.generated.toml   player words for players not in rules/players.toml
    rules/name_calls.csv           every generated name call and why, for review

The judgments follow the NBA feeds' (their README, "All-team matching" and "Scoring since
2026-12-19"), so re-running it after a trade or a new season gives the same kind of answers:

- Team names on the 5-point scale: 4 if clean ("Packers"), 2 if mostly the team but
  shared ("Lions"), 1 if an everyday word or another big team's name ("Bills", "Giants").
  City + team name 5 ("Detroit Lions"). City alone 1, except LA, Los Angeles and New York.
- Hashtags: #<Name> (5 if the name is clean, 3 if 2, else the name's points),
  #<City><Name> 5, and slogans.
- Players: full name 5 (set in rules/shared.toml). Last names 3 if they mean only that player, 1 if common;
  first names 1 if uncommon and no other current player has them, otherwise nothing.
  "Common" is measured with wordfreq (how often a word appears in everyday English),
  with a few overrides below where the number gets it wrong.
- Head coaches: full name 5, last name judged like a player's. Stadiums: 1 (shared with
  concerts, college games and other events).
"""

import csv
import json
import re
import sys
import tomllib
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

try:
    from wordfreq import zipf_frequency
except ImportError:
    sys.exit("wordfreq is needed to build the rules: .venv/bin/pip install wordfreq")

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "rules"
sys.path.insert(0, str(ROOT))
from feed.games import ESPN_CODES, roster_players  # noqa: E402
ESPN = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams"

HAND_TEAMS: set[str] = set()  # team files set by hand, left alone (none yet)

# Zipf scale: about 1 = once per billion words, 3 = once per million, 5 = once per 10,000.
UNIQUE_BELOW = 3.0        # a last name rarer than this means the player (3 points)
UNCOMMON_FIRST_BELOW = 3.0  # a first name rarer than this is worth 1
# A first name this rare means the player, as "Saquon", "Ja'Marr" and "Jahmyr" do: 3, like a
# rare last name (the 5-point scale's "distinctive last or first name"). New for the NFL:
# its fans use first names far more than the NBA generator allowed for.
RARE_FIRST_BELOW = 2.0
# Last names common in these languages are worth 1 ("vea" is Spanish, "stille" German).
# The NBA generator made these calls one by one; with 2,900 players it's done here.
OTHER_LANGUAGES = ("es", "fr", "de", "pt", "it", "nl")

# Where the number gets it wrong. Last names: 3 = means the player, 2 = mostly the player,
# 1 = common elsewhere (Claude's calls from the first build, 2026-12-20).
LAST_NAME_CALLS = {
    # Mostly the player, but shared or a word.
    "st. brown": 3, "burrow": 2, "chubb": 2, "doubs": 2, "metcalf": 2, "pacheco": 2,
    "kendricks": 2, "edmunds": 2, "hendrickson": 2, "lindstrom": 2, "dobbins": 2,
    "paye": 2, "sadiq": 2, "shaheed": 2, "fairbairn": 2, "kincaid": 2,
    # Everyday words.
    "wallow": 1, "pulley": 1, "pitts": 1, "waddle": 1, "batty": 1, "sills": 1, "wicks": 1,
    "meeks": 1, "dike": 1, "haggard": 1, "penning": 1, "schooler": 1, "woolen": 1,
    "givens": 1, "hardman": 1, "pinion": 1, "covey": 1, "bandy": 1, "levis": 1,
    # Places and schools.
    "fordham": 1, "bozeman": 1, "loveland": 1, "metz": 1, "tipton": 1,
    # Other well-known people, or other sports' players.
    "hamlin": 1, "bradbury": 1, "gifford": 1, "witherspoon": 1, "winfield": 1,
    "okada": 1, "goodrich": 1, "pinter": 1, "bergeron": 1, "bamba": 1, "kennard": 1,
    "suggs": 1, "reaves": 1, "stackhouse": 1, "stroman": 1, "bellinger": 1, "gaye": 1,
    "eze": 1, "matlock": 1, "barkley": 1, "woodson": 1, "boswell": 1,
    # Common surnames wordfreq rates just under the line.
    "mcmanus": 1, "mckee": 1, "jansen": 1, "lutz": 1, "mcclellan": 1, "valdez": 1,
    "bonner": 1, "ashby": 1, "tuttle": 1, "arroyo": 1, "aguilar": 1, "mccullough": 1,
    "pena": 1, "whelan": 1, "huber": 1, "felton": 1, "wylie": 1, "burch": 1,
    "wheatley": 1, "alford": 1, "fairchild": 1, "gilman": 1, "whitley": 1, "hutchins": 1,
    "o'toole": 1, "overton": 1, "rutledge": 1, "huntley": 1, "hickman": 1, "magee": 1,
    "broughton": 1, "briscoe": 1, "toure": 1, "whiteside": 1, "vinson": 1, "avila": 1,
    "womack": 1, "starks": 1, "lovett": 1, "smythe": 1, "hawes": 1, "shipley": 1,
    "adkins": 1, "childress": 1, "llewellyn": 1, "pittman": 1, "rourke": 1, "redman": 1,
    "coen": 1, "mccord": 1, "mcclain": 1, "coker": 1, "conklin": 1, "claiborne": 1,
    "steen": 1, "epps": 1, "sanborn": 1, "harrell": 1, "dodson": 1, "rucker": 1,
    "holcomb": 1, "haskins": 1, "forsythe": 1, "treadwell": 1, "mosby": 1, "mcmurray": 1,
    "musgrave": 1, "fiske": 1, "buckner": 1, "freeland": 1, "beebe": 1, "trask": 1,
    "schrader": 1, "bachman": 1, "kilgore": 1, "bynum": 1, "layne": 1, "rapp": 1,
    "hummel": 1, "hecht": 1, "elam": 1, "ridgeway": 1, "coogan": 1, "stover": 1,
    "cashman": 1, "hollins": 1, "toth": 1, "feeney": 1, "peebles": 1, "gadsden": 1,
    "newsome": 1, "richman": 1, "herron": 1, "woodard": 1, "bethune": 1, "turpin": 1,
    "christiansen": 1, "mingo": 1, "eason": 1, "tinsley": 1, "jobe": 1, "blankenship": 1,
    "dorsett": 1, "roush": 1, "lassiter": 1, "addington": 1, "fairweather": 1,
    "giddens": 1, "ingle": 1, "reeder": 1, "smoot": 1, "baugh": 1, "faulk": 1,
    "trigg": 1, "minter": 1, "scruggs": 1, "runyon": 1, "hargrave": 1, "kubiak": 1,
    "blount": 1, "jean-baptiste": 1, "gwyn": 1, "colson": 1, "kone": 1, "zavala": 1,
    "atwell": 1, "lenoir": 1, "clemons": 1, "goodson": 1, "tolbert": 1, "dabney": 1,
    "mustapha": 1, "ricard": 1, "wester": 1, "mcwilliams": 1, "ryland": 1, "halton": 1,
    "westover": 1, "shavers": 1, "svoboda": 1, "concepcion": 1,
}
# First names worth more than the rule gives: {first name: (player, points)}.
FIRST_NAME_CALLS = {"lamar": ("Lamar Jackson", 2), "amon-ra": ("Amon-Ra St. Brown", 3)}
# First names that are everyday words, slang or other famous people, so they score nothing.
FIRST_NAME_SKIP = {
    "juju", "quan", "ephesians", "princely", "bub", "uso", "chaz", "maxx", "moro", "arian",
    "osa", "jayson", "marist", "chau", "shaka", "christen", "dru", "irv", "aeneas", "taki",
    "jager", "deejay", "swayze", "tonka", "tress", "kolbe", "nephi", "jabari", "isiah",
    "deion", "coby", "colson", "keon", "nikola", "vinny", "gottlieb", "tez", "kiko",
}

# Coaches whose full name is also someone else well known (a football team's owner).
SHARED_COACH_NAMES: set[str] = set()

# Per team, Claude's calls (the NBA feeds' decisions 3, 4, 9, 13, carried over).
#   city: 1 point each (none for LA / New York, which two teams share)
#   names: team names and short forms, on the 5-point scale:
#          4 = clean, almost always the team ("Packers", "Steelers", "Niners")
#          2 = mostly the team on Bluesky, but shared with other sports or everyday use
#              ("Lions": also Penn State, the British & Irish Lions, the animal)
#          1 = an everyday word or another big team's name ("Bills", "Browns",
#              "Patriots", "Giants" (baseball), "Panthers" (hockey))
#   full: city + team name phrases, 5
#   tags: slogan hashtags, with points
#   stadium: current stadium name(s), 1 (concerts, college games and other events)
TEAMS = {
    "ARI": dict(city=["arizona"], names={"cardinals": 1, "cards": 1},
                full=["arizona cardinals", "az cardinals"], tags={"#birdcityfootball": 5},
                stadium=["state farm stadium"]),
    "ATL": dict(city=["atlanta"], names={"falcons": 2, "dirty birds": 2},
                full=["atlanta falcons"], tags={"#dirtybirds": 5, "#riseup": 1},
                stadium=["mercedes-benz stadium"]),
    "BAL": dict(city=["baltimore"], names={"ravens": 2}, full=["baltimore ravens"],
                tags={"#ravensflock": 5}, stadium=["m&t bank stadium"]),
    "BUF": dict(city=["buffalo"], names={"bills": 1, "bills mafia": 4},
                full=["buffalo bills"], tags={"#billsmafia": 5, "#gobills": 5},
                stadium=["highmark stadium"]),
    "CAR": dict(city=["carolina", "charlotte"], names={"panthers": 1},
                full=["carolina panthers"], tags={"#keeppounding": 5},
                stadium=["bank of america stadium"]),
    "CHI": dict(city=["chicago"], names={"bears": 2, "da bears": 4}, full=["chicago bears"],
                tags={"#dabears": 5, "#beardown": 1}, stadium=["soldier field"]),
    "CIN": dict(city=["cincinnati", "cincy"], names={"bengals": 4}, full=[],
                tags={"#ruleitall": 5, "#whodey": 5}, stadium=["paycor stadium"]),
    "CLE": dict(city=["cleveland"], names={"browns": 1, "dawg pound": 2},
                full=["cleveland browns"], tags={"#dawgpound": 3},
                stadium=["huntington bank field"]),
    "DAL": dict(city=["dallas"], names={"cowboys": 2}, full=["dallas cowboys"],
                tags={"#dallascowboys": 5, "#howboutdemcowboys": 5},
                stadium=["at&t stadium"]),
    "DEN": dict(city=["denver"], names={"broncos": 2}, full=["denver broncos"],
                tags={"#broncoscountry": 5}, stadium=["empower field"]),
    "DET": dict(city=["detroit"], names={"lions": 2}, full=["detroit lions"],
                tags={"#onepride": 5}, stadium=["ford field"]),
    "GB": dict(city=["green bay"], names={"packers": 4, "pack": 1}, full=[],
               tags={"#gopackgo": 5}, stadium=["lambeau field", "lambeau"]),
    "HOU": dict(city=["houston"], names={"texans": 1}, full=["houston texans"],
                tags={"#wearetexans": 5}, stadium=["nrg stadium"]),
    "IND": dict(city=["indianapolis", "indy"], names={"colts": 2},
                full=["indianapolis colts", "indy colts"], tags={"#forthshoe": 5, "#fortheshoe": 5},
                stadium=["lucas oil stadium"]),
    "JAX": dict(city=["jacksonville"], names={"jaguars": 2, "jags": 2},
                full=["jacksonville jaguars", "jax jaguars"], tags={"#duuuval": 5},
                stadium=["everbank stadium"]),
    "KC": dict(city=["kansas city"], names={"chiefs": 2}, full=["kansas city chiefs", "kc chiefs"],
               tags={"#chiefskingdom": 5}, stadium=["arrowhead", "geha field"]),
    "LAC": dict(city=[], names={"chargers": 1, "bolts": 1},
                full=["la chargers", "los angeles chargers"], tags={"#boltup": 5},
                stadium=["sofi stadium"]),
    "LAR": dict(city=[], names={"rams": 2}, full=["la rams", "los angeles rams"],
                tags={"#ramshouse": 5}, stadium=["sofi stadium"]),
    "LV": dict(city=["las vegas"], names={"raiders": 2}, full=["las vegas raiders", "vegas raiders"],
               tags={"#raidernation": 5}, stadium=["allegiant stadium"]),
    "MIA": dict(city=["miami"], names={"dolphins": 2, "phins": 4, "fins": 1},
                full=["miami dolphins"], tags={"#finsup": 5, "#phinsup": 5},
                stadium=["hard rock stadium"]),
    "MIN": dict(city=["minnesota"], names={"vikings": 2, "vikes": 2},
                full=["minnesota vikings"], tags={"#skol": 5}, stadium=["u.s. bank stadium"]),
    "NE": dict(city=["new england"], names={"patriots": 1, "pats": 1},
               full=["new england patriots", "ne patriots"], tags={"#foreverne": 5, "#gopats": 5},
               stadium=["gillette stadium"]),
    "NO": dict(city=["new orleans", "nola"], names={"saints": 2},
               full=["new orleans saints", "nola saints"], tags={"#whodat": 5},
               stadium=["caesars superdome", "superdome"]),
    "NYG": dict(city=[], names={"giants": 1, "g-men": 2, "big blue": 1},
                full=["ny giants", "new york giants", "nyg"], tags={"#togetherblue": 5},
                stadium=["metlife stadium", "metlife"]),
    "NYJ": dict(city=[], names={"jets": 2, "gang green": 2},
                full=["ny jets", "new york jets", "nyj"], tags={"#jetup": 5, "#takeflight": 1},
                stadium=["metlife stadium", "metlife"]),
    "PHI": dict(city=["philadelphia", "philly"], names={"eagles": 2, "birds": 1},
                full=["philadelphia eagles", "philly eagles"],
                tags={"#flyeaglesfly": 5, "#gobirds": 5}, stadium=["lincoln financial field", "the linc"]),
    "PIT": dict(city=["pittsburgh"], names={"steelers": 4}, full=[],
                tags={"#herewego": 1, "#steelersnation": 5}, stadium=["acrisure stadium"]),
    "SEA": dict(city=["seattle"], names={"seahawks": 4, "hawks": 1}, full=[],
                tags={"#gohawks": 3}, stadium=["lumen field"]),
    "SF": dict(city=["san francisco"], names={"49ers": 4, "niners": 4},
               full=["sf 49ers"], tags={"#fttb": 5, "#ninerempire": 5, "#ninergang": 5},
               stadium=["levi's stadium"]),
    "TB": dict(city=["tampa bay", "tampa"], names={"buccaneers": 4, "bucs": 2},
               full=["tampa bay bucs"], tags={"#gobucs": 5, "#firethecannons": 5},
               stadium=["raymond james stadium"]),
    "TEN": dict(city=["tennessee", "nashville"], names={"titans": 2}, full=["tennessee titans"],
                tags={"#titanup": 5}, stadium=["nissan stadium"]),
    "WSH": dict(city=["washington"], names={"commanders": 1, "commies": 1},
                full=["washington commanders"], tags={"#httc": 5, "#raisehail": 5},
                stadium=["northwest stadium"]),
}

SUFFIX = re.compile(r"\s+(ii|iii|iv|jr\.?|sr\.?)$", re.IGNORECASE)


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
    for entry in get(ESPN)["sports"][0]["leagues"][0]["teams"]:
        team = entry["team"]
        code = ESPN_CODES.get(team["abbreviation"], team["abbreviation"])
        roster = get(f"{ESPN}/{team['id']}/roster")
        out[code] = {
            "id": int(team["id"]),
            "name": team["displayName"],
            "location": team["location"],
            "nick": team["name"],
            "players": roster_players(roster),
            "coaches": [f"{c['firstName']} {c['lastName']}" for c in roster.get("coach", [])],
        }
    if len(out) != 32 or set(out) != set(TEAMS):
        sys.exit(f"expected the 32 NFL teams from ESPN, got {sorted(out)}")
    return out


def split_name(full: str) -> tuple[str, str]:
    """('first', 'last') in plain lowercase, without II / Jr."""
    first, _, last = SUFFIX.sub("", plain(full)).partition(" ")
    return first, last


def judge_last(last: str, shared: bool) -> tuple[int, str]:
    if shared:
        return 1, "shared with another player or coach"
    if last in LAST_NAME_CALLS:
        return LAST_NAME_CALLS[last], "override"
    z = zipf(last)
    if z >= UNIQUE_BELOW:
        return 1, f"common ({z:.2f})"
    if " " not in last and "-" not in last:
        other = max(OTHER_LANGUAGES, key=lambda lang: zipf_frequency(last, lang))
        if zipf_frequency(last, other) >= UNIQUE_BELOW:
            return 1, f"common in {other} ({zipf_frequency(last, other):.2f})"
    return 3, f"rare ({z:.2f})"


def judge_first(first: str, full: str, shared: bool) -> tuple[int, str]:
    if first in FIRST_NAME_CALLS and FIRST_NAME_CALLS[first][0] == full:
        return FIRST_NAME_CALLS[first][1], "override"
    letters = first.replace(".", "").replace("'", "")
    if len(letters) <= 2 or "." in first:
        return 0, "initials or too short"
    if first in FIRST_NAME_SKIP:
        return 0, "everyday word"
    if shared:
        return 0, "shared with another player"
    z = zipf(first)
    if z < RARE_FIRST_BELOW:
        return 3, f"rare ({z:.2f})"
    return (1, f"uncommon ({z:.2f})") if z < UNCOMMON_FIRST_BELOW else (0, f"common ({z:.2f})")


def load_nicknames() -> dict[str, dict[str, int]]:
    """{player: {phrase: points}} for the registry nicknames kept (points > 0)."""
    found: dict[str, dict[str, int]] = defaultdict(dict)
    with open(RULES / "nicknames.csv", newline="") as f:
        for row in csv.DictReader(f):
            if int(row["points"]) > 0:
                found[row["player"]][plain(row["phrase"])] = int(row["points"])
    return found


def toml_list(items) -> str:
    return "[" + ", ".join(json.dumps(i, ensure_ascii=False) for i in items) + "]"


def words_block(words: dict[str, int]) -> list[str]:
    """TOML lines `3 = [...]` etc. for {phrase: points}."""
    lines = []
    for points in (5, 4, 3, 2, 1):
        group = sorted(p for p, pts in words.items() if pts == points)
        if group:
            lines.append(f"{points} = {toml_list(group)}")
    return lines


def main() -> None:
    teams = fetch_teams()
    hand_players = tomllib.loads((RULES / "players.toml").read_text())
    nicknames = load_nicknames()
    today = date.today().isoformat()
    header = f"# GENERATED by tools/build_rules.py on {today}. Don't edit by hand: change the\n" \
             "# calls in the script (or rules/nicknames.csv) and run it again.\n"

    # Rosters for all 32 teams.
    lines = [header, f'as_of = "{today}"', ""]
    for code in sorted(teams):
        lines += [f"[{code}]", f"players = {toml_list(teams[code]['players'])}", ""]
    (RULES / "rosters.toml").write_text("\n".join(lines))

    # Which first and last names more than one person in the league has.
    people = [(code, p) for code, t in teams.items() for p in t["players"]]
    coaches = [(code, c) for code, t in teams.items() for c in t["coaches"]]
    firsts = Counter(split_name(p)[0] for _, p in people)
    lasts = Counter(split_name(p)[1] for _, p in people + coaches)

    calls = []  # rows for name_calls.csv

    # Player words for everyone not set by hand.
    lines = [header, "# Keyed by player; the full name (5) is added automatically.", ""]
    written = set()
    for code, player in sorted(people, key=lambda x: x[1]):
        # Two players with one name (Justin Jefferson) share one entry: words are keyed
        # by name and count for every team that has a player of that name.
        if player in hand_players or player in written:
            continue
        written.add(player)
        first, last = split_name(player)
        words: dict[str, int] = {}
        pts, why = judge_last(last, lasts[last] > 1)
        words[last] = pts
        calls.append((code, player, "last name", last, pts, why))
        pts, why = judge_first(first, player, firsts[first] > 1)
        if pts:
            words[first] = pts
        calls.append((code, player, "first name", first, pts, why))
        for phrase, pts in nicknames.get(player, {}).items():
            words[phrase] = max(pts, words.get(phrase, 0))
        # "A.J. Brown" is mostly written "AJ Brown": the name without its dots is an alias.
        undotted = SUFFIX.sub("", player).replace(".", "")
        aliases = [f"aliases = {toml_list([undotted])}"] if "." in SUFFIX.sub("", player) else []
        lines += [f"[{json.dumps(player, ensure_ascii=False)}]", *aliases, *words_block(words), ""]
    (RULES / "players.generated.toml").write_text("\n".join(lines))

    # Team words for every team not set by hand.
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
            add(name, pts, "team name", "clean" if pts == 4 else "everyday word")
            squashed = name.replace(" ", "")
            if not squashed.isalnum():
                continue  # "g-men": no hashtag
            add("#" + squashed, {4: 5, 2: 3}.get(pts, pts), "hashtag")
        for full in info["full"]:
            add(full, 5, "city and team name")
        add("#" + plain(team["location"] + team["nick"]).replace(" ", "").replace(".", ""),
            5, "hashtag")
        for tag, pts in info["tags"].items():
            add(tag, pts, "slogan hashtag")
        for stadium in info["stadium"]:
            add(stadium, 1, "stadium", "shared with concerts, college games and other events")
        for coach in team["coaches"]:
            name = SUFFIX.sub("", coach)
            add(name, 3 if plain(name) in SHARED_COACH_NAMES else 5, "coach full name")
            last = split_name(coach)[1]
            pts, why = judge_last(last, lasts[last] > 1)
            add(last, pts, "coach last name", why)

        out = [header, f'code = "{code}"', f'name = {json.dumps(team["name"])}',
               f"espn_id = {team['id']}", "", "[words]", *words_block(words), ""]
        (RULES / "teams" / f"{code}.toml").write_text("\n".join(out))

    with open(RULES / "name_calls.csv", "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["team", "who", "kind", "phrase", "points", "why"])
        writer.writerows(sorted(calls))

    # Full names two players share (or an NBA player has) must be listed in
    # rules/shared.toml's shared_full_names, or both teams get 5 for either player.
    shared = {plain(n) for n in tomllib.loads((RULES / "shared.toml").read_text())
              .get("shared_full_names", [])}
    fulls = Counter(plain(SUFFIX.sub("", p)) for _, p in people)
    missing = sorted(n for n, count in fulls.items() if count > 1 and n not in shared)
    if missing:
        print("add to shared_full_names in rules/shared.toml:", ", ".join(missing))

    print(f"wrote rosters for {len(teams)} teams, {len(TEAMS)} team files, "
          f"{len(calls)} name calls")


if __name__ == "__main__":
    main()
