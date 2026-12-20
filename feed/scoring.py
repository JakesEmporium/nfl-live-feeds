"""Score a post for every NFL team, using the rules in rules/.

The one function most code needs is `score(text)`, which returns, for each team the post
mentions, its points and the phrases that matched. `post_text(record)` gathers the text
to score from a post (its text, link card and image alt text), and `wanted_language(langs)`
decides whether a post is scored at all.

Where the points come from (all lowercase, accents removed):
  rules/shared.toml          threshold and game words
  rules/teams/<CODE>.toml    each team's own words (generated; a team can be set by hand)
  rules/rosters.toml         which players are on which team (the database's daily
                             rosters replace it once feed/games.py has run)
  rules/players.toml         player words set by hand
  rules/players.generated.toml   everyone else's player words
"""

import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

RULES_DIR = Path(__file__).resolve().parent.parent / "rules"

# Name endings ESPN includes but fans usually leave off ("Ronald Holland II").
NAME_SUFFIXES = re.compile(r"\s+(ii|iii|iv|jr\.?|sr\.?)$", re.IGNORECASE)


@dataclass
class TeamScore:
    points: int = 0
    matched: dict[str, int] = field(default_factory=dict)  # phrase -> points
    held: str | None = None  # why the points were held below the threshold, if they were


@dataclass
class Rules:
    threshold: int
    game_words: set[str]
    phrases: dict[str, dict[str, int]]  # phrase -> {team: points}
    teams: dict[str, dict]              # team code -> its rules file (name, espn_id...)
    shared: dict                        # all of shared.toml (tier settings live here)
    pattern: re.Pattern
    open_threshold: int = 5             # what accounts without a tier need (db.team_feed)
    extra_text_limit: int = 500
    selling: re.Pattern | None = None   # enough alone to call a post an ad
    selling_with_price: re.Pattern | None = None  # an ad if the post also has a price


def plain(text: str) -> str:
    """Lowercase, accents removed, curly apostrophes made straight ("Jokić's" -> "jokic's")."""
    text = unicodedata.normalize("NFKD", text.replace("\u2019", "'"))
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def _words(table: dict) -> dict[str, int]:
    """Turn a `3 = [...]`, `2 = [...]`, `1 = [...]` table into {phrase: points}."""
    out = {}
    for points, phrases in table.items():
        if points.isdigit():
            for phrase in phrases:
                out[phrase] = int(points)
    return out


def load_rules(rules_dir: Path = RULES_DIR, rosters: dict | None = None) -> Rules:
    """Read the rules. `rosters` ({team: {"players": [...]}}, from db.load_rosters) replaces
    the committed snapshot in rosters.toml when given."""
    shared = tomllib.loads((rules_dir / "shared.toml").read_text(encoding="utf-8"))
    phrases: dict[str, dict[str, int]] = {}

    def add(phrase: str, team: str, points: int) -> None:
        by_team = phrases.setdefault(plain(phrase), {})
        # If a phrase appears twice for one team, the higher value wins.
        by_team[team] = max(points, by_team.get(team, 0))

    teams = {}
    for path in sorted((rules_dir / "teams").glob("*.toml")):
        team = tomllib.loads(path.read_text(encoding="utf-8"))
        teams[team["code"]] = team
        for phrase, points in _words(team.get("words", {})).items():
            add(phrase, team["code"], points)

    # First and last name together are worth more than the same words apart: "Ron Holland"
    # is the player, "Ron went to Holland" isn't.
    shared_names = {plain(n) for n in shared.get("shared_full_names", [])}

    def add_full_name(name: str, team: str) -> None:
        add(name, team, 3 if plain(name) in shared_names
            else shared.get("full_name_points", 5))

    # Player words follow the player to whichever team has him on its roster.
    players = tomllib.loads((rules_dir / "players.generated.toml").read_text(encoding="utf-8"))
    players.update(tomllib.loads((rules_dir / "players.toml").read_text(encoding="utf-8")))  # hand wins
    if rosters is None:
        rosters = tomllib.loads((rules_dir / "rosters.toml").read_text(encoding="utf-8"))
    for team, roster in rosters.items():
        if not isinstance(roster, dict):
            continue  # as_of
        for player in roster["players"]:
            entry = players.get(player, {})
            add_full_name(NAME_SUFFIXES.sub("", player), team)
            for alias in entry.get("aliases", []):
                add_full_name(alias, team)
            for phrase, points in _words(entry).items():
                add(phrase, team, points)

    game_words = {plain(w) for w in shared.get("game_words", [])}
    return Rules(
        threshold=shared.get("threshold", 3),
        game_words=game_words,
        phrases=phrases,
        teams=teams,
        shared=shared,
        pattern=_pattern(set(phrases) | game_words),
        open_threshold=shared.get("open_threshold", 5),
        extra_text_limit=shared.get("extra_text_limit", 500),
        selling=_any_of(shared.get("selling", {}).get("phrases", [])),
        selling_with_price=_any_of(shared.get("selling", {}).get("with_price", [])),
    )


def _any_of(words: list[str]) -> re.Pattern | None:
    if not words:
        return None
    return re.compile(r"(?<![\w#])(?:" + "|".join(re.escape(plain(w)) for w in words) + r")(?!\w)")


def _trie_regex(words: list[str]) -> str:
    """One regex matching any of `words`, built as a tree of shared beginnings.

    A plain "a|b|c|..." of a few thousand phrases would try every phrase at every letter
    of every post; sharing beginnings ("ja" -> "jalen", "james"...) keeps it fast.
    Longer phrases are tried first, so "detroit lions" wins over "lions".
    """
    tree: dict = {}
    for word in words:
        node = tree
        for char in word:
            node = node.setdefault(char, {})
        node[""] = True

    def build(node: dict) -> str:
        ends_here = "" in node
        branches = [re.escape(char) + build(child)
                    for char, child in sorted(node.items()) if char != ""]
        if not branches:
            return ""
        inner = branches[0] if len(branches) == 1 else "(?:" + "|".join(branches) + ")"
        if ends_here:
            # The longer phrase is tried first; if it doesn't fit, the shorter one ends here.
            return "(?:" + inner + ")?"
        return inner

    return build(tree)


def _pattern(words: set[str]) -> re.Pattern:
    # Not preceded by a letter, digit or '#', and not followed by one, so "goff" misses
    # "goffer" and "lions" misses "#lions" (which has its own entry). An optional
    # 's lets "goff's" match "goff".
    return re.compile(r"(?<![\w#])(" + _trie_regex(sorted(words)) + r")(?:'s)?(?!\w)")


RULES = load_rules()
THRESHOLD = RULES.threshold


# Web links in a post's text: "https://..." and bare "site.com/path" (Bluesky shortens
# links in the text to "www.espn.com/nfl/g..."). Removed before scoring, so a word inside
# a link ("/ford-field-2025.jpg") doesn't count; a link card's title and description still do.
LINKS = re.compile(r"https?://\S+|(?<![\w@])[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}/\S*", re.IGNORECASE)


PRICE = re.compile(r"[$£€]\s?\d")
PRICE_WITH_CENTS = re.compile(r"[$£€]\s?\d[\d,]*\.\d\d(?![\d%])")
PERCENT_OFF = re.compile(r"\b\d+% off\b(?! the| of)")  # not "40% off the glass"


def is_selling(text: str, rules: Rules = RULES) -> bool:
    """Whether a post is an ad: a shop link or sales phrase, a price with cents, or any
    price next to a word like "jersey" or "auction" (rules/shared.toml, [selling])."""
    text = plain(text)
    if PRICE_WITH_CENTS.search(text) or PERCENT_OFF.search(text):
        return True
    if rules.selling and rules.selling.search(text):
        return True
    return bool(rules.selling_with_price and PRICE.search(text)
                and rules.selling_with_price.search(text))


def _hold_back(result: dict[str, TeamScore], rules: Rules, selling: bool) -> None:
    """Keep teams a post isn't really about below the threshold, whatever the points add
    up to. Their matched phrases stay, so the database shows what was found.

    - selling: the post is an ad.
    - weak: no 2- or 3-point word, only common names and game words ("Green", "Paul").
    - crowded: the post is about other teams at least as much. A team stays if at most one
      other team has more than half its points, so a game keeps both its teams, a recap
      keeps its subject, and a list of everyone's scores belongs to no one. Only teams
      with a 2- or 3-point word are counted, and game words aren't.
    """
    own = {}
    for team, team_score in result.items():
        words = [n for p, n in team_score.matched.items() if p not in rules.game_words]
        if max(words, default=0) >= 2:
            own[team] = sum(words)
    for team, team_score in result.items():
        if selling:
            team_score.held = "selling"
        elif team not in own:
            team_score.held = "weak"
        elif sum(n * 2 > own[team] for t, n in own.items() if t != team) > 1:
            team_score.held = "crowded"
        if team_score.held:
            team_score.points = min(team_score.points, rules.threshold - 1)


def score(text: str, rules: Rules = RULES) -> dict[str, TeamScore]:
    """Points per team for the text: {team: TeamScore}, only teams with 1+ points.

    Links are removed first. Each phrase counts once. Matches don't overlap, and the
    longest phrase at each place wins, so a shorter phrase inside a longer one isn't
    counted again. Game words add 1 each, but only to teams the post already has a
    point for. Last, ads, weak matches and crowded posts are held below the threshold
    (see _hold_back).
    """
    selling = is_selling(text, rules)
    text = LINKS.sub(" ", text)
    found = dict.fromkeys(m.group(1) for m in rules.pattern.finditer(plain(text)))

    result: dict[str, TeamScore] = {}
    for phrase in found:
        for team, points in rules.phrases.get(phrase, {}).items():
            team_score = result.setdefault(team, TeamScore())
            team_score.matched[phrase] = points
            team_score.points += points

    game = [phrase for phrase in found if phrase in rules.game_words]
    for team_score in result.values():
        for phrase in game:
            if phrase not in team_score.matched:
                team_score.matched[phrase] = 1
                team_score.points += 1
    _hold_back(result, rules, selling)
    return result


def near_misses(scores: dict[str, TeamScore], rules: Rules = RULES) -> dict[str, TeamScore]:
    """The teams a post is one point short for, if it has one of the team's own words
    (rules/teams/), not only player names and game words. Ads don't count."""
    found = {}
    for team, team_score in scores.items():
        if team_score.points != rules.threshold - 1 or team_score.held == "selling":
            continue
        own = {plain(word) for word in _words(rules.teams[team].get("words", {}))}
        if own & team_score.matched.keys():
            found[team] = team_score
    return found


def post_text(record: dict, limit: int = RULES.extra_text_limit) -> tuple[str, str]:
    """A post's own text, and the extra text scored with it: a link card's title and
    description, and images' (or a video's) alt text, one per line, cut to the first `limit` characters."""
    extra = []

    def from_embed(embed: dict) -> None:
        kind = embed.get("$type", "")
        if kind == "app.bsky.embed.external":
            card = embed.get("external", {})
            extra.extend([card.get("title", ""), card.get("description", "")])
        elif kind == "app.bsky.embed.images":
            extra.extend(image.get("alt", "") for image in embed.get("images", []))
        elif kind == "app.bsky.embed.video":
            extra.append(embed.get("alt", ""))
        elif kind == "app.bsky.embed.recordWithMedia":
            from_embed(embed.get("media", {}))  # a quote post with its own pictures or link

    from_embed(record.get("embed") or {})
    return record.get("text") or "", "\n".join(e for e in extra if e)[:limit]


def wanted_language(langs: list[str] | None) -> bool:
    """Score posts tagged English or not tagged at all; skip other languages."""
    if not langs:
        return True
    return any(lang.lower().startswith("en") for lang in langs)
