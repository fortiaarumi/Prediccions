from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from adapters.quote_refresh import (
    SNAPSHOT_SCHEMA,
    SnapshotRejected,
    atomic_write_json,
    file_sha256,
    prepare_refresh,
)


NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
CAPTURE_ID = "winamax-surebet-run-test"
RAW_REF = "sha256:event-payload"


def _match(match_id: str, home: str, away: str, jornada: int) -> dict:
    return {
        "match_id": match_id,
        "competition_id": "LALIGA",
        "date": "02.12.2026 21:00",
        "home_team": {"name": home},
        "away_team": {"name": away},
        "jornada": jornada,
        "status": "SCHEDULED",
        "prob_1": 46.0,
        "prob_x": 29.0,
        "prob_2": 25.0,
        "prob_over_25": 52.0,
        "prob_under_25": 48.0,
        "prob_btts_yes": 51.0,
        "prob_btts_no": 49.0,
        "odds_winamax": {},
        "odds_alerts": None,
        "markets": [],
        "value_bets": [],
        "match_details": {"markets_analysis": []},
    }


def _group(*, captured_at: datetime = NOW, raw_ref: str = RAW_REF) -> dict:
    selections = {
        "HOME": ("active", 2.15),
        "DRAW": ("active", 3.40),
        "AWAY": ("active", 3.75),
    }
    return {
        "capture_id": CAPTURE_ID,
        "capture_group": raw_ref,
        "raw_ref": raw_ref,
        "market_type": "1X2",
        "period": "FT",
        "line": None,
        "variant": None,
        "complete": True,
        "active_complete": True,
        "selections": {
            code: {
                "status": status,
                "freshness": "FRESH",
                "decimal_odds": odd,
                "captured_at": captured_at.isoformat(),
                "raw_ref": raw_ref,
                "snapshot_ids": [index],
            }
            for index, (code, (status, odd)) in enumerate(selections.items(), 1)
        },
    }


def _fixture(match: dict, groups: list[dict] | None = None) -> dict:
    return {
        "target_match_id": match["match_id"],
        "competition_id": match["competition_id"],
        "event_metadata_source": "validated_fixture_match",
        "source_capture_id": CAPTURE_ID,
        "provider_event_id": "72900001",
        "provider_competition": "España - LaLiga",
        "groups": groups if groups is not None else [_group()],
    }


def _totals_group(market: str, line: str, selections: dict[str, float]) -> dict:
    raw_ref = f"sha256:{market.lower()}-payload"
    return {
        "capture_id": CAPTURE_ID,
        "capture_group": raw_ref,
        "raw_ref": raw_ref,
        "market_type": market,
        "period": "FT",
        "line": line,
        "variant": market.lower().replace("_ou", ""),
        "complete": True,
        "active_complete": True,
        "selections": {
            code: {
                "status": "active",
                "freshness": "FRESH",
                "decimal_odds": odd,
                "captured_at": NOW.isoformat(),
                "raw_ref": raw_ref,
                "snapshot_ids": [index],
            }
            for index, (code, odd) in enumerate(selections.items(), 1)
        },
    }


def _snapshot(fixtures: list[dict], *, as_of: datetime = NOW, publishable: bool = True) -> dict:
    return {
        "schema": SNAPSHOT_SCHEMA,
        "bookmaker": "WINAMAX",
        "source_capture_id": CAPTURE_ID,
        "as_of": as_of.isoformat(),
        "publishable": publishable,
        "historical_replay_only": False,
        "freshness_policy": {"max_age_seconds": 7200, "max_future_skew_seconds": 300},
        "fixtures": fixtures,
    }


def _data(*matches: dict) -> dict:
    return {
        "predictions": {"LALIGA": {"matches": list(matches)}},
        "value_bets": [],
        "odds_alerts": [],
        "daily_combos": {"active_date": "2026-12-02", "by_date": {}, "available_dates": []},
        "combos": {},
    }


def test_dry_run_refreshes_copy_and_recalculates_existing_engines() -> None:
    one = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    two = _match("LALIGA_J16_C_D", "Getafe", "Osasuna", 16)
    data = _data(one, two)
    original = copy.deepcopy(data)

    proposed, plan = prepare_refresh(data, _snapshot([_fixture(one), _fixture(two)]), now=NOW)

    assert data == original
    assert plan["updated_matches"] == 2
    assert plan["writes_performed"] is False
    assert plan["combo_recalculation"]["daily_dates_recalculated"] == ["2026-12-02"]
    assert plan["combo_recalculation"]["jornades_recalculated"] == ["LALIGA:J16"]
    refreshed = proposed["predictions"]["LALIGA"]["matches"]
    assert [item["odds_1x2_winamax"] for item in refreshed] == [
        {"1": 2.15, "X": 3.4, "2": 3.75},
        {"1": 2.15, "X": 3.4, "2": 3.75},
    ]
    assert all(item["odds_winamax"]["market_groups"][0]["captured_at"] == NOW.isoformat() for item in refreshed)
    assert proposed["daily_combos"]["by_date"]["2026-12-02"]["source_capture_id"] == CAPTURE_ID


def test_jornada_recalculation_uses_all_future_matches_and_advances_active_day(monkeypatch) -> None:
    import adapters.quote_refresh as refresh

    one = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    two = _match("LALIGA_J16_C_D", "Getafe", "Osasuna", 16)
    two["date"] = "03.12.2026 21:00"
    data = _data(one, two)
    data["daily_combos"]["active_date"] = "2026-12-01"
    calls = []

    class CapturingComboEngine:
        def generate_daily_combos_suite(self, matches):
            calls.append(("daily", copy.deepcopy(matches)))
            return {"safe": [], "semi": [], "risky": [], "has_matches": True,
                    "matches_count": len(matches), "unavailable_reasons": {}, "diagnostics": {}}

        def analyze_jornada_combos(self, matches):
            calls.append(("jornada", copy.deepcopy(matches)))
            return {"safe": [], "semi": [], "risky": [], "has_matches": True,
                    "matches_count": len(matches), "unavailable_reasons": {}, "diagnostics": {}}

    monkeypatch.setattr(refresh, "ComboBetEngine", CapturingComboEngine)
    proposed, plan = prepare_refresh(data, _snapshot([_fixture(one), _fixture(two)]), now=NOW)

    assert plan["combo_recalculation"]["daily_dates_recalculated"] == ["2026-12-02"]
    assert plan["combo_recalculation"]["jornades_recalculated"] == ["LALIGA:J16"]
    assert len(next(matches for kind, matches in calls if kind == "jornada")) == 2
    assert proposed["daily_combos"]["active_date"] == "2026-12-02"


def test_winamax_combo_recalculation_excludes_other_bookmaker_markets(monkeypatch) -> None:
    import adapters.quote_refresh as refresh

    one = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    two = _match("LALIGA_J16_C_D", "Getafe", "Osasuna", 16)
    other_quote = {
        "bookie": "Bet365", "category": "1X2", "name": "1 - third-party source",
        "bookie_odd": 99.0,
    }
    one["markets"] = [copy.deepcopy(other_quote)]
    two["markets"] = [copy.deepcopy(other_quote)]
    calls = []

    class CapturingComboEngine:
        def generate_daily_combos_suite(self, matches):
            calls.append(("daily", copy.deepcopy(matches)))
            return {"safe": [], "semi": [], "risky": [], "has_matches": True,
                    "matches_count": len(matches), "unavailable_reasons": {}, "diagnostics": {}}

        def analyze_jornada_combos(self, matches):
            calls.append(("jornada", copy.deepcopy(matches)))
            return {"safe": [], "semi": [], "risky": [], "has_matches": True,
                    "matches_count": len(matches), "unavailable_reasons": {}, "diagnostics": {}}

    monkeypatch.setattr(refresh, "ComboBetEngine", CapturingComboEngine)
    proposed, plan = prepare_refresh(
        _data(one, two), _snapshot([_fixture(one), _fixture(two)]), now=NOW
    )

    assert plan["updated_matches"] == 2
    assert [kind for kind, _ in calls] == ["daily", "jornada"]
    for _, engine_matches in calls:
        assert len(engine_matches) == 2
        for match in engine_matches:
            assert len(match["markets"]) == 3
            assert all(item["bookie"] == "Winamax" for item in match["markets"])
            assert {item["source_capture_id"] for item in match["markets"]} == {CAPTURE_ID}

    # Other-bookmaker quote data remains in the displayed match record, but
    # the Winamax-only combo calculation never receives it.
    for match in proposed["predictions"]["LALIGA"]["matches"]:
        assert other_quote in match["markets"]


def test_stale_capture_is_rejected_without_updates() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    old = NOW.replace(hour=6)
    proposed, plan = prepare_refresh(
        _data(match), _snapshot([_fixture(match, [_group(captured_at=old)])]), now=NOW
    )

    assert plan["updated_matches"] == 0
    assert plan["publishable_if_applied"] is False
    assert plan["rejected_groups"] == [{
        "target_match_id": match["match_id"], "market_type": "1X2", "reason": "stale_quote"
    }]
    assert proposed["predictions"]["LALIGA"]["matches"][0]["odds_winamax"] == {}


def test_small_selection_timestamp_skew_in_one_capture_is_accepted_and_preserved() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    group = _group()
    group["selections"]["DRAW"]["captured_at"] = NOW.replace(microsecond=20_000).isoformat()
    group["selections"]["AWAY"]["captured_at"] = NOW.replace(microsecond=40_000).isoformat()
    proposed, plan = prepare_refresh(_data(match), _snapshot([_fixture(match, [group])]), now=NOW)

    assert plan["updated_matches"] == 1
    quotes = proposed["predictions"]["LALIGA"]["matches"][0]["odds_winamax"]["market_groups"][0]["selections"]
    assert quotes["HOME"]["captured_at"] == NOW.isoformat()
    assert quotes["DRAW"]["captured_at"] == NOW.replace(microsecond=20_000).isoformat()
    assert quotes["AWAY"]["captured_at"] == NOW.replace(microsecond=40_000).isoformat()


def test_different_market_responses_keep_independent_capture_times() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    first_market = _group(captured_at=NOW)
    second_market = _totals_group("GOALS_OU", "2.5", {"OVER": 2.0, "UNDER": 1.8})
    later_capture = NOW + timedelta(minutes=5)
    for selection in second_market["selections"].values():
        selection["captured_at"] = later_capture.isoformat()
    proposed, plan = prepare_refresh(
        _data(match), _snapshot([_fixture(match, [first_market, second_market])], as_of=later_capture), now=later_capture
    )

    assert plan["updated_matches"] == 1
    groups = proposed["predictions"]["LALIGA"]["matches"][0]["odds_winamax"]["market_groups"]
    by_market = {group["market_type"]: group for group in groups}
    assert by_market["1X2"]["selections"]["HOME"]["captured_at"] == NOW.isoformat()
    assert by_market["GOALS_OU"]["selections"]["OVER"]["captured_at"] == later_capture.isoformat()


def test_selection_timestamp_skew_over_one_minute_is_rejected() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    group = _group()
    group["selections"]["AWAY"]["captured_at"] = NOW.replace(minute=1, second=1).isoformat()
    _, plan = prepare_refresh(_data(match), _snapshot([_fixture(match, [group])]), now=NOW)

    assert plan["updated_matches"] == 0
    assert plan["rejected_groups"][0]["reason"] == "mixed_selection_captures"


def test_mixed_selection_raw_refs_are_rejected() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    group = _group()
    group["selections"]["AWAY"]["raw_ref"] = "other-payload"
    _, plan = prepare_refresh(_data(match), _snapshot([_fixture(match, [group])]), now=NOW)

    assert plan["updated_matches"] == 0
    assert plan["rejected_groups"][0]["reason"] == "selection_raw_ref_mismatch"


def test_newer_existing_quote_is_preserved() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    match["odds_winamax"] = {"captured_at": NOW.replace(minute=30).isoformat(), "1X2": {"1": 2.0}}
    earlier = NOW.replace(hour=9)
    proposed, plan = prepare_refresh(
        _data(match), _snapshot([_fixture(match, [_group(captured_at=earlier)])]), now=NOW
    )

    assert plan["updated_matches"] == 0
    assert plan["skipped"] == [{"target_match_id": match["match_id"], "reason": "newer_existing_quote_preserved"}]
    assert proposed["predictions"]["LALIGA"]["matches"][0]["odds_winamax"] == match["odds_winamax"]


def test_refresh_preserves_other_bookmakers_and_their_better_price() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    other_value = {"bookie": "Bet365", "match_id": match["match_id"], "ev_pct": 4.0}
    other_market = {"bookie": "Bet365", "name": "1 - Alaves", "bookie_odd": 2.8}
    match["markets"] = [other_market]
    match["value_bets"] = [other_value]
    match["match_details"]["markets_analysis"] = [{
        "category": "1X2", "selection": "1 - Alaves", "prob": 46.0,
        "best_odd": 2.8, "best_bookie": "Bet365", "ev_bet365": 4.0,
    }]
    data = _data(match)
    data["value_bets"] = [other_value]

    proposed, plan = prepare_refresh(data, _snapshot([_fixture(match)]), now=NOW)
    refreshed = proposed["predictions"]["LALIGA"]["matches"][0]

    assert plan["updated_matches"] == 1
    assert other_market in refreshed["markets"]
    assert other_value in refreshed["value_bets"]
    assert other_value in proposed["value_bets"]
    row = refreshed["match_details"]["markets_analysis"][0]
    assert row["odd_winamax"] == 2.15
    assert row["best_odd"] == 2.8
    assert row["best_bookie"] == "Bet365"


def test_absent_markets_are_not_synthesized_and_capture_must_match() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    wrong_capture = _group()
    wrong_capture["capture_id"] = "another-run"
    proposed, plan = prepare_refresh(
        _data(match), _snapshot([_fixture(match, [wrong_capture])]), now=NOW
    )

    assert plan["updated_matches"] == 0
    assert plan["rejected_groups"][0]["reason"] == "market_capture_id_mismatch"
    assert proposed["predictions"]["LALIGA"]["matches"][0]["odds_winamax"] == {}

    current, _ = prepare_refresh(_data(match), _snapshot([_fixture(match)]), now=NOW)
    odds = current["predictions"]["LALIGA"]["matches"][0]["odds_winamax"]
    assert odds["double_chance"] == {}
    assert odds["over_under_2_5"] == {}
    assert odds["btts"] == {}
    assert odds["cards"] == {}
    assert odds["corners"] == {}


def test_available_cards_market_uses_existing_probability_without_model_rerun() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    match["prob_over_cards_35"] = 55.0
    card_group = _totals_group("CARDS_OU", "3.5", {"OVER": 2.0, "UNDER": 1.9})
    proposed, plan = prepare_refresh(
        _data(match), _snapshot([_fixture(match, [_group(), card_group])]), now=NOW
    )
    refreshed = proposed["predictions"]["LALIGA"]["matches"][0]

    assert plan["updated_matches"] == 1
    assert refreshed["odds_winamax"]["cards"] == {"Over 3.5": 2.0, "Under 3.5": 1.9}
    card_bets = [item for item in refreshed["markets"] if item["category"] == "Targetes"]
    assert {item["model_prob"] for item in card_bets} == {55.0, 45.0}


def test_nonpublishable_or_replay_snapshot_cannot_update() -> None:
    match = _match("LALIGA_J16_A_B", "Alaves", "Espanyol", 16)
    _, plan = prepare_refresh(
        _data(match), _snapshot([_fixture(match)], publishable=False), now=NOW
    )
    assert plan["updated_matches"] == 0
    assert plan["publishable_if_applied"] is False

    historical = _snapshot([_fixture(match)])
    historical["historical_replay_only"] = True
    with pytest.raises(SnapshotRejected):
        prepare_refresh(_data(match), historical, now=NOW)


def test_atomic_writer_checks_original_digest(tmp_path) -> None:
    target = tmp_path / "data.json"
    target.write_text('{"before": true}\n', encoding="utf-8")
    expected = file_sha256(target)
    target.write_text('{"changed": true}\n', encoding="utf-8")

    with pytest.raises(RuntimeError, match="changed after dry-run"):
        atomic_write_json(target, {"after": True}, expected)
    assert json.loads(target.read_text(encoding="utf-8")) == {"changed": True}
