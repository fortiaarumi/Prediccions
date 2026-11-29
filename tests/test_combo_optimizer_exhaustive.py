"""Small exhaustive references for the daily combo optimizer."""

from itertools import combinations, product
from math import prod

import pytest

from engine.combo_bet_engine import ComboBetEngine


def _combo_signature(engine, legs):
    return frozenset(engine._get_leg_key(leg) for leg in legs)


def test_optimizer_matches_brute_force_for_small_semi_pool():
    engine = ComboBetEngine()
    matches = []
    for index, (prob_low, prob_high) in enumerate(
        [(0.71, 0.77), (0.66, 0.73), (0.69, 0.75), (0.64, 0.72), (0.68, 0.76)],
        start=1,
    ):
        matches.append(
            {
                "match_id": f"M{index}",
                "matchup": f"Home {index} vs Away {index}",
                "markets": [
                    {
                        "name": f"low-{index}",
                        "category": "Test",
                        "bookie_odd": 1.70,
                        "model_prob": prob_low,
                        "bookie": "Winamax",
                        "is_verified": True,
                    },
                    {
                        "name": f"high-{index}",
                        "category": "Test",
                        "bookie_odd": 1.90,
                        "model_prob": prob_high,
                        "bookie": "Winamax",
                        "is_verified": True,
                    },
                ],
            }
        )

    # La quota 9–11 només s'assoleix amb quatre seleccions d'aquests cinc partits,
    # de manera que també es comprova el ramal meet-in-the-middle.
    actual = engine.find_optimal_category_pair(
        matches,
        q_min=9.0,
        q_max=11.0,
        profile_p1="SEMI_1",
        profile_p2="SEMI_2",
        cat_code="SEMI",
        recommended_stake=10.0,
    )

    exhaustive = {}
    for size in range(2, len(matches) + 1):
        for match_subset in combinations(matches, size):
            for choices in product(*(match["markets"] for match in match_subset)):
                legs = [dict(leg, match_id=match["match_id"]) for match, leg in zip(match_subset, choices)]
                odd = round(prod(leg["bookie_odd"] for leg in legs), 2)
                if not (9.0 <= odd <= 11.0) or not engine.is_valid_combo_legs(legs):
                    continue
                probability = prod(leg["model_prob"] for leg in legs)
                signature = _combo_signature(engine, legs)
                exhaustive[signature] = probability

    expected = sorted(exhaustive.items(), key=lambda item: (-item[1], tuple(sorted(item[0]))))[:2]
    for actual_combo, (expected_signature, expected_probability) in zip(actual, expected):
        assert _combo_signature(engine, actual_combo["legs"]) == expected_signature
        assert actual_combo["combined_prob_exact"] == pytest.approx(expected_probability)


def test_1x2_contradictions_are_scoped_to_each_match():
    engine = ComboBetEngine()
    home_win_a = {
        "match_id": "A_B",
        "matchup": "Alpha vs Beta",
        "category": "1X2",
        "name": "1 - Victòria Alpha",
    }
    away_win_a = {
        "match_id": "A_B",
        "matchup": "Alpha vs Beta",
        "category": "1X2",
        "name": "2 - Victòria Beta",
    }
    away_win_other = {
        "match_id": "C_D",
        "matchup": "Gamma vs Delta",
        "category": "1X2",
        "name": "2 - Victòria Delta",
    }

    assert engine.has_logical_contradiction([home_win_a, away_win_a])
    assert not engine.has_logical_contradiction([home_win_a, away_win_other])


def test_repeated_teams_on_different_dates_are_distinct_matches():
    engine = ComboBetEngine()
    home_win = {
        "match_id": "fixture-1",
        "matchup": "Alpha vs Beta",
        "date": "23.11.2026 20:00",
        "category": "1X2",
        "name": "1 - Victòria Alpha",
    }
    away_win_later = {
        "match_id": "fixture-2",
        "matchup": "Alpha vs Beta",
        "date": "30.11.2026 20:00",
        "category": "1X2",
        "name": "2 - Victòria Beta",
    }

    assert not engine.has_logical_contradiction([home_win, away_win_later])
    assert not engine._are_same_match(home_win, away_win_later)


def test_exact_score_is_checked_against_1x2_and_double_chance():
    engine = ComboBetEngine()
    home_win = {
        "match_id": "fixture-1",
        "matchup": "Alpha vs Beta",
        "category": "1X2",
        "name": "1 - Victòria Alpha",
    }
    away_score = {
        "match_id": "fixture-1",
        "matchup": "Alpha vs Beta",
        "category": "Marcador Exacte",
        "name": "Marcador exacte 0-1",
    }
    double_chance_12 = {
        "match_id": "fixture-1",
        "matchup": "Alpha vs Beta",
        "category": "Doble Oportunitat",
        "name": "12 - Alpha o Beta",
    }

    assert engine.has_logical_contradiction([home_win, away_score])
    assert engine.has_logical_contradiction([double_chance_12, {**away_score, "name": "Marcador exacte 0-0"}])


def test_void_selections_have_unit_odds_and_do_not_change_active_probability():
    engine = ComboBetEngine()
    live_leg = {
        "match_id": "A_B",
        "matchup": "Alpha vs Beta",
        "name": "Under 3.5",
        "bookie_odd": 1.8,
        "model_prob": 0.7,
    }
    void_leg = {
        "match_id": "C_D",
        "matchup": "Gamma vs Delta",
        "name": "Home win",
        "bookie_odd": 2.2,
        "model_prob": 0.6,
        "status": "VOID",
    }

    summary = engine.calculate_combo_summary([live_leg, void_leg], "SAFE")
    assert summary["combined_odd"] == 1.8
    assert summary["combined_prob_exact"] == 0.7
    assert summary["legs_count"] == 1

    all_void = engine.calculate_combo_summary([void_leg], "SAFE")
    assert all_void["combined_odd"] == 1.0
    assert all_void["combined_prob_exact"] == 1.0
    assert all_void["joint_probability_source"] == "all_selections_void"


def test_market_extraction_rejects_bet365_only_and_keeps_duplicate_winamax_quote():
    engine = ComboBetEngine()
    match = {
        "match_id": "A_B",
        "matchup": "Alpha vs Beta",
        "markets": [
            {
                "name": "Home win",
                "category": "1X2",
                "bookie_odd": 1.45,
                "model_prob": 0.7,
                "bookie": "Bet365",
                "is_verified": True,
            },
            {
                "name": "Home win",
                "category": "1X2",
                "bookie_odd": 1.50,
                "bookie_odd_winamax": 1.50,
                "model_prob": 0.7,
                "bookie": "Winamax",
                "is_verified": True,
            },
            {
                "name": "Away win",
                "category": "1X2",
                "bookie_odd": 2.50,
                "model_prob": 0.2,
                "bookie": "Bet365",
                "is_verified": True,
            },
        ],
    }

    markets = engine._extract_all_match_markets([match])
    assert len(markets) == 1
    assert [market["name"] for market in markets[0]["markets"]] == ["Home win"]
    assert markets[0]["markets"][0]["bookie_odd"] == 1.50
    assert markets[0]["markets"][0]["bookie"] == "Winamax"


def test_unattributed_generic_odds_are_not_used_as_winamax_quotes():
    engine = ComboBetEngine()
    match = {
        "match_id": "A_B",
        "matchup": "Alpha vs Beta",
        "odds": {"1X2": {"1": 1.5}},
        "prob_1": 0.7,
    }
    assert engine._extract_all_match_markets([match]) == []


def test_direct_optimizer_rejects_unattributed_generic_prices():
    engine = ComboBetEngine()
    matches = [
        {
            "match_id": "M1",
            "matchup": "Alpha vs Beta",
            "markets": [{"name": "selection-1", "bookie_odd": 1.5, "model_prob": 0.7}],
        },
        {
            "match_id": "M2",
            "matchup": "Gamma vs Delta",
            "markets": [{"name": "selection-2", "bookie_odd": 1.5, "model_prob": 0.7}],
        },
    ]
    first, second = engine.find_pair_safe(matches)

    assert first["legs"] == []
    assert second["legs"] == []
