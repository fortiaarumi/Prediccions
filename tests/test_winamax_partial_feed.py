from datetime import datetime, timedelta, timezone

import pytest

from engine.combo_bet_engine import ComboBetEngine
from scraper.winamax_scraper import (
    WinamaxScraper, _kickoff_candidates_utc, _market_has_required_selections,
    evaluate_freshness,
)


def _feed(count=1, invalid_ids=(), *, start_at=1000, captured_at=None):
    matches, bets, outcomes, odds = {}, {}, {}, {}
    invalid_ids = set(invalid_ids)
    for i in range(count):
        mid, bid = str(start_at + i), str(5000 + i)
        outcome_ids = [str(9000 + i * 3 + j) for j in range(3)]
        matches[mid] = {
            "matchId": int(mid), "title": f"Home {i} - Away {i}",
            "competitor1Name": f"Home {i}", "competitor2Name": f"Away {i}",
            "tournamentId": 36, "categoryId": 32, "mainBetId": int(bid),
            "matchStart": int((datetime.now(timezone.utc) + timedelta(hours=4)).timestamp()),
        }
        bets[bid] = {"betId": int(bid), "matchId": int(mid), "betTitle": "1X2", "outcomes": outcome_ids}
        for oid, code in zip(outcome_ids, ("1", "X", "2")):
            outcomes[oid] = {"betId": int(bid), "code": code}
            odds[oid] = 2.1
        if i in invalid_ids:
            del bets[bid]
    state = {"matches": matches, "bets": bets, "outcomes": outcomes, "odds": odds}
    if captured_at:
        state["_metadata"] = {"source": "winamax", "captured_at": captured_at}
    return state


def test_24_of_33_is_partial_but_individually_verifies_24_matches():
    state = _feed(33, invalid_ids=range(24, 33))
    assessment = WinamaxScraper.assess_tournament_payload(
        state, expected_match_count=33, expected_denominator_source="synthetic_fixture"
    )

    assert assessment["status"] == "PARTIAL"
    assert assessment["received_matches"] == 33
    assert assessment["structurally_valid_matches"] == 24
    assert assessment["verified_matches"] == 24
    assert assessment["received_valid_ratio"] == pytest.approx(24 / 33)
    assert assessment["expected_coverage_ratio"] == pytest.approx(24 / 33)
    assert assessment["expected_denominator_known"] is True
    assert assessment["expected_denominator_source"] == "synthetic_fixture"
    assert assessment["discard_reasons"] == {"missing_main_bet": 9}
    unknown_denominator = WinamaxScraper.assess_tournament_payload(state)
    assert unknown_denominator["expected_denominator_known"] is False
    assert unknown_denominator["expected_coverage_ratio"] is None


def test_complete_empty_and_globally_invalid_feed_states():
    complete = WinamaxScraper.assess_tournament_payload(_feed(3))
    assert complete["status"] == "COMPLETE"
    assert complete["received_valid_ratio"] == 1.0
    partial_at_threshold = WinamaxScraper.assess_tournament_payload(
        _feed(5, invalid_ids=[4])
    )
    assert partial_at_threshold["status"] == "COMPLETE"
    assert partial_at_threshold["received_valid_ratio"] == pytest.approx(0.8)
    assert WinamaxScraper.assess_tournament_payload({"matches": {}})["status"] == "EMPTY"
    invalid = WinamaxScraper.assess_tournament_payload({"matches": {"1": {}}, "bets": {}, "odds": {}})
    assert invalid["status"] == "INVALID"
    assert invalid["reason"] == "missing_or_empty_bets"


@pytest.mark.parametrize("bad_odd", [float("inf"), float("-inf"), float("nan"), 0, -1, 1, "not-a-price"])
def test_non_finite_non_decimal_or_unpriced_selection_never_verifies(bad_odd):
    state = _feed(1)
    state["odds"]["9000"] = bad_odd
    assessment = WinamaxScraper.assess_tournament_payload(state)
    assert assessment["status"] == "INVALID"
    assert assessment["verified_matches"] == 0


def test_wrong_match_and_outcome_associations_are_rejected():
    wrong_match = _feed(1)
    wrong_match["bets"]["5000"]["matchId"] = 9999
    assert WinamaxScraper.assess_tournament_payload(wrong_match)["discard_reasons"] == {"bet_match_id_mismatch": 1}

    wrong_outcome = _feed(1)
    wrong_outcome["outcomes"]["9000"]["betId"] = 7777
    assert WinamaxScraper.assess_tournament_payload(wrong_outcome)["discard_reasons"] == {"outcome_bet_id_mismatch": 1}

    duplicate_bet = _feed(2)
    duplicate_bet["matches"]["1001"]["mainBetId"] = 5000
    assert WinamaxScraper.assess_tournament_payload(duplicate_bet)["discard_reasons"] == {
        "duplicate_main_bet_association": 2
    }

    duplicate_outcome = _feed(1)
    duplicate_outcome["bets"]["5000"]["outcomes"] = ["9000", "9000", "9002"]
    assert WinamaxScraper.assess_tournament_payload(duplicate_outcome)["discard_reasons"] == {
        "duplicate_outcome_ids": 1
    }


def test_suspended_market_and_unrecognized_1x2_are_not_individually_verified():
    suspended = _feed(1)
    suspended["bets"]["5000"]["status"] = "SUSPENDED"
    assert WinamaxScraper.assess_tournament_payload(suspended)["verified_matches"] == 0

    unknown_market = _feed(1)
    for oid in ("9000", "9001", "9002"):
        unknown_market["outcomes"][oid]["code"] = "Over"
    result = WinamaxScraper.assess_tournament_payload(unknown_market)
    assert result["discard_reasons"] == {"main_market_not_complete_1x2": 1}


def test_stale_snapshot_remains_stale_and_is_not_renewed_by_assessment():
    now = datetime.now(timezone.utc)
    stale = (now - timedelta(hours=5)).isoformat()
    state = _feed(1, captured_at=stale)
    WinamaxScraper.assess_tournament_payload(state)
    result = evaluate_freshness(state["_metadata"]["captured_at"], now=now, max_age_hours=2)
    assert result["freshness"] == "STALE"
    assert state["_metadata"]["captured_at"] == stale


def test_shared_feed_reassesses_each_competition_scope_independently(tmp_path):
    now = datetime.now(timezone.utc)
    laliga = _feed(1)
    serie_a = _feed(1, start_at=2000)
    old_bet = serie_a["bets"].pop("5000")
    old_outcomes = ("9000", "9001", "9002")
    new_outcomes = ("19000", "19001", "19002")
    serie_a["matches"]["2000"]["mainBetId"] = 6000
    old_bet.update(betId=6000, outcomes=list(new_outcomes))
    serie_a["bets"]["6000"] = old_bet
    for old_id, new_id in zip(old_outcomes, new_outcomes):
        value = serie_a["outcomes"].pop(old_id)
        serie_a["odds"].pop(old_id)
        value["betId"] = 6000
        serie_a["outcomes"][new_id] = value
        serie_a["odds"][new_id] = 2.1
    serie_a["matches"]["2000"]["tournamentId"] = 33
    serie_a["matches"]["2000"]["categoryId"] = 31
    state = {
        "matches": {**laliga["matches"], **serie_a["matches"]},
        "bets": {**laliga["bets"], **serie_a["bets"]},
        "outcomes": {**laliga["outcomes"], **serie_a["outcomes"]},
        "odds": {**laliga["odds"], **serie_a["odds"]},
    }
    first_scope = WinamaxScraper.assess_tournament_payload(laliga)
    first_scope["scope"] = {"competition_id": "LALIGA", "category_id": "32", "tournament_id": "36"}
    state["_metadata"] = {
        "source": "winamax", "captured_at": now.isoformat(),
        "feed_integrity": "COMPLETE", "feed_diagnostics": first_scope,
    }
    detail = dict(serie_a)
    detail["_metadata"] = {"source": "winamax", "match_id": "2000", "captured_at": now.isoformat()}
    scraper = WinamaxScraper(cache_dir=tmp_path)
    scraper._football_feed_state = state
    scraper._football_feed_attempted = True
    scraper._match_cache["2000"] = detail

    kickoff = datetime.fromtimestamp(
        state["matches"]["2000"]["matchStart"], timezone.utc
    ).replace(second=0, microsecond=0)
    result = scraper.get_match_odds(
        "Home 0", "Away 0", "SERIEA", now=now,
        match_date_time=kickoff.isoformat(),
    )

    assert result["matched"] is True
    assert result["match_id"] == "2000"
    assert result["feed_integrity"] == "COMPLETE"
    assert result["diagnostics"]["feed"]["scope"]["competition_id"] == "SERIEA"

    wrong_day = scraper.get_match_odds(
        "Home 0", "Away 0", "SERIEA", now=now,
        match_date_time=(kickoff + timedelta(days=1)).isoformat(),
    )
    assert wrong_day["matched"] is False
    assert wrong_day["diagnostics"]["temporal_match_rejection"] == "kickoff_minute_mismatch"


def test_kickoff_parser_keeps_utc_and_madrid_candidates_for_legacy_naive_values():
    candidates = _kickoff_candidates_utc("01.12.2026 20:00")
    assert len(candidates) == 2
    assert {candidate.hour for candidate in candidates} == {19, 20}
    explicit = _kickoff_candidates_utc("2026-12-01T20:00:00+01:00")
    assert [candidate.isoformat() for candidate in explicit] == ["2026-12-01T19:00:00+00:00"]
    autumn_fold = _kickoff_candidates_utc("25.10.2026 02:30")
    assert len(autumn_fold) == 3  # direct UTC plus both real Madrid DST folds
    spring_gap = _kickoff_candidates_utc("29.03.2026 02:30")
    assert len(spring_gap) == 1  # only the direct UTC interpretation exists


def test_detailed_market_selection_sets_are_checked_by_market_type():
    outcomes = {str(i): {"label": label} for i, label in enumerate(("Más de 2,5", "Menos de 2,5"))}
    assert _market_has_required_selections("Total de goles", "Goles", ["0", "1"], outcomes)
    assert not _market_has_required_selections("Ambos equipos marcan", "Goles", ["0"], outcomes)
    dc = {"1": {"label": "1X"}, "2": {"label": "X2"}, "3": {"label": "12"}}
    assert _market_has_required_selections("Doble oportunidad", "Resultado", ["1", "2", "3"], dc)


def test_force_fresh_is_restricted_to_offline_and_acceptance_is_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("WINAMAX_PARTIAL_FEED_ACCEPTANCE", raising=False)
    scraper = WinamaxScraper(cache_dir=tmp_path)
    assert scraper.partial_feed_acceptance is False
    assert scraper.partial_feed_shadow is True
    with pytest.raises(ValueError, match="restricted to offline"):
        WinamaxScraper(cache_dir=tmp_path, force_fresh=True, offline=False)
    with monkeypatch.context() as without_test_context:
        without_test_context.delenv("PYTEST_CURRENT_TEST", raising=False)
        with pytest.raises(ValueError, match="restricted to offline pytest"):
            WinamaxScraper(cache_dir=tmp_path, force_fresh=True, offline=True)
    assert WinamaxScraper(cache_dir=tmp_path, force_fresh=True, offline=True).force_fresh is True


def test_partial_verified_markets_are_eligible_for_combo_engine_without_threshold_relaxation():
    predictions = []
    for i in range(2):
        predictions.append({
            "matchup": f"Home {i} vs Away {i}",
            "competition_id": "LALIGA",
            "odds_winamax": {"matched": True, "freshness": "FRESH", "is_stale": False, "feed_integrity": "PARTIAL"},
            "markets": [{
                "name": f"Verified selection {i}", "category": "1X2",
                "bookie_odd_winamax": 1.6, "model_prob": 80,
                "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True,
            }],
        })

    result = ComboBetEngine().generate_full_combos_suite(predictions)
    assert result["diagnostics"]["matches_with_odds"] == 2
    assert result["safe"]
    assert all(2.0 <= combo["combined_odd"] <= 3.0 for combo in result["safe"])

    insufficient = ComboBetEngine().generate_full_combos_suite(predictions[:1])
    assert insufficient["safe"] == []
    assert insufficient["diagnostics"]["matches_with_odds"] == 1

    stale_predictions = []
    for item in predictions:
        stale = dict(item)
        stale["odds_winamax"] = {"matched": True, "freshness": "STALE", "is_stale": True}
        stale["markets"] = [dict(market, freshness="STALE", is_stale=True) for market in item["markets"]]
        stale_predictions.append(stale)
    stale_result = ComboBetEngine().generate_full_combos_suite(stale_predictions)
    assert stale_result["safe"] == []
    assert stale_result["diagnostics"]["matches_with_odds"] == 0

