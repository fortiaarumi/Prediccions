"""Offline replay of Winamax soccer quotes through existing value/combo engines.

This command prints a historical, non-publishable report to stdout. It never
updates web data, databases, Supabase, or the SurebetMonitor source database.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from adapters.winamax_surebet_sqlite import (
    _kickoff_candidates_utc,
    _team_identity,
    import_fixture,
    read_capture,
    summarize_imports,
)
from engine.combo_bet_engine import ComboBetEngine
from engine.value_bet_engine import ValueBetEngine


_SELECTIONS = (("1", "HOME", "prob_1"), ("X", "DRAW", "prob_x"), ("2", "AWAY", "prob_2"))
_COMBO_KEYS = (("SAFE", "safe"), ("SEMI", "semi"), ("RISKY", "risky"))
_COMBO_RANGES = {"SAFE": (2.0, 3.0), "SEMI": (9.0, 11.0), "RISKY": (29.0, 31.0)}
_REQUIRED_MARKETS = ("1X2", "DOUBLE_CHANCE", "GOALS_OU", "BTTS", "CARDS_OU", "CORNERS_OU")


def _day_key(value: Any) -> str:
    text = str(value or "").strip()
    for pattern in ("%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            pass
    return text[:10] if len(text) >= 10 else "unknown"


def _jornada_bucket(competition_id: str, match: dict[str, Any]) -> tuple[str, str]:
    jornada = match.get("jornada")
    if jornada is not None and str(jornada).strip():
        return competition_id, f"J{str(jornada).strip()}"
    # Keep fixtures with missing round metadata separate instead of silently
    # merging unrelated rounds into one apparent jornada.
    fallback = str(match.get("match_id") or match.get("date") or "unidentified")
    return competition_id, f"UNKNOWN:{fallback}"


def _prediction_for_fixture(source: dict[str, Any], fixture: dict[str, Any]) -> dict[str, Any] | None:
    competition_id = str(fixture.get("competition_id") or "").upper()
    group = source.get("predictions", {}).get(competition_id, {})
    target_teams = (
        _team_identity(competition_id, fixture.get("home_team")),
        _team_identity(competition_id, fixture.get("away_team")),
    )
    target_times = {v.replace(second=0, microsecond=0) for v in _kickoff_candidates_utc(fixture.get("date"))}
    candidates = []
    for match in group.get("matches", []) if isinstance(group, dict) else []:
        teams = (
            _team_identity(competition_id, match.get("home_team")),
            _team_identity(competition_id, match.get("away_team")),
        )
        if teams != target_teams:
            continue
        match_times = {v.replace(second=0, microsecond=0) for v in _kickoff_candidates_utc(match.get("date"))}
        if target_times & match_times:
            candidates.append(match)
    return candidates[0] if len(candidates) == 1 else None


def _category_summary(suite: dict[str, Any]) -> dict[str, Any]:
    category_results = suite.get("diagnostics", {}).get("category_results", {})
    result: dict[str, Any] = {}
    for code, key in _COMBO_KEYS:
        combos = suite.get(key, []) or []
        low, high = _COMBO_RANGES[code]
        odds = [float(item.get("combined_odd")) for item in combos if item.get("combined_odd") is not None]
        result[code] = {
            "required": 2,
            "generated": len(combos),
            "target_odds_interval": [low, high],
            "combined_odds": odds,
            "within_interval": all(low <= odd <= high for odd in odds) and len(odds) == len(combos),
            "engine_reason_code": category_results.get(code, {}).get("reason_code"),
        }
    return result


def build_replay(database: str | Path, run_id: int, as_of: str, source_path: str | Path) -> dict[str, Any]:
    source_path = Path(source_path)
    source = json.loads(source_path.read_text(encoding="utf-8"))
    fixtures = source.get("odds_alerts")
    if not isinstance(fixtures, list):
        raise ValueError("source data does not contain an odds_alerts array")

    capture = read_capture(database, run_id, as_of)
    imports = [import_fixture(capture, fixture) for fixture in fixtures]
    combo_engine = ComboBetEngine()
    value_engine = ValueBetEngine()

    replay_matches: list[dict[str, Any]] = []
    values_by_comp: Counter[str] = Counter()
    values_by_day: Counter[str] = Counter()
    positive_value_bets: list[dict[str, Any]] = []
    replay_rejections: list[dict[str, Any]] = []
    for imported in imports:
        fixture = imported["fixture"]
        if imported.get("status") != "matched":
            replay_rejections.append({"matchup": fixture.get("matchup"), "reason_code": imported.get("reason_code")})
            continue
        if imported.get("event_metadata_source") != "mutable_current_events_catalogue":
            replay_rejections.append({"matchup": fixture.get("matchup"), "reason_code": "unverified_event_metadata"})
            continue
        prediction = _prediction_for_fixture(source, fixture)
        if prediction is None:
            replay_rejections.append({"matchup": fixture.get("matchup"), "reason_code": "prediction_mapping_not_unique"})
            continue

        active_groups = [
            group for group in imported.get("market_groups", [])
            if group.get("market_type") == "1X2" and group.get("active_complete")
        ]
        if len(active_groups) != 1:
            replay_rejections.append({
                "matchup": fixture.get("matchup"),
                "reason_code": "no_unique_fresh_active_1x2_group" if not active_groups else "multiple_fresh_active_1x2_groups",
            })
            continue

        group = active_groups[0]
        imported_selections = group["selections"]
        odds = {short: imported_selections[selection]["decimal_odds"] for short, selection, _ in _SELECTIONS}
        model = copy.deepcopy(prediction)
        matchup = fixture.get("matchup") or f"{fixture.get('home_team')} vs {fixture.get('away_team')}"
        model.update({
            "matchup": matchup,
            "odds_1x2_winamax": odds,
            "odds_1x2": odds,
            "odds_dc_winamax": {},
            "odds_ou25_winamax": {},
            "odds_btts_winamax": {},
            "odds_corners_winamax": {},
            "odds_cards_winamax": {},
            "odds_winamax": {
                "1X2": odds,
                "freshness": "FRESH",
                "is_stale": False,
                "matched": True,
                "source_run_id": imported["source_run_id"],
                "provider_event_id": imported["provider_event_id"],
                "raw_ref": group.get("raw_ref"),
            },
            "odds": {},
            "odds_source": "WINAMAX",
            "markets": [],
            "bet_analysis": {},
            "value_bets": [],
            "raw_pred": {},
        })

        day = _day_key(prediction.get("date"))
        competition_id = str(fixture.get("competition_id") or "unknown")
        for short, selection, probability_key in _SELECTIONS:
            try:
                probability = float(prediction.get(probability_key) or 0.0) / 100.0
            except (TypeError, ValueError):
                probability = 0.0
            value = value_engine.calculate_market_value(probability, odds[short])
            if not value.get("is_value"):
                continue
            values_by_comp[competition_id] += 1
            values_by_day[day] += 1
            positive_value_bets.append({
                "matchup": matchup,
                "competition_id": competition_id,
                "date": day,
                "selection": short,
                "decimal_odds": odds[short],
                "model_probability_pct": value["model_prob"],
                "ev_pct": value["ev_pct"],
                "source_run_id": imported["source_run_id"],
                "provider_event_id": imported["provider_event_id"],
                "raw_ref": group.get("raw_ref"),
                "snapshot_ids": imported_selections[selection]["snapshot_ids"],
                "captured_at": imported_selections[selection]["captured_at"],
            })
        replay_matches.append({"day": day, "competition_id": competition_id, "match": model, "fixture": fixture})

    daily_matches: dict[str, list[dict[str, Any]]] = defaultdict(list)
    jornada_matches: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in replay_matches:
        daily_matches[item["day"]].append(item["match"])
        jornada_matches[_jornada_bucket(item["competition_id"], item["match"])].append(item["match"])

    daily_combos = {}
    for day, matches in sorted(daily_matches.items()):
        suite = combo_engine.generate_daily_combos_suite(matches)
        daily_combos[day] = {
            "matches": len(matches),
            "categories": _category_summary(suite),
            "engine_reason_code": suite.get("diagnostics", {}).get("reason_code"),
        }

    jornada_combos = {}
    for (competition_id, jornada_key), matches in sorted(
        jornada_matches.items(), key=lambda entry: (entry[0][0], entry[0][1])
    ):
        suite = combo_engine.analyze_jornada_combos(matches)
        jornada = matches[0].get("jornada")
        report_key = f"{competition_id}:{jornada_key}"
        jornada_combos[report_key] = {
            "competition_id": competition_id,
            "jornada": jornada,
            "matches": len(matches),
            "categories": _category_summary(suite),
            "engine_reason_code": suite.get("diagnostics", {}).get("reason_code"),
        }

    import_summary = summarize_imports(imports)
    market_coverage = {}
    for market in _REQUIRED_MARKETS:
        matched_count = 0
        active_count = 0
        for imported in imports:
            for group in imported.get("market_groups", []):
                if group.get("market_type") == market:
                    matched_count += int(bool(group.get("complete")))
                    active_count += int(bool(group.get("active_complete")))
        market_coverage[market] = {"complete": matched_count, "fresh_active_complete": active_count, "fixtures": len(fixtures)}

    return {
        "historical_replay_only": True,
        "publishable": False,
        "writes_performed": False,
        "source_run": capture["source_run"],
        "source_database": capture["source_database"],
        "source_data": str(source_path.resolve()),
        "as_of": capture["as_of"],
        "freshness_policy": {"max_age_hours": capture["max_age_hours"], "max_future_skew_seconds": capture["max_future_skew_seconds"]},
        "coverage": import_summary,
        "required_market_coverage": market_coverage,
        "prediction_mapping_failures": replay_rejections,
        "value_bets": {
            "positive_ev_1x2_selections": len(positive_value_bets),
            "by_competition": dict(sorted(values_by_comp.items())),
            "by_day": dict(sorted(values_by_day.items())),
            "selections": positive_value_bets,
        },
        "daily_combos": daily_combos,
        "jornada_combos": jornada_combos,
        "metadata_limitation": capture["metadata_limitation"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay persisted Winamax soccer quotes through existing engines")
    parser.add_argument("--database", required=True, help="SurebetMonitor SQLite database")
    parser.add_argument("--run-id", required=True, type=int, help="Explicit scraper_runs.id")
    parser.add_argument("--as-of", required=True, help="Explicit timezone-aware ISO timestamp")
    parser.add_argument("--source-data", default="web/data/data.json", help="PrediccionsLliga JSON file")
    args = parser.parse_args(argv)
    try:
        report = build_replay(args.database, args.run_id, args.as_of, args.source_data)
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
