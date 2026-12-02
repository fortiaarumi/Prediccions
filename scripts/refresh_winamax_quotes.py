"""One-command local Winamax refresh; dry-run unless --persist-local is set."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.persistent_quote_store import LocalWinamaxQuoteStore
from adapters.quote_refresh import _kickoff, atomic_write_json, file_sha256, prepare_refresh
from scripts.build_surebet_quote_snapshot import build_snapshot


DEFAULT_SUREBET_DB = Path(os.environ.get(
    "SUREBETMONITOR_DB",
    r"C:\Fortia\Personal\SurebetMonitor\data\surebetmonitor.db",
))


def latest_successful_run(database: str | Path) -> dict[str, Any]:
    path = Path(database).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"SurebetMonitor database not found: {path}")
    uri = path.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=15.0)) as connection:
        connection.execute("PRAGMA query_only=ON")
        active = connection.execute(
            "SELECT id FROM scraper_runs WHERE lower(bookmaker)='winamax' "
            "AND lower(status) IN ('running','started','in_progress') ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if active:
            raise RuntimeError(f"Winamax run {active[0]} is still active; retry after it finishes")
        row = connection.execute(
            "SELECT id,bookmaker,started_at,finished_at,status,events_seen,records_saved,error "
            "FROM scraper_runs WHERE lower(bookmaker)='winamax' AND lower(status)='ok' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        raise RuntimeError("No successful Winamax run is available")
    keys = ("id", "bookmaker", "started_at", "finished_at", "status", "events_seen", "records_saved", "error")
    return dict(zip(keys, row))


def summarize(snapshot: dict[str, Any], proposed: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    fixtures = snapshot.get("fixtures", []) if isinstance(snapshot.get("fixtures"), list) else []
    matched = sum(item.get("event_metadata_source") == "validated_fixture_match" for item in fixtures)
    target_by_id = {
        str(match.get("match_id")): match
        for competition in (proposed.get("predictions") or {}).values()
        if isinstance(competition, dict)
        for match in competition.get("matches", []) or []
        if isinstance(match, dict) and match.get("match_id")
    }
    as_of = datetime.fromisoformat(str(snapshot.get("as_of")).replace("Z", "+00:00"))
    upcoming = []
    finished_unmatched = []
    other_unmatched = []
    for fixture in fixtures:
        target = target_by_id.get(str(fixture.get("target_match_id") or ""), {})
        status = str(target.get("status") or fixture.get("status") or "").upper()
        kickoff = _kickoff(target.get("date") or fixture.get("date"))
        is_upcoming = kickoff is not None and kickoff > as_of and status not in {"FINISHED", "ENDED", "CANCELLED", "CANCELED", "LIVE", "IN_PLAY", "SUSPENDED"}
        is_matched = fixture.get("event_metadata_source") == "validated_fixture_match"
        if is_upcoming:
            upcoming.append((fixture, is_matched))
        elif not is_matched and status in {"FINISHED", "ENDED", "CANCELLED", "CANCELED"}:
            finished_unmatched.append(fixture.get("target_match_id"))
        elif not is_matched:
            other_unmatched.append({
                "target_match_id": fixture.get("target_match_id"),
                "status": status or None,
                "date": target.get("date") or fixture.get("date"),
                "reason": fixture.get("import_reason_code"),
            })
    markets = Counter(
        str(group.get("market_type") or "unknown")
        for fixture in fixtures
        for group in fixture.get("groups", []) or []
        if isinstance(group, dict) and group.get("complete") is True and group.get("active_complete") is True
    )
    ages = []
    for fixture in fixtures:
        for group in fixture.get("groups", []) or []:
            for selection in (group.get("selections") or {}).values():
                try:
                    captured = datetime.fromisoformat(str(selection.get("captured_at")).replace("Z", "+00:00"))
                    as_of = datetime.fromisoformat(str(snapshot.get("as_of")).replace("Z", "+00:00"))
                    ages.append(max(0.0, (as_of - captured).total_seconds()))
                except (TypeError, ValueError):
                    continue
    return {
        "mode": "local_apply" if plan.get("write_requested") else "dry_run",
        "source_capture_id": snapshot.get("source_capture_id"),
        "source_run": snapshot.get("source"),
        "as_of": snapshot.get("as_of"),
        "freshness_limit_seconds": 7200,
        "max_observed_quote_age_seconds": round(max(ages), 3) if ages else None,
        "target_fixtures": len(fixtures),
        "scheduled_target_matches": len(upcoming),
        "scheduled_verified_correspondences": sum(is_matched for _, is_matched in upcoming),
        "scheduled_unmatched": [item.get("target_match_id") for item, is_matched in upcoming if not is_matched],
        "verified_correspondences": matched,
        "unmatched_or_unverified": len(fixtures) - matched,
        "finished_unmatched": finished_unmatched,
        "other_unmatched": other_unmatched,
        "complete_active_markets": dict(markets),
        "eligible_matches": plan.get("updated_matches"),
        "eligible_1x2_groups": plan.get("updated_1x2_groups"),
        "value_bets_after_refresh": plan.get("value_bets_after_refresh"),
        "combos": plan.get("combo_recalculation"),
        "skipped_reasons": dict(Counter(item.get("reason") for item in plan.get("skipped", []))),
        "rejected_group_reasons": dict(Counter(item.get("reason") for item in plan.get("rejected_groups", []))),
        "publishable_if_applied": plan.get("publishable_if_applied"),
        "writes_performed": plan.get("writes_performed", False),
        "network_requests": 0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--surebet-db", type=Path, default=DEFAULT_SUREBET_DB)
    parser.add_argument("--target-data", type=Path, default=Path("web/data/data.json"))
    parser.add_argument("--store", type=Path, default=None, help="Local SQLite store (default: data/winamax_quote_store.sqlite3)")
    parser.add_argument("--report", type=Path, help="Optional JSON report path")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Plan only; this is the default")
    mode.add_argument("--persist-local", action="store_true", help="Persist locally and atomically export target-data")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parents[1]
    target = args.target_data if args.target_data.is_absolute() else root / args.target_data
    store_path = args.store if args.store and args.store.is_absolute() else (root / args.store if args.store else None)
    if not target.exists():
        print(json.dumps({"error": "target_data_not_found", "path": str(target)}, ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        run = latest_successful_run(args.surebet_db)
        data = json.loads(target.read_text(encoding="utf-8"))
        now = datetime.now(timezone.utc)
        snapshot = build_snapshot(args.surebet_db, int(run["id"]), data, as_of=now)
        proposed, plan = prepare_refresh(data, snapshot, now=now)
        expected_digest = file_sha256(target)
        result = summarize(snapshot, proposed, plan)
        if args.persist_local:
            result["mode"] = "persist_local"
        result["target_data"] = str(target.resolve())
        result["target_sha256"] = expected_digest

        if args.persist_local:
            store = LocalWinamaxQuoteStore(path=store_path, target_data=target)
            persist_result = store.persist_snapshot(snapshot, data, now=now)
            effective = store.effective_snapshot(data, now=now)
            proposed, effective_plan = prepare_refresh(data, effective, now=now)
            result["effective_source_capture_ids"] = effective.get("source_capture_ids", [])
            result["persistence"] = persist_result
            result["effective_plan"] = summarize(effective, proposed, effective_plan)
            if effective_plan.get("updated_matches"):
                atomic_write_json(target, proposed, expected_digest)
                digest = file_sha256(target)
                store.mark_exported(
                    digest, generation=effective.get("store_generation"), now=now
                )
                result["writes_performed"] = True
                result["export_sha256"] = digest
            else:
                result["writes_performed"] = False
                result["export_deferred"] = "No fresh, newer, eligible quotes changed the export."

        output = json.dumps(result, ensure_ascii=False, indent=2)
        print(output)
        if args.report:
            report_path = args.report if args.report.is_absolute() else root / args.report
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(output + "\n", encoding="utf-8")
        return 0
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
