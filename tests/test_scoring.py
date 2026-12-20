"""Tests for feed/scoring.py, using the real rules in rules/ (generated from ESPN on
2026-12-20). Players change teams, so a failure after re-running tools/build_rules.py may
only mean a player moved: check rules/rosters.toml before changing the code.

Run with: .venv/bin/python -m pytest
"""

from feed.scoring import RULES, THRESHOLD, near_misses, post_text, score, wanted_language


def det(text):
    """The Lions' score for a text: (points, matched)."""
    result = score(text).get("DET")
    return (result.points, result.matched) if result else (0, {})


def test_the_thresholds():
    assert (THRESHOLD, RULES.open_threshold) == (3, 5)


def test_whole_words_only():
    assert det("a goffer at the office")[0] == 0
    assert score("Steelersville") == {}


def test_case_and_possessive():
    assert det("DETROIT LIONS'S defense")[1] == {"detroit lions": 5, "defense": 1}
    assert det("Jared Goff’s third TD")[1] == {"jared goff": 5, "td": 1}  # curly apostrophe


def test_each_phrase_counts_once():
    assert score("Steelers steelers STEELERS")["PIT"].points == 4


def test_full_name_not_double_counted():
    assert det("Detroit Lions")[1] == {"detroit lions": 5}


def test_hashtags():
    assert det("big win #OnePride")[1] == {"#onepride": 5, "win": 1}
    assert det("#DetroitLions")[0] == 5
    assert score("#BillsMafia")["BUF"].points == 5


def test_everyday_team_names_need_help():
    # "Lions" is an everyday word: 1, and held as weak with only game words beside it.
    assert det("the lions at the zoo") == (1, {"lions": 1})
    assert score("Lions win")["DET"].held == "weak"
    assert det("Lions win, Jared Goff with 3 TDs")[0] >= RULES.open_threshold
    assert score("pay my bills")["BUF"].points == 1


def test_clean_team_names_are_4():
    assert score("Steelers")["PIT"].points == 4
    assert score("Packers win")["GB"].points == 5        # 4 + a game word
    assert score("Bengals")["CIN"].points == 4


def test_players_full_names_and_rare_last_names():
    assert det("Jahmyr Gibbs")[0] == 5
    assert score("Patrick Mahomes")["KC"].points == 5
    assert score("Mahomes")["KC"].points == 3              # rare: means the player
    assert score("Williams") == {}                         # common: nothing on its own
    assert score("Hutchinson") == {}                       # two teams have one
    assert score("Gibbs")["DET"].points == 3               # LAST_NAME_CALLS override
    assert score("Goff")["DET"].points == 3
    assert score("St. Brown")["DET"].points == 3
    assert score("Jared") == {}                            # no first names


def test_head_coach():
    assert det("Dan Campbell")[0] == 5
    assert det("Campbell soup")[0] == 0


def test_game_words_need_a_team_signal():
    assert score("touchdown interception halftime") == {}
    assert score("Steelers touchdown at halftime")["PIT"].points == 6


def test_every_team_gets_the_game_words_it_has_a_point_for():
    result = score("Steelers vs Bengals at halftime")
    assert result["PIT"].points == 5 and result["CIN"].points == 5


def test_cities():
    assert score("Detroit")["DET"].points == 1
    assert score("Los Angeles traffic") == {} and score("New York pizza") == {}
    assert score("Green Bay")["GB"].points == 1


def test_shared_cities_need_the_team_name():
    assert score("LA Rams")["LAR"].points == 5
    assert score("New York Jets")["NYJ"].points == 5
    assert "NYG" not in score("New York Jets")


def test_language_filter():
    assert wanted_language(["en"]) and wanted_language(["en-US", "es"])
    assert wanted_language([]) and wanted_language(None)
    assert not wanted_language(["pt"])


def test_post_text_includes_link_card_and_alt_text():
    record = {
        "text": "New column 👇",
        "embed": {"$type": "app.bsky.embed.external",
                  "external": {"title": "Lions' secondary woes", "description": "A look"}},
    }
    text, extra = post_text(record)
    assert text == "New column 👇" and "secondary woes" in extra
    quote = {"text": "", "embed": {"$type": "app.bsky.embed.recordWithMedia",
                                   "media": {"$type": "app.bsky.embed.images",
                                             "images": [{"alt": "Gibbs scoring"}]}}}
    assert post_text(quote) == ("", "Gibbs scoring")


def test_words_inside_links_dont_count():
    assert score("recap www.espn.com/nfl/game/_/steelers-bengals...") == {}
    assert score("read https://example.com/detroit-lions-win") == {}
    assert score("Steelers win, recap at www.espn.com/nfl/x")["PIT"].points == 5


def test_posts_about_everyone_count_for_no_one():
    finals = score("Finals: Steelers 24, Bengals 21. Packers 30, Chargers 27. Raiders 13, Seahawks 20")
    assert {s.held for s in finals.values()} == {"crowded"}


def test_a_game_keeps_both_teams():
    both = score("Steelers 24, Bengals 21 at halftime")
    assert both["PIT"].held is None and both["CIN"].held is None


def test_ads_count_for_no_one():
    for ad in ["Detroit Lions jersey $49.99", "Steelers hoodies 40% off",
               "Patrick Mahomes rookie card, $20", "Detroit Lions tee https://ebay.us/abc123"]:
        team = next(iter(score(ad)))
        assert score(ad)[team].held == "selling", ad
    assert score("Steelers sign a corner for $51 million")["PIT"].held is None


def test_long_descriptions_are_cut():
    record = {"text": "Read this", "embed": {"$type": "app.bsky.embed.images",
              "images": [{"alt": "x " * 400 + "Steelers"}]}}
    assert "Steelers" not in post_text(record)[1]


def test_near_misses_need_a_team_word():
    # Two points from the team's own words is a near miss; from a lone rare last name it isn't.
    assert set(near_misses(score("Detroit Lions? no: Detroit, Lions"))) == set()
    assert "DET" in near_misses(score("Lions win"))
    assert "BUF" in near_misses(score("pay my bills, then win"))
