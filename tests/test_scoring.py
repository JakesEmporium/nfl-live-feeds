"""Tests for feed/scoring.py, using the real rules in rules/.

The matching engine is the NBA feeds' (nba-live-feeds), so these follow its tests, with
football posts. Most are checked for the Lions. Players used here are ones unlikely to
leave their teams soon; re-running tools/build_rules.py after a trade can move one.
Run with: .venv/bin/python -m pytest
"""

import pytest

from feed.scoring import RULES, THRESHOLD, near_misses, post_text, score, wanted_language


def det(text):
    """The Lions' score for a text: (points, matched)."""
    result = score(text).get("DET")
    return (result.points, result.matched) if result else (0, {})


# (post text, expected Lions points, in the Lions feed from an account with a tier?)
EXAMPLES = [
    ("Took the kids to see the lions at the zoo", 2, False),   # lions 2: the model check's job
    ("Detroit Lions win the division", 6, True),               # detroit lions 5 + win 1
    ("Goff to St. Brown for six", 6, True),                    # goff 3 + st. brown 3
    ("Lions win", 3, True),                                    # 2 + 1: needs a tier
    ("Detroit traffic is awful today", 1, False),               # detroit 1
]


@pytest.mark.parametrize("text, points, in_feed", EXAMPLES)
def test_example_posts(text, points, in_feed):
    assert det(text)[0] == points
    assert (det(text)[0] >= THRESHOLD) == in_feed


def test_whole_words_only():
    assert score("the Ramsey report") == {} or "LAR" not in score("the Ramsey report")
    assert det("Goffs Inc. quarterly report")[0] == 0


def test_case_and_possessive():
    assert det("GOFF'S best game")[1] == {"goff": 3}
    assert det("Goff’s best game")[1] == {"goff": 3}  # curly apostrophe


def test_each_phrase_counts_once():
    assert det("Lions lions LIONS")[0] == 2


def test_full_name_not_double_counted():
    assert det("Jared Goff with the dime")[1] == {"jared goff": 5}


def test_names_with_dots_have_an_alias():
    assert det("Amon-Ra St. Brown")[1] == {"amon-ra st. brown": 5}
    assert det("Amon-Ra St Brown")[1] == {"amon-ra st brown": 5}
    assert [t.matched for t in score("AJ Brown catch").values()] == [{"aj brown": 5}]


def test_hashtags_are_their_own_signal():
    assert det("big night #OnePride")[1] == {"#onepride": 5}
    assert det("#Lions")[0] == 3
    assert score("#GoPackGo")["GB"].points == 5


def test_rare_first_names_mean_the_player():
    assert score("Saquon is a cheat code")["PHI"].matched == {"saquon": 3}
    assert det("Jahmyr house call")[1] == {"jahmyr": 3}


def test_language_filter():
    assert wanted_language(["en"]) and wanted_language(["en-US", "es"])
    assert wanted_language([]) and wanted_language(None)
    assert not wanted_language(["pt"])


def test_shared_team_names_need_help():
    # "lions" is 2: other sports, rugby, the animal. Enough with a tier and one more
    # word; from anyone else it needs the city or a player.
    assert det("Lions win")[1] == {"lions": 2, "win": 1}
    assert det("Detroit Lions")[0] == 5
    assert det("Lions, Goff and a touchdown")[0] == 6     # 2 + 3 + 1


def test_everyday_team_names_need_their_city():
    assert score("paid the bills today")["BUF"].points == 1
    assert score("Buffalo Bills win")["BUF"].matched == {"buffalo bills": 5, "win": 1}
    assert score("LA Rams")["LAR"].points == 5
    assert score("Giants re-sign their shortstop")["NYG"].points == 1


def test_clean_team_names():
    assert score("Packers up big")["GB"].points == 4
    assert score("Niners")["SF"].points == 4


# --- All 32 teams ---------------------------------------------------------------------

def test_other_teams_score_with_their_own_words():
    result = score("Packers up big")
    assert result["GB"].points == 4 and "DET" not in result


def test_game_words_need_a_team_signal():
    assert score("touchdown halftime sack") == {}
    assert score("Packers at halftime, 3 sacks")["GB"].points == 6   # 4 + two game words


def test_every_team_gets_the_game_words_it_has_a_point_for():
    result = score("Lions vs Packers at halftime")
    assert result["DET"].points == 3 and result["GB"].points == 5


def test_cities():
    assert score("Green Bay")["GB"].points == 1
    assert score("Los Angeles traffic") == {} and score("New York pizza") == {}


def test_accents_are_ignored():
    assert score("Patrick Mahomes")["KC"].points == 5
    assert score("pátrick mahomes")["KC"].points == 5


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
    assert score("recap www.espn.com/nfl/game/_/lions-packers...") == {}
    assert score("read https://example.com/detroit-lions-win") == {}
    assert score("Detroit Lions win, recap at www.espn.com/nfl/x")["DET"].points == 6


# --- Held below the threshold (the NBA feeds' rules, 2026-12-19) ---------------------

def test_weak_words_cant_add_up_to_a_team():
    result = score("Detroit, Ford Field, Campbell soup and a touchdown")["DET"]
    assert result.held == "weak" and result.points == THRESHOLD - 1
    assert len(result.matched) >= 3                 # what was found is still recorded


def test_posts_about_everyone_count_for_no_one():
    finals = score("Finals: Packers 24, Bears 17. Steelers 20, Bengals 23. Seahawks 31, 49ers 28")
    assert {s.held for s in finals.values()} == {"crowded"}


def test_a_game_keeps_both_teams():
    both = score("Packers 21, Steelers 17 at halftime")
    assert both["GB"].held is None and both["PIT"].held is None


def test_ads_count_for_no_one():
    for ad in ["Detroit Lions Jared Goff poster, instant digital download",
               "Lions jacket $31.49, sale ends Sunday",
               "Jared Goff rookie card, $20",
               "Detroit Lions tee https://ebay.us/abc123"]:
        assert score(ad)["DET"].held == "selling", ad
    for news in ["Detroit Lions sign their pass rusher for $51 million",
                 "Packers win 40% off the pace of last year"]:
        assert all(s.held != "selling" for s in score(news).values()), news


def test_long_descriptions_are_cut():
    record = {"text": "Read this", "embed": {"$type": "app.bsky.embed.images",
              "images": [{"alt": "x " * 400 + "Lions"}]}}
    assert "Lions" not in post_text(record)[1]


def test_full_names_beat_the_same_words_apart():
    assert det("Jared Goff")[0] >= RULES.open_threshold
    assert det("Jared went to the Goff family reunion")[0] < RULES.open_threshold


def test_names_two_players_share_count_less():
    # Two Justin Jeffersons are on rosters: 3 each, not 5 (rules/shared.toml).
    jefferson = score("Justin Jefferson")
    assert jefferson and all(t.points == 3 for t in jefferson.values())


def test_near_misses_need_a_team_word():
    assert "DET" in near_misses(score("those Lions though"))     # lions 2: one short
    assert "DET" not in near_misses(score("Goff Campbell"))      # 3 + 1, and no team word
