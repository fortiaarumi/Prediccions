"""Tests integrals de correcció de quotes Winamax, diversificació de combinades i persistència SQLite."""
from __future__ import annotations

import copy
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from adapters.quote_refresh import (
    SNAPSHOT_SCHEMA,
    persist_refreshed_combos_to_db,
    prepare_refresh,
)
from daily_runner import MADRID_TZ, should_generate_league_combos
from database.db_manager import DatabaseManager
from engine.combo_bet_engine import (
    ComboBetEngine,
    INTERVAL_RISKY,
    INTERVAL_SAFE,
    INTERVAL_SEMI,
)
from engine.combo_tracker import ComboTracker
from engine.jornada_predictor import JornadaPredictor
from engine.web_data_exporter import WebDataExporter
from scraper.winamax_scraper import WinamaxScraper, _market_has_required_selections
from scripts.refresh_winamax_quotes import _load_frozen_combos_from_db


FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


# =============================================================================
# 1. PARSEIG COMPLET DE WINAMAX (DOUBLE CHANCE + TARGETES + BETTYPECATEGORY)
# =============================================================================


def test_winamax_real_fixture_extracts_double_chance_and_all_card_lines(tmp_path) -> None:
    payload = json.loads((FIXTURE_DIR / "winamax_match_71945378.json").read_text(encoding="utf-8"))
    payload["_metadata"] = {
        "source": "winamax",
        "sport_id": "1",
        "feed_scope": "football",
        "captured_at": NOW.isoformat(),
    }
    (tmp_path / "winamax_cache_sport_1.json").write_text(json.dumps(payload), encoding="utf-8")
    (tmp_path / "winamax_match_71945378.json").write_text(json.dumps(payload), encoding="utf-8")

    scraper = WinamaxScraper(offline=True, cache_dir=tmp_path)
    odds = scraper.get_match_odds("Lecce", "Génova", competition_id="SERIEA", now=NOW + timedelta(minutes=5))

    assert odds["matched"] is True
    assert odds["1X2"] == {"1": 3.15, "X": 3.0, "2": 2.35}
    assert odds["double_chance"] == {"1X": 1.6, "12": 1.42, "X2": 1.37}
    assert odds["over_under_2_5"]["over"] == 2.4
    assert odds["over_under_2_5"]["under"] == 1.56
    assert odds["btts"]["yes"] == 2.0
    assert odds["btts"]["no"] == 1.78
    assert "Over 3.5 Targetes" in odds["cards"]
    assert "Under 3.5 Targetes" in odds["cards"]
    assert "Over 4.5 Targetes" in odds["cards"]
    assert "Under 4.5 Targetes" in odds["cards"]
    assert "Over 5.5 Targetes" in odds["cards"]
    assert "Under 5.5 Targetes" in odds["cards"]
    assert odds["cards"]["Targeta Vermella (Sí)"] == 3.9
    assert len(odds["corners"]) >= 6


def test_winamax_double_chance_reversed_home_away_swaps_1x_and_x2(tmp_path) -> None:
    payload = json.loads((FIXTURE_DIR / "winamax_match_71945378.json").read_text(encoding="utf-8"))
    payload["_metadata"] = {
        "source": "winamax",
        "sport_id": "1",
        "feed_scope": "football",
        "captured_at": NOW.isoformat(),
    }
    (tmp_path / "winamax_cache_sport_1.json").write_text(json.dumps(payload), encoding="utf-8")
    (tmp_path / "winamax_match_71945378.json").write_text(json.dumps(payload), encoding="utf-8")

    scraper = WinamaxScraper(offline=True, cache_dir=tmp_path)
    # Inversió deliberada de local/visitant respecte al proveïdor
    odds = scraper.get_match_odds("Génova", "Lecce", competition_id="SERIEA", now=NOW + timedelta(minutes=5))

    assert odds["matched"] is True
    assert odds["1X2"] == {"1": 2.35, "X": 3.0, "2": 3.15}
    assert odds["double_chance"] == {"1X": 1.37, "12": 1.42, "X2": 1.6}


def test_market_has_required_selections_supports_spanish_double_chance_and_rejects_incomplete() -> None:
    spanish_dc = {
        "100": {"code": "9", "label": "Lecce o empate"},
        "101": {"code": "10", "label": "Lecce o  Génova"},
        "102": {"code": "11", "label": "Génova o empate"},
    }
    assert _market_has_required_selections("Doble oportunidad", "Resultado", ["100", "101", "102"], spanish_dc) is True
    assert _market_has_required_selections("Doble oportunidad", "Resultado", ["100", "101"], spanish_dc) is False

    # Sense codis numèrics però amb etiquetes espanyoles completes
    labels_only = {
        "100": {"label": "Betis o empate"},
        "101": {"label": "Betis o Sevilla"},
        "102": {"label": "Sevilla o empate"},
    }
    assert _market_has_required_selections("Doble oportunidad", "Resultado", ["100", "101", "102"], labels_only) is True


# =============================================================================
# 2. OPTIMITZACIÓ I DIVERSIFICACIÓ DE COMBINADES (TRADE-OFF DE PROBABILITAT)
# =============================================================================


def _make_pool_with_n_matches(n: int) -> list[dict]:
    matches = []
    for i in range(1, n + 1):
        # Lleugera variació entre partits perquè hi hagi alternatives molt properes
        base_dc_p = 79.0 - (i % 4) * 0.8
        base_win_p = 53.0 - (i % 3) * 0.7
        base_ou_p = 44.0 - (i % 4) * 0.6
        base_hi_p = 32.0 - (i % 3) * 0.5
        matches.append({
            "match_id": f"M{i}",
            "matchup": f"EquipA{i} vs EquipB{i}",
            "competition_id": "LALIGA" if i % 2 else "PREMIER",
            "markets": [
                {"name": f"1X - EquipA{i} o Empat", "category": "Doble Oportunitat", "bookie_odd": 1.28, "model_prob": base_dc_p, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": f"1 - Victòria EquipA{i}", "category": "1X2", "bookie_odd": 1.85, "model_prob": base_win_p, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": "Més de 2.5 Gols", "category": "Gols", "bookie_odd": 2.35, "model_prob": base_ou_p, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": "X - Empat", "category": "1X2", "bookie_odd": 3.40, "model_prob": base_hi_p, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
            ],
        })
    return matches


def test_jornada_six_combos_respects_intervals_and_soft_usage_cap() -> None:
    engine = ComboBetEngine()
    matches = _make_pool_with_n_matches(10)

    suite = engine.analyze_jornada_combos(matches)
    assert len(suite["safe"]) == 2
    assert len(suite["semi"]) == 2
    assert len(suite["risky"]) == 2
    assert suite["optimization"]["diversification"]["mode"] == "standard"

    usage = Counter()
    for cat, (q_min, q_max) in (("safe", INTERVAL_SAFE), ("semi", INTERVAL_SEMI), ("risky", INTERVAL_RISKY)):
        assert suite[cat][0]["combined_prob_exact"] >= suite[cat][1]["combined_prob_exact"]
        for combo in suite[cat]:
            assert q_min <= combo["combined_odd"] <= q_max
            for leg in combo["legs"]:
                usage[engine._get_leg_key(leg)] += 1

    # Amb 10 partits equilibrats, el topall suau de 2 usos per selecció s'ha de respectar
    assert max(usage.values()) <= 2, f"Selecció repetida >2 cops amb 10 partits disponibles: {usage.most_common(3)}"


def test_diversification_avoids_repeat_for_marginal_gain_but_allows_repeat_against_probability_collapse() -> None:
    engine = ComboBetEngine()

    # Escenari A: repetir M1 a SAFE #2 només aporta ~2% més de probabilitat que fer M3+M4 -> ha d'evitar repetir
    marginal_matches = [
        {"match_id": "M1", "matchup": "A1 vs B1", "markets": [{"name": "1 - A1", "category": "1X2", "bookie_odd": 1.50, "model_prob": 72.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M2", "matchup": "A2 vs B2", "markets": [{"name": "1 - A2", "category": "1X2", "bookie_odd": 1.50, "model_prob": 71.5, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M3", "matchup": "A3 vs B3", "markets": [{"name": "1 - A3", "category": "1X2", "bookie_odd": 1.50, "model_prob": 70.8, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M4", "matchup": "A4 vs B4", "markets": [{"name": "1 - A4", "category": "1X2", "bookie_odd": 1.50, "model_prob": 70.5, "bookie": "Winamax", "is_verified": True}]},
    ]
    c1, c2 = engine.find_pair_safe(marginal_matches, diversify=True, global_counts={})
    legs1 = {l["match_id"] for l in c1["legs"]}
    legs2 = {l["match_id"] for l in c2["legs"]}
    assert legs1 == {"M1", "M2"}
    # M3+M4 (0.708*0.705 = 0.499) vs M1+M3 (0.720*0.708 = 0.5098, +2.1% marginal) -> tria M3+M4 sense repetir M1!
    assert legs2 == {"M3", "M4"}, f"Havia d'evitar repetir M1 per un guany marginal, però ha triat {legs2}"

    # Escenari B: evitar repetir M1 desploma la probabilitat (M3+M4 = 40%*40% = 16% vs M1+M3 = 85%*40% = 34%) -> ha de repetir M1!
    collapse_matches = [
        {"match_id": "M1", "matchup": "A1 vs B1", "markets": [{"name": "1 - A1", "category": "1X2", "bookie_odd": 1.50, "model_prob": 85.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M2", "matchup": "A2 vs B2", "markets": [{"name": "1 - A2", "category": "1X2", "bookie_odd": 1.50, "model_prob": 80.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M3", "matchup": "A3 vs B3", "markets": [{"name": "1 - A3", "category": "1X2", "bookie_odd": 1.50, "model_prob": 40.0, "bookie": "Winamax", "is_verified": True}]},
        {"match_id": "M4", "matchup": "A4 vs B4", "markets": [{"name": "1 - A4", "category": "1X2", "bookie_odd": 1.50, "model_prob": 40.0, "bookie": "Winamax", "is_verified": True}]},
    ]
    c1_b, c2_b = engine.find_pair_safe(collapse_matches, diversify=True, global_counts={})
    legs1_b = {l["match_id"] for l in c1_b["legs"]}
    legs2_b = {l["match_id"] for l in c2_b["legs"]}
    assert legs1_b == {"M1", "M2"}
    assert "M1" in legs2_b, f"Havia de repetir M1 per evitar un desplom de probabilitat, però ha triat {legs2_b}"


def test_daily_combos_with_five_or_fewer_matches_uses_relaxed_mode_and_builds_six_combos() -> None:
    engine = ComboBetEngine()
    # 4 partits del dia (<= 5): ha de generar 6 combinades (2x ~2, 2x ~10, 2x ~30) en mode relaxat
    four_matches = [
        {
            "match_id": f"D{i}",
            "matchup": f"Local{i} vs Visitant{i}",
            "competition_id": "CHAMPIONSHIP",
            "date": "08.12.2026 20:45",
            "markets": [
                {"name": f"1X - Local{i} o Empat", "category": "Doble Oportunitat", "bookie_odd": 1.48, "model_prob": 71.0 - i, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": f"1 - Victòria Local{i}", "category": "1X2", "bookie_odd": 2.15, "model_prob": 49.0 - i, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": "X - Empat", "category": "1X2", "bookie_odd": 3.15, "model_prob": 31.0 - i * 0.5, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
                {"name": f"2 - Victòria Visitant{i}", "category": "1X2", "bookie_odd": 5.50, "model_prob": 20.0 - i * 0.5, "bookie": "Winamax", "provenance": "WINAMAX", "is_verified": True},
            ],
        }
        for i in range(1, 5)
    ]

    suite = engine.generate_daily_combos_suite(four_matches)
    assert suite["optimization"]["diversification"]["mode"] == "relaxed_daily"
    assert suite["optimization"]["diversification"]["cap_exceeded_repeat_factor"] == 1.0
    assert len(suite["safe"]) == 2
    assert len(suite["semi"]) == 2
    assert len(suite["risky"]) == 2
    for cat, (q_min, q_max) in (("safe", INTERVAL_SAFE), ("semi", INTERVAL_SEMI), ("risky", INTERVAL_RISKY)):
        for combo in suite[cat]:
            assert q_min <= combo["combined_odd"] <= q_max


def test_combo_extraction_does_not_truncate_markets_to_value_bets_only() -> None:
    engine = ComboBetEngine()
    match = {
        "match_id": "LALIGA_J16_RMA_GET",
        "matchup": "Real Madrid vs Getafe",
        "competition_id": "LALIGA",
        "prob_1": 74.0,
        "prob_x": 16.0,
        "prob_2": 10.0,
        "odds_winamax": {
            "matched": True,
            "freshness": "FRESH",
            "is_stale": False,
            "1X2": {"1": 1.32, "X": 5.2, "2": 10.0},
            "double_chance": {"1X": 1.12, "12": 1.16, "X2": 3.2},
        },
        # Només el visitant té +EV, però per a combinades cal veure també el favorit 1 i 1X!
        "value_bets": [
            {"name": "2 - Victòria Getafe", "category": "1X2", "bookie_odd": 10.0, "bookie_odd_winamax": 10.0, "model_prob": 12.0, "bookie": "Winamax", "is_verified": True}
        ],
    }

    extracted = engine._extract_all_match_markets([match])
    assert len(extracted) == 1
    names = {m["name"] for m in extracted[0]["markets"]}
    assert "1 - Victòria Real Madrid" in names
    assert "1X - Real Madrid o Empat" in names


# =============================================================================
# 3. PERSISTÈNCIA SQLITE, IMMUTABILITAT CONGELADA I REINTENT AMB 0 COMBINADES
# =============================================================================


def _build_temp_laliga_db(tmp_path: Path) -> tuple[Path, DatabaseManager]:
    db_path = tmp_path / "laliga.db"
    db = DatabaseManager(db_path=str(db_path))
    db.seed_initial_data()
    with db.get_connection() as conn:
        conn.execute("INSERT OR REPLACE INTO teams (id, name, short_name) VALUES ('ALA', 'Alaves', 'ALA')")
        conn.execute("INSERT OR REPLACE INTO teams (id, name, short_name) VALUES ('ESP', 'Espanyol', 'ESP')")
        conn.execute("INSERT OR REPLACE INTO teams (id, name, short_name) VALUES ('GET', 'Getafe', 'GET')")
        conn.execute("INSERT OR REPLACE INTO teams (id, name, short_name) VALUES ('OSA', 'Osasuna', 'OSA')")
        conn.execute(
            "INSERT OR REPLACE INTO matches (id, competition_id, season, jornada, date_time, home_team_id, away_team_id, status) "
            "VALUES ('LALIGA_J16_ALA_ESP', 'LALIGA', '2026-2027', 16, '08.12.2026 21:00', 'ALA', 'ESP', 'SCHEDULED')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO matches (id, competition_id, season, jornada, date_time, home_team_id, away_team_id, status) "
            "VALUES ('LALIGA_J16_GET_OSA', 'LALIGA', '2026-2027', 16, '08.12.2026 21:00', 'GET', 'OSA', 'SCHEDULED')"
        )
        conn.commit()
    return db_path, db


def _refresh_data_fixture() -> dict:
    def _m(mid: str, hid: str, hname: str, aid: str, aname: str) -> dict:
        return {
            "match_id": mid,
            "competition_id": "LALIGA",
            "date": "08.12.2026 21:00",
            "home_team": {"id": hid, "name": hname, "short_name": hid},
            "away_team": {"id": aid, "name": aname, "short_name": aid},
            "jornada": 16,
            "status": "SCHEDULED",
            "prob_1": 62.0,
            "prob_x": 23.0,
            "prob_2": 15.0,
            "prob_over_25": 52.0,
            "prob_under_25": 48.0,
            "prob_btts_yes": 50.0,
            "prob_btts_no": 50.0,
            "odds_winamax": {},
            "markets": [],
            "value_bets": [],
            "match_details": {"markets_analysis": []},
        }

    return {
        "predictions": {
            "LALIGA": {
                "jornada": 16,
                "active_jornada": 16,
                "matches": [
                    _m("LALIGA_J16_ALA_ESP", "ALA", "Alaves", "ESP", "Espanyol"),
                    _m("LALIGA_J16_GET_OSA", "GET", "Getafe", "OSA", "Osasuna"),
                ],
            }
        },
        "value_bets": [],
        "odds_alerts": [],
        "daily_combos": {"active_date": "2026-12-08", "by_date": {}, "available_dates": []},
        "combos": {},
    }


def _make_refresh_snapshot(capture_id: str, captured_at: datetime, home_odd: float = 1.55) -> dict:
    raw_ref = f"sha256:{capture_id}"

    def _fix(mid: str, pid: str) -> dict:
        return {
            "target_match_id": mid,
            "competition_id": "LALIGA",
            "event_metadata_source": "validated_fixture_match",
            "source_capture_id": capture_id,
            "provider_event_id": pid,
            "provider_competition": "España - LaLiga",
            "groups": [{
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
                    "HOME": {"status": "active", "freshness": "FRESH", "decimal_odds": home_odd, "captured_at": captured_at.isoformat(), "raw_ref": raw_ref, "snapshot_ids": [1]},
                    "DRAW": {"status": "active", "freshness": "FRESH", "decimal_odds": 3.40, "captured_at": captured_at.isoformat(), "raw_ref": raw_ref, "snapshot_ids": [2]},
                    "AWAY": {"status": "active", "freshness": "FRESH", "decimal_odds": 5.50, "captured_at": captured_at.isoformat(), "raw_ref": raw_ref, "snapshot_ids": [3]},
                },
            }],
        }

    return {
        "schema": SNAPSHOT_SCHEMA,
        "bookmaker": "WINAMAX",
        "source_capture_id": capture_id,
        "as_of": captured_at.isoformat(),
        "publishable": True,
        "historical_replay_only": False,
        "freshness_policy": {"max_age_seconds": 7200, "max_future_skew_seconds": 300},
        "fixtures": [
            _fix("LALIGA_J16_ALA_ESP", "80001"),
            _fix("LALIGA_J16_GET_OSA", "80002"),
        ],
    }


def test_refresh_persists_combos_to_sqlite_preserves_frozen_on_new_quotes_and_settles(tmp_path) -> None:
    db_path, db = _build_temp_laliga_db(tmp_path)
    data = _refresh_data_fixture()

    # 1. Primer refresc (cap combinada congelada encara) -> genera i desa a laliga.db
    snap_1 = _make_refresh_snapshot("cap-1", NOW, home_odd=1.55)
    frozen_days_0, frozen_rounds_0 = _load_frozen_combos_from_db(db_path)
    assert frozen_days_0 == set()
    assert frozen_rounds_0 == set()

    proposed_1, plan_1 = prepare_refresh(
        data, snap_1, now=NOW,
        frozen_daily_dates=frozen_days_0,
        frozen_jornadas=frozen_rounds_0,
    )
    persisted_1 = persist_refreshed_combos_to_db(proposed_1, plan_1, db)
    assert persisted_1["daily_saved"] >= 1
    assert persisted_1["jornada_saved"] >= 1

    saved_daily_before = db.get_daily_combos_for_date("2026-12-08")
    saved_league_before = db.get_combos_for_jornada("LALIGA", 16)
    assert len(saved_daily_before) >= 1
    assert len(saved_league_before) >= 1
    original_daily_safe = next(c for c in saved_daily_before if "SAFE" in c["profile"].upper())
    original_league_safe = next(c for c in saved_league_before if "SAFE" in c["profile"].upper())
    original_daily_odd = original_daily_safe["combined_odd"]
    original_league_odd = original_league_safe["combined_odd"]

    # 2. Segon refresc oportunista (quotes canvien a 1.68) -> actualitza quotes però NO toca combinades congelades!
    later = NOW + timedelta(minutes=15)
    snap_2 = _make_refresh_snapshot("cap-2", later, home_odd=1.68)
    frozen_days_1, frozen_rounds_1 = _load_frozen_combos_from_db(db_path)
    assert "2026-12-08" in frozen_days_1
    assert ("LALIGA", "16") in frozen_rounds_1

    proposed_2, plan_2 = prepare_refresh(
        proposed_1, snap_2, now=later,
        frozen_daily_dates=frozen_days_1,
        frozen_jornadas=frozen_rounds_1,
    )
    assert plan_2["updated_matches"] == 2
    assert proposed_2["predictions"]["LALIGA"]["matches"][0]["odds_1x2_winamax"]["1"] == 1.68
    assert "2026-12-08" in plan_2["combo_recalculation"]["daily_dates_preserved_frozen"]
    assert "LALIGA:J16" in plan_2["combo_recalculation"]["jornades_preserved_frozen"]
    assert proposed_2["daily_combos"]["by_date"]["2026-12-08"]["safe"][0]["combined_odd"] == original_daily_odd
    assert proposed_2["combos"]["LALIGA"]["by_jornada"]["16"]["safe"][0]["combined_odd"] == original_league_odd

    persisted_2 = persist_refreshed_combos_to_db(proposed_2, plan_2, db)
    assert persisted_2["daily_saved"] == 0
    assert persisted_2["jornada_saved"] == 0
    assert next(c for c in db.get_daily_combos_for_date("2026-12-08") if "SAFE" in c["profile"].upper())["combined_odd"] == original_daily_odd
    assert next(c for c in db.get_combos_for_jornada("LALIGA", 16) if "SAFE" in c["profile"].upper())["combined_odd"] == original_league_odd

    # 3. Exportació posterior (simulant GitHub Actions sense Winamax) preserva combinades des de laliga.db
    exporter = WebDataExporter(db=db)
    league_suite_after_export = exporter.get_full_combos_suite([], "LALIGA", 16)
    assert len(league_suite_after_export["safe"]) >= 1
    assert league_suite_after_export["safe"][0]["combined_odd"] == original_league_odd

    # 4. Liquidació al Recompte de Diners (ComboTracker) quan acaben els partits
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE matches SET status='FINISHED', home_goals=2, away_goals=0 "
            "WHERE id IN ('LALIGA_J16_ALA_ESP', 'LALIGA_J16_GET_OSA')"
        )
        conn.commit()
    tracker = ComboTracker(db=db)
    evaluated = tracker.evaluate_all_pending_combos()
    assert len(evaluated) >= 2
    assert any(ev["status"] in ("WON", "LOST") for ev in evaluated)


def test_zero_generated_league_combos_does_not_lock_out_retries() -> None:
    """Quan un primer intent de jornada genera 0 combinades, no es marca ALREADY_PREDICTED."""
    match_dt = datetime(2026, 12, 8, 21, 0, tzinfo=MADRID_TZ)
    morning_now = datetime(2026, 12, 8, 9, 0, tzinfo=MADRID_TZ)
    afternoon_now = datetime(2026, 12, 8, 14, 30, tzinfo=MADRID_TZ)

    mock_db = MagicMock()
    mock_db.get_combos_for_jornada.return_value = []
    state = {"LALIGA": {"last_predicted_jornada": 15}}

    # Al matí està READY
    can_gen_am, _ = should_generate_league_combos(
        "LALIGA", 16, match_dt, current_dt_madrid=morning_now, db=mock_db, state=state, check_referees=False
    )
    assert can_gen_am is True

    # Simulem la lògica corregida de daily_runner: 0 combinades generades -> no avança last_predicted_jornada
    res_empty = {"combo_bets": {"safe": [], "semi": [], "risky": []}}
    comp_combos_generated = sum(
        1 for cat in ("safe", "semi", "risky")
        for c in (res_empty.get("combo_bets") or {}).get(cat, [])
        if c and c.get("legs")
    )
    if comp_combos_generated > 0:
        state["LALIGA"]["last_predicted_jornada"] = 16

    # A la tarda (abans del kickoff de les 21:00) continua READY per reintentar!
    can_gen_pm, reason_pm = should_generate_league_combos(
        "LALIGA", 16, match_dt, current_dt_madrid=afternoon_now, db=mock_db, state=state, check_referees=False
    )
    assert can_gen_pm is True
    assert "READY" in reason_pm


def test_jornada_predictor_resolves_referees_for_all_competitions(tmp_path) -> None:
    _, db = _build_temp_laliga_db(tmp_path)
    predictor = JornadaPredictor(db=db)
    resolved_calls = []

    def fake_resolve(home_name, away_name, match_code=None, match_date=None):
        resolved_calls.append((home_name, away_name))
        return {
            "id": "REF_PGMOL_1",
            "name": "Michael Oliver",
            "is_generic": False,
            "ref_data": db.get_referee("REF_DEFAULT"),
        }

    predictor.referee_resolver.resolve_referee = fake_resolve
    with patch("engine.jornada_predictor.JornadaResolver.get_jornada_fixtures", return_value=[
        {"home": "Alaves", "away": "Espanyol", "home_team": "Alaves", "away_team": "Espanyol", "date": "08.12.2026 21:00"}
    ]):
        res = predictor.predict_jornada(jornada=16, competition_id="PREMIER", include_odds=False, generate_pdf=False)

    assert len(resolved_calls) == 1
    assert res["predicted_matches"][0]["referee_resolution"]["name"] == "Michael Oliver"
    assert res["predicted_matches"][0]["referee_resolution"]["is_generic"] is False
