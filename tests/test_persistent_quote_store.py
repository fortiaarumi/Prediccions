from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

from adapters.persistent_quote_store import LocalWinamaxQuoteStore, choose_persisted_fallback
from adapters.quote_refresh import SNAPSHOT_SCHEMA, atomic_write_json, file_sha256, prepare_refresh


NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)


def _match(match_id: str, home_id: str, away_id: str, home: str, away: str, date: str = "02.12.2026 21:00") -> dict:
    return {
        "match_id": match_id,
        "competition_id": "LALIGA",
        "date": date,
        "home_team": {"id": home_id, "name": home, "short_name": home},
        "away_team": {"id": away_id, "name": away, "short_name": away},
        "jornada": 16,
        "status": "SCHEDULED",
        "prob_1": 60.0,
        "prob_x": 25.0,
        "prob_2": 15.0,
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


def _data() -> dict:
    one = _match("LALIGA_J16_A_B", "A", "B", "Alaves", "Espanyol")
    two = _match("LALIGA_J16_C_D", "C", "D", "Getafe", "Osasuna", "03.12.2026 21:00")
    return {
        "predictions": {"LALIGA": {"jornada": 16, "active_jornada": 16, "matches": [one, two]}},
        "value_bets": [],
        "odds_alerts": [],
        "daily_combos": {"active_date": "2026-12-01", "by_date": {}, "available_dates": []},
        "combos": {},
    }


def _group(capture_id: str, captured_at: datetime, price: float = 2.15, raw_ref: str | None = None) -> dict:
    raw_ref = raw_ref or f"payload:{capture_id}"
    selections = {"HOME": price, "DRAW": 3.40, "AWAY": 3.75}
    return {
        "capture_id": capture_id,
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
                "status": "active",
                "freshness": "FRESH",
                "decimal_odds": odd,
                "captured_at": (captured_at + timedelta(microseconds=index)).isoformat(),
                "raw_ref": raw_ref,
                "snapshot_ids": [index],
            }
            for index, (code, odd) in enumerate(selections.items(), 1)
        },
    }


def _snapshot(data: dict, capture_id: str, run_id: int, captured_at: datetime,
              target_ids: list[str] | None = None, price: float = 2.15) -> dict:
    target_ids = target_ids or [m["match_id"] for m in data["predictions"]["LALIGA"]["matches"]]
    by_id = {m["match_id"]: m for m in data["predictions"]["LALIGA"]["matches"]}
    fixtures = []
    for target_id in target_ids:
        match = by_id[target_id]
        fixtures.append({
            "target_match_id": target_id,
            "competition_id": "LALIGA",
            "home_team": copy.deepcopy(match["home_team"]),
            "away_team": copy.deepcopy(match["away_team"]),
            "date": match["date"],
            "jornada": match["jornada"],
            "event_metadata_source": "validated_fixture_match",
            "source_capture_id": capture_id,
            "provider_event_id": f"provider-{target_id}",
            "groups": [_group(capture_id, captured_at, price)],
        })
    return {
        "schema": SNAPSHOT_SCHEMA,
        "bookmaker": "WINAMAX",
        "source_capture_id": capture_id,
        "as_of": captured_at.isoformat(),
        "publishable": True,
        "historical_replay_only": False,
        "freshness_policy": {"max_age_seconds": 7200, "max_future_skew_seconds": 300},
        "source": {
            "kind": "surebetmonitor_sqlite_run",
            "run_id": run_id,
            "started_at": captured_at.isoformat(),
            "finished_at": (captured_at + timedelta(seconds=2)).isoformat(),
            "status": "ok",
            "events_seen": len(fixtures),
            "records_saved": len(fixtures) * 3,
        },
        "fixtures": fixtures,
    }


def _store(tmp_path, data: dict) -> LocalWinamaxQuoteStore:
    target = tmp_path / "data.json"
    target.write_text(__import__("json").dumps(data), encoding="utf-8")
    return LocalWinamaxQuoteStore(tmp_path / "quotes.sqlite3", target_data=target)


def test_persistent_store_is_idempotent_and_newest_group_wins_without_deleting_absent_market(tmp_path) -> None:
    data = _data()
    store = _store(tmp_path, data)
    first = _snapshot(data, "capture-1", 1, NOW)
    assert store.persist_snapshot(first, data, now=NOW)["inserted"] is True

    # A newer capture updates only one fixture. The absent second fixture keeps
    # its earlier group until that group's own two-hour expiry.
    second_at = NOW + timedelta(minutes=10)
    second = _snapshot(data, "capture-2", 2, second_at, ["LALIGA_J16_A_B"], price=2.55)
    assert store.persist_snapshot(second, data, now=second_at)["inserted"] is True

    # Rebuilding the same run with a new report as_of is idempotent.
    repeated = copy.deepcopy(first)
    repeated["as_of"] = (NOW + timedelta(minutes=11)).isoformat()
    assert store.persist_snapshot(repeated, data, now=NOW + timedelta(minutes=11))["duplicate"] is True

    effective = store.effective_snapshot(data, now=NOW + timedelta(minutes=11))
    assert set(effective["source_capture_ids"]) == {"capture-1", "capture-2"}
    proposed, plan = prepare_refresh(data, effective, now=NOW + timedelta(minutes=11))
    assert plan["updated_matches"] == 2
    refreshed = {m["match_id"]: m for m in proposed["predictions"]["LALIGA"]["matches"]}
    assert refreshed["LALIGA_J16_A_B"]["odds_1x2_winamax"]["1"] == 2.55
    assert refreshed["LALIGA_J16_C_D"]["odds_1x2_winamax"]["1"] == 2.15
    assert refreshed["LALIGA_J16_A_B"]["odds_winamax"]["source_capture_id"] == "capture-2"
    assert plan["combo_recalculation"]["daily_dates_recalculated"] == ["2026-12-02"]
    assert plan["combo_recalculation"]["jornades_recalculated"] == ["LALIGA:J16"]
    assert store.state()["captures"] == 2


def test_older_capture_cannot_replace_newer_and_expired_capture_is_not_eligible(tmp_path) -> None:
    data = _data()
    store = _store(tmp_path, data)
    newest_at = NOW + timedelta(minutes=10)
    store.persist_snapshot(_snapshot(data, "newer", 10, newest_at, ["LALIGA_J16_A_B"], 2.65), data, now=newest_at)
    old_at = NOW + timedelta(minutes=5)
    store.persist_snapshot(_snapshot(data, "older", 11, old_at, ["LALIGA_J16_A_B"], 1.90), data, now=newest_at)

    lookup = store.lookup_odds("LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00", now=newest_at)
    assert lookup is not None
    assert lookup["1X2"]["1"] == 2.65
    assert lookup["source_capture_id"] == "newer"

    expired_at = newest_at + timedelta(seconds=7201)
    assert store.lookup_odds("LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00", now=expired_at) is None
    effective = store.effective_snapshot(data, now=expired_at)
    assert effective["fixtures"] == []


def test_explicit_suspension_withdraws_market_but_payload_failure_preserves_fresh_import(tmp_path) -> None:
    data = _data()
    store = _store(tmp_path, data)
    first = _snapshot(data, "capture-active", 20, NOW)
    store.persist_snapshot(first, data, now=NOW)
    imported = store.lookup_odds("LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00", now=NOW)
    assert imported is not None

    invalid_direct_payload = {
        "matched": False,
        "lookup_status": "SOURCE_UNAVAILABLE",
        "fetch_status": "INVALID_PAYLOAD",
        "fetch_error": "INVALID_PAYLOAD",
        "diagnostics": {},
    }
    retained = choose_persisted_fallback(invalid_direct_payload, imported)
    assert retained is not None
    assert retained["source_capture_id"] == "capture-active"
    assert retained["freshness"] == "FRESH"
    assert retained["diagnostics"]["latest_direct_attempt"]["fetch_status"] == "INVALID_PAYLOAD"

    # A later valid capture explicitly marks the market suspended. It blocks
    # fallback to the still-fresh active group; the other fixture proves that
    # this capture itself is valid and does not clear unrelated markets.
    later = _snapshot(data, "capture-suspend", 21, NOW + timedelta(minutes=2), ["LALIGA_J16_A_B"])
    group = later["fixtures"][0]["groups"][0]
    group["status"] = "suspended"
    group["active_complete"] = False
    group["selections"]["DRAW"]["status"] = "suspended"
    later["fixtures"].append(_snapshot(data, "capture-suspend", 21, NOW + timedelta(minutes=2), ["LALIGA_J16_C_D"])["fixtures"][0])
    store.persist_snapshot(later, data, now=NOW + timedelta(minutes=2))
    effective = store.effective_snapshot(data, now=NOW + timedelta(minutes=2))
    assert [item["target_match_id"] for item in effective["fixtures"]] == ["LALIGA_J16_C_D"]
    assert store.lookup_odds("LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00", now=NOW + timedelta(minutes=2)) is None


def test_persist_export_daily_invalid_payload_and_expiry_are_coherent(tmp_path, monkeypatch) -> None:
    import json
    import adapters.quote_refresh as refresh

    class SixComboEngine:
        @staticmethod
        def _suite(matches):
            combo = {"legs": [{"matchup": "Alaves vs Espanyol", "bookie_odd": 2.15,
                               "bookie_odd_winamax": 2.15, "model_prob": 46.0,
                               "name": "1 - Alaves"}], "combined_odd": 2.15}
            return {"safe": [copy.deepcopy(combo), copy.deepcopy(combo)],
                    "semi": [copy.deepcopy(combo), copy.deepcopy(combo)],
                    "risky": [copy.deepcopy(combo), copy.deepcopy(combo)],
                    "has_matches": bool(matches), "matches_count": len(matches),
                    "unavailable_reasons": {}, "diagnostics": {}}

        def generate_daily_combos_suite(self, matches):
            return self._suite(matches)

        def analyze_jornada_combos(self, matches):
            return self._suite(matches)

        @staticmethod
        def calculate_winamax_booster(_legs_count):
            return 0

    monkeypatch.setattr(refresh, "ComboBetEngine", SixComboEngine)

    data = _data()
    store = _store(tmp_path, data)
    first = _snapshot(data, "capture-durable", 25, NOW)
    stored = store.persist_snapshot(first, data, now=NOW)
    assert stored["inserted"] is True

    effective = store.effective_snapshot(data, now=NOW)
    projected, plan = prepare_refresh(data, effective, now=NOW)
    assert plan["updated_matches"] == 2
    assert plan["value_bets_after_refresh"] > 0
    assert plan["combo_recalculation"]["daily_recommendations_generated"] == {"2026-12-02": 6}
    target = store.target_data
    old_digest = file_sha256(target)
    atomic_write_json(target, projected, old_digest)
    generation = effective["store_generation"]
    store.mark_exported(file_sha256(target), generation=generation, now=NOW)
    assert store.state()["pending_export"] is False

    # This represents the daily scraper's invalid-payload response. The
    # ordinary exporter path receives the persisted fresh match with the
    # failed direct attempt retained in diagnostics.
    invalid_payload = {
        "matched": False,
        "lookup_status": "SOURCE_UNAVAILABLE",
        "fetch_status": "INVALID_PAYLOAD",
        "fetch_error": "INVALID_PAYLOAD",
        "diagnostics": {},
    }
    imported = store.lookup_odds(
        "LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00", now=NOW + timedelta(minutes=1)
    )
    daily_odds = choose_persisted_fallback(invalid_payload, imported)
    assert daily_odds is not None
    assert daily_odds["source_capture_id"] == "capture-durable"
    assert daily_odds["diagnostics"]["latest_direct_attempt"]["fetch_status"] == "INVALID_PAYLOAD"
    on_disk = json.loads(target.read_text(encoding="utf-8"))
    on_disk_match = on_disk["predictions"]["LALIGA"]["matches"][0]
    assert on_disk_match["odds_1x2_winamax"]["1"] == 2.15
    assert on_disk_match["odds_winamax"]["source_capture_id"] == "capture-durable"

    expired = NOW + timedelta(seconds=7201)
    assert store.lookup_odds(
        "LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00", now=expired
    ) is None
    assert choose_persisted_fallback(invalid_payload, None) == invalid_payload


def test_daily_refresh_consumes_persisted_capture_and_a_newer_valid_capture_replaces_it(tmp_path) -> None:
    data = _data()
    store = _store(tmp_path, data)
    first = _snapshot(data, "capture-31", 31, NOW)
    store.persist_snapshot(first, data, now=NOW)

    effective = store.effective_snapshot(data, now=NOW)
    assert effective["store_generation"] == 1
    first_export, first_plan = prepare_refresh(data, effective, now=NOW)
    assert first_plan["updated_matches"] == 2
    assert first_plan["value_bets_after_refresh"] > 0
    assert first_plan["combo_recalculation"]["daily_dates_recalculated"] == ["2026-12-02"]
    assert first_plan["combo_recalculation"]["jornades_recalculated"] == ["LALIGA:J16"]
    assert first_export["predictions"]["LALIGA"]["matches"][0]["odds_winamax"]["freshness"] == "FRESH"

    second_at = NOW + timedelta(minutes=8)
    second = _snapshot(data, "capture-32", 32, second_at, price=2.80)
    store.persist_snapshot(second, data, now=second_at)
    frozen_lookup = store.lookup_odds(
        "LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00",
        now=second_at, validated_snapshot=effective,
    )
    assert frozen_lookup is not None
    assert frozen_lookup["1X2"]["1"] == 2.15
    newest = store.effective_snapshot(data, now=second_at)
    assert newest["store_generation"] == 2
    second_export, second_plan = prepare_refresh(data, newest, now=second_at)
    assert second_plan["updated_matches"] == 2
    assert second_export["predictions"]["LALIGA"]["matches"][0]["odds_1x2_winamax"]["1"] == 2.80
    assert second_export["predictions"]["LALIGA"]["matches"][0]["odds_winamax"]["source_capture_id"] == "capture-32"

    after_expiry = second_at + timedelta(seconds=7201)
    invalid = {"matched": False, "lookup_status": "SOURCE_UNAVAILABLE", "fetch_status": "INVALID_PAYLOAD"}
    assert store.lookup_odds("LALIGA", "Alaves", "Espanyol", "02.12.2026 21:00", now=after_expiry) is None
    assert choose_persisted_fallback(invalid, None) == invalid


def test_one_command_run_detection_chooses_latest_success_and_refuses_active(tmp_path) -> None:
    import sqlite3

    from scripts.refresh_winamax_quotes import latest_successful_run

    database = tmp_path / "surebetmonitor.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE scraper_runs (id INTEGER PRIMARY KEY, bookmaker TEXT, started_at TEXT, "
            "finished_at TEXT, status TEXT, events_seen INTEGER, records_saved INTEGER, error TEXT)"
        )
        connection.executemany(
            "INSERT INTO scraper_runs VALUES (?,?,?,?,?,?,?,?)",
            [
                (1, "winamax", "a", "b", "ok", 10, 30, None),
                (2, "bet365", "a", "b", "ok", 20, 40, None),
                (3, "winamax", "c", "d", "error", 5, 0, "network"),
                (4, "winamax", "e", "f", "ok", 12, 36, None),
            ],
        )
    assert latest_successful_run(database)["id"] == 4
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO scraper_runs VALUES (?,?,?,?,?,?,?,?)",
            (5, "winamax", "g", None, "running", 0, 0, None),
        )
    import pytest
    with pytest.raises(RuntimeError, match="still active"):
        latest_successful_run(database)
