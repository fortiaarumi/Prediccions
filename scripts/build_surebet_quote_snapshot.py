"""Convert one persisted SurebetMonitor run into the shared quote snapshot format.

This command is local and read-only with respect to SurebetMonitor's SQLite DB.
It does not contact Winamax or write PrediccionsLliga's active data file.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.quote_refresh import SNAPSHOT_SCHEMA
from adapters.winamax_surebet_sqlite import import_fixture, read_capture


_DOUBLE_CHANCE_CODES = {"1X": "HOME_OR_DRAW", "12": "HOME_OR_AWAY", "X2": "DRAW_OR_AWAY"}


def _prediction_fixtures(data: dict[str, Any]):
    predictions = data.get("predictions")
    if not isinstance(predictions, dict):
        raise ValueError("target data must contain a predictions map")
    for competition_id, competition in predictions.items():
        if not isinstance(competition, dict):
            continue
        for match in competition.get("matches", []) or []:
            if not isinstance(match, dict) or not match.get("match_id"):
                continue
            yield {
                "target_match_id": str(match["match_id"]),
                "competition_id": str(match.get("competition_id") or competition_id),
                "home_team": match.get("home_team"),
                "away_team": match.get("away_team"),
                "date": match.get("date"),
                "status": match.get("status"),
                "jornada": match.get("jornada"),
            }


def _convert_group(group: dict[str, Any], capture_id: str) -> dict[str, Any]:
    market = str(group.get("market_type") or "")
    selections = group.get("selections") if isinstance(group.get("selections"), dict) else {}
    if market == "DOUBLE_CHANCE":
        selections = {_DOUBLE_CHANCE_CODES.get(code, code): row for code, row in selections.items()}
    return {
        "capture_id": capture_id,
        "capture_group": group.get("capture_group"),
        "raw_ref": group.get("raw_ref"),
        "market_type": market,
        "period": group.get("period"),
        "line": group.get("line"),
        "variant": group.get("variant"),
        "complete": group.get("complete") is True,
        "active_complete": group.get("active_complete") is True,
        "status": group.get("status"),
        "selections": selections,
    }


def build_snapshot(database: str | Path, run_id: int, data: dict[str, Any], *, as_of: datetime | None = None) -> dict[str, Any]:
    current = as_of or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    capture = read_capture(database, run_id, current)
    source_capture_id = f"winamax-surebet-run-{int(run_id)}:{capture['source_run']['started_at_utc']}"
    fixtures: list[dict[str, Any]] = []
    for target in _prediction_fixtures(data):
        imported = import_fixture(capture, target)
        matched = imported.get("status") == "matched" and imported.get("identity_verification") == "exact_competition+ordered_aliases+exact_utc_minute"
        fixture = {
            **target,
            "source_capture_id": source_capture_id,
            "event_metadata_source": "validated_fixture_match" if matched else "unverified_source_mapping",
            "provider_event_id": imported.get("provider_event_id"),
            "provider_competition": imported.get("provider_competition"),
            "provider_participants": imported.get("provider_participants"),
            "provider_start_time_utc": imported.get("provider_start_time_utc"),
            "provider_catalog_last_seen_at": imported.get("provider_catalog_last_seen_at"),
            "provider_event_metadata_source": imported.get("event_metadata_source"),
            "identity_verification": imported.get("identity_verification"),
            "import_status": imported.get("status"),
            "import_reason_code": imported.get("reason_code"),
            "import_reason": imported.get("reason"),
            "event_url": (
                f"https://www.winamax.es/apuestas-deportivas/match/{imported['provider_event_id']}"
                if imported.get("provider_event_id") and str(imported["provider_event_id"]).isdecimal()
                else None
            ),
            "groups": [_convert_group(group, source_capture_id) for group in imported.get("market_groups", [])] if matched else [],
        }
        fixtures.append(fixture)

    run = capture["source_run"]
    return {
        "schema": SNAPSHOT_SCHEMA,
        "bookmaker": "WINAMAX",
        "source_capture_id": source_capture_id,
        "as_of": capture["as_of"],
        "publishable": str(run.get("status") or "").casefold() == "ok",
        "historical_replay_only": False,
        "freshness_policy": {
            "max_age_seconds": int(float(capture["max_age_hours"]) * 3600),
            "max_future_skew_seconds": int(capture["max_future_skew_seconds"]),
        },
        "source": {
            "kind": "surebetmonitor_sqlite_run",
            "run_id": int(run["id"]),
            "started_at": run.get("started_at_utc"),
            "finished_at": run.get("finished_at_utc"),
            "status": run.get("status"),
            "events_seen": run.get("events_seen"),
            "records_saved": run.get("records_saved"),
        },
        "fixtures": fixtures,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="SurebetMonitor SQLite database")
    parser.add_argument("--run-id", type=int, required=True, help="Explicit scraper_runs.id")
    parser.add_argument("--source-data", default="web/data/data.json", help="PPL JSON whose predictions define target fixtures")
    parser.add_argument("--snapshot-out", required=True, help="Path for normalized local snapshot JSON")
    args = parser.parse_args(argv)
    try:
        data = json.loads(Path(args.source_data).read_text(encoding="utf-8"))
        snapshot = build_snapshot(args.database, args.run_id, data)
        output = Path(args.snapshot_out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary = {
            "snapshot_out": str(output.resolve()),
            "source_capture_id": snapshot["source_capture_id"],
            "as_of": snapshot["as_of"],
            "source_run": snapshot["source"],
            "target_fixtures": len(snapshot["fixtures"]),
            "matched_fixtures": sum(item["import_status"] == "matched" for item in snapshot["fixtures"]),
            "fresh_active_complete_groups_by_market": {},
            "writes_to_active_data": False,
            "network_requests": 0,
        }
        for item in snapshot["fixtures"]:
            for group in item["groups"]:
                if group["complete"] and group["active_complete"]:
                    market = group["market_type"]
                    summary["fresh_active_complete_groups_by_market"][market] = summary["fresh_active_complete_groups_by_market"].get(market, 0) + 1
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
