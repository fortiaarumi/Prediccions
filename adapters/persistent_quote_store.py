"""Local, durable storage for validated Winamax quote snapshots.

The SQLite sidecar is deliberately local-only and ignored by Git. It stores
capture provenance and normalized snapshot manifests; consumers revalidate
every market group and its original selection timestamps at read time.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import sqlite3
import unicodedata
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from adapters.quote_refresh import (
    MAX_AGE_SECONDS,
    MAX_FUTURE_SKEW_SECONDS,
    SNAPSHOT_SCHEMA,
    _REQUIRED,
    _group_key,
    _kickoff,
    _market_maps,
    _parse_aware,
    _validate_group,
    prepare_refresh,
)


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STORE_PATH = ROOT / "data" / "winamax_quote_store.sqlite3"
DEFAULT_TARGET_DATA = ROOT / "web" / "data" / "data.json"
_TOMBSTONE_STATUSES = {"suspended", "removed"}
_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS quote_snapshots (
    source_capture_id TEXT PRIMARY KEY,
    source_run_id INTEGER NOT NULL UNIQUE,
    run_started_at TEXT NOT NULL,
    run_finished_at TEXT NOT NULL,
    snapshot_as_of TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    imported_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quote_store_state (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    generation INTEGER NOT NULL DEFAULT 0,
    exported_generation INTEGER NOT NULL DEFAULT 0,
    exported_sha256 TEXT,
    exported_at TEXT
);
INSERT OR IGNORE INTO quote_store_state(singleton, generation, exported_generation)
VALUES (1, 0, 0);
CREATE INDEX IF NOT EXISTS idx_quote_snapshots_finished
    ON quote_snapshots(run_finished_at DESC);
"""


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _normalize_name(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _capture_fingerprint(snapshot: dict[str, Any]) -> str:
    """Hash original source facts, excluding report time and derived freshness."""
    fixtures = []
    for fixture in snapshot.get("fixtures", []) or []:
        if not isinstance(fixture, dict):
            continue
        groups = []
        for group in fixture.get("groups", []) or []:
            if not isinstance(group, dict):
                continue
            selections = {}
            for code, row in (group.get("selections") or {}).items():
                if not isinstance(row, dict):
                    continue
                selections[str(code)] = {
                    key: copy.deepcopy(row.get(key))
                    for key in (
                        "status", "decimal_odds", "captured_at", "source_updated_at",
                        "raw_ref", "market_id", "selection_id", "phase", "snapshot_ids",
                    )
                    if key in row
                }
            groups.append({
                key: copy.deepcopy(group.get(key))
                for key in (
                    "capture_id", "raw_ref", "market_type", "period", "line", "variant",
                    "market_id", "phase",
                )
                if key in group
            } | {"selections": selections})
        fixtures.append({
            key: copy.deepcopy(fixture.get(key))
            for key in (
                "target_match_id", "competition_id", "home_team", "away_team", "date",
                "event_metadata_source", "provider_event_id", "provider_competition",
                "provider_participants", "provider_start_time_utc", "identity_verification",
            )
            if key in fixture
        } | {"groups": groups})
    stable = {
        "schema": snapshot.get("schema"),
        "bookmaker": snapshot.get("bookmaker"),
        "source_capture_id": snapshot.get("source_capture_id"),
        "source": copy.deepcopy(snapshot.get("source")),
        "fixtures": fixtures,
    }
    return hashlib.sha256(_canonical_json(stable).encode("utf-8")).hexdigest()


def _team_values(value: Any) -> set[str]:
    if isinstance(value, dict):
        values = (value.get("id"), value.get("name"), value.get("short_name"))
    else:
        values = (value,)
    return {_normalize_name(item) for item in values if _normalize_name(item)}


def _target_match_index(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for competition in (data.get("predictions") or {}).values():
        if not isinstance(competition, dict):
            continue
        for match in competition.get("matches", []) or []:
            if isinstance(match, dict) and match.get("match_id"):
                result.setdefault(str(match["match_id"]), []).append(match)
    return result


def _same_target_fixture(match: dict[str, Any], fixture: dict[str, Any]) -> bool:
    if str(match.get("competition_id") or "").upper() != str(fixture.get("competition_id") or "").upper():
        return False
    for side in ("home_team", "away_team"):
        expected = fixture.get(side)
        current = match.get(side)
        if expected is None or current is None:
            continue
        expected_id = str(expected.get("id") or "") if isinstance(expected, dict) else ""
        current_id = str(current.get("id") or "") if isinstance(current, dict) else ""
        if expected_id and current_id and expected_id != current_id:
            return False
        if not (expected_id and current_id) and not (_team_values(expected) & _team_values(current)):
            return False
    source_time = _kickoff(fixture.get("date"))
    target_time = _kickoff(match.get("date"))
    if source_time and target_time and abs((source_time - target_time).total_seconds()) > 60:
        return False
    return True


def _valid_tombstone_group(
    raw: Any,
    capture_id: str,
    now: datetime,
    *,
    max_age_seconds: int = MAX_AGE_SECONDS,
    max_future_skew_seconds: int = MAX_FUTURE_SKEW_SECONDS,
) -> dict[str, Any] | None:
    """Accept only explicit, fresh suspended/removed states as withdrawals."""
    if not isinstance(raw, dict) or str(raw.get("status") or "").casefold() not in _TOMBSTONE_STATUSES:
        return None
    market = str(raw.get("market_type") or "")
    required = _REQUIRED.get(market)
    raw_ref = str(raw.get("raw_ref") or "").strip()
    if (
        required is None
        or raw.get("complete") is not True
        or raw.get("active_complete") is True
        or str(raw.get("capture_id") or "") != capture_id
        or not raw_ref
        or str(raw.get("capture_group") or "").strip() != raw_ref
    ):
        return None
    selections = raw.get("selections")
    if not isinstance(selections, dict) or set(selections) != required:
        return None
    times: list[datetime] = []
    for row in selections.values():
        if not isinstance(row, dict) or str(row.get("raw_ref") or "").strip() != raw_ref:
            return None
        status = str(row.get("status") or "").casefold()
        if status not in {"active", "suspended", "removed"}:
            return None
        captured = _parse_aware(row.get("captured_at"))
        if captured is None:
            return None
        age = (now - captured).total_seconds()
        if age < -max_future_skew_seconds or age > max_age_seconds:
            return None
        times.append(captured)
    if not times or (max(times) - min(times)).total_seconds() > 60:
        return None
    result = copy.deepcopy(raw)
    result["market_type"] = market
    result["period"] = "ft" if str(raw.get("period") or "ft").casefold() in {"ft", "full_time", "fulltime"} else str(raw.get("period"))
    result["capture_id"] = capture_id
    result["captured_at"] = _iso(max(times))
    return result


class LocalWinamaxQuoteStore:
    """A local-only SQLite store with idempotent capture imports and expiry."""

    def __init__(self, path: str | Path | None = None, target_data: str | Path | None = None):
        self.path = Path(path) if path else DEFAULT_STORE_PATH
        self.target_data = Path(target_data) if target_data else DEFAULT_TARGET_DATA
        self._cache_key: tuple[Any, ...] | None = None
        self._cached_snapshots: list[dict[str, Any]] = []
        self._cached_data: dict[str, Any] | None = None
        self._loaded_generation = 0

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=30.0) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(_SCHEMA)
            connection.commit()
        self._cache_key = None

    def persist_snapshot(self, snapshot: dict[str, Any], data: dict[str, Any], *, now: datetime) -> dict[str, Any]:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if snapshot.get("schema") != SNAPSHOT_SCHEMA or str(snapshot.get("bookmaker") or "").upper() != "WINAMAX":
            raise ValueError("Only validated Winamax capture snapshots can be stored")
        if snapshot.get("publishable") is not True:
            raise ValueError("Snapshot is not marked publishable by its validated source run")
        if snapshot.get("historical_replay_only") is True:
            raise ValueError("Historical replay snapshots cannot be persisted")
        source_id = str(snapshot.get("source_capture_id") or "").strip()
        source = snapshot.get("source") if isinstance(snapshot.get("source"), dict) else {}
        run_id = source.get("run_id")
        started = source.get("started_at")
        finished = source.get("finished_at")
        if (
            not source_id
            or run_id is None
            or int(run_id) <= 0
            or not started
            or not finished
            or str(source.get("kind") or "") != "surebetmonitor_sqlite_run"
            or str(source.get("status") or "").casefold() != "ok"
        ):
            raise ValueError("Snapshot must include a successful source run and capture identity")
        run_started = _parse_aware(started)
        run_finished = _parse_aware(finished)
        if run_started is None or run_finished is None or run_finished < run_started:
            raise ValueError("Snapshot source run interval is invalid")
        if run_finished > now.astimezone(timezone.utc) + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS):
            raise ValueError("Snapshot source run finishes in the future")
        snapshot_as_of = _parse_aware(snapshot.get("as_of"))
        if snapshot_as_of is None:
            raise ValueError("Snapshot as_of must be timezone-aware")
        snapshot_age = (now.astimezone(timezone.utc) - snapshot_as_of).total_seconds()
        if snapshot_age < -MAX_FUTURE_SKEW_SECONDS or snapshot_age > MAX_AGE_SECONDS:
            raise ValueError("Snapshot capture is outside the 2-hour freshness window")

        target_index = _target_match_index(data)
        valid_observations = 0
        for fixture in snapshot.get("fixtures", []) or []:
            if not isinstance(fixture, dict) or fixture.get("event_metadata_source") != "validated_fixture_match":
                continue
            target_id = str(fixture.get("target_match_id") or "")
            targets = target_index.get(target_id, [])
            if len(targets) != 1 or not _same_target_fixture(targets[0], fixture):
                continue
            for group in fixture.get("groups", []) or []:
                normalized, _ = _validate_group(
                    group, {source_id}, now,
                    max_age_seconds=MAX_AGE_SECONDS,
                    max_future_skew_seconds=MAX_FUTURE_SKEW_SECONDS,
                )
                if normalized or _valid_tombstone_group(group, source_id, now):
                    valid_observations += 1
        if not valid_observations:
            raise ValueError("Capture contains no fresh, identity-verified market groups")

        stable_sha = _capture_fingerprint(snapshot)
        serialized = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.initialize()
        with sqlite3.connect(self.path, timeout=30.0, isolation_level=None) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT content_sha256 FROM quote_snapshots WHERE source_capture_id=?",
                (source_id,),
            ).fetchone()
            if existing:
                if existing[0] != stable_sha:
                    connection.rollback()
                    raise ValueError("The capture ID already exists with different source content")
                state = connection.execute(
                    "SELECT generation FROM quote_store_state WHERE singleton=1"
                ).fetchone()
                connection.commit()
                self._cache_key = None
                return {"inserted": False, "duplicate": True, "generation": int(state[0]), "validated_groups": valid_observations}
            run_collision = connection.execute(
                "SELECT source_capture_id FROM quote_snapshots WHERE source_run_id=?",
                (int(run_id),),
            ).fetchone()
            if run_collision:
                connection.rollback()
                raise ValueError("This SurebetMonitor run ID is already stored under another capture ID")
            connection.execute(
                "INSERT INTO quote_snapshots(source_capture_id,source_run_id,run_started_at,run_finished_at,snapshot_as_of,content_sha256,snapshot_json,imported_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (source_id, int(run_id), str(started), str(finished), str(snapshot.get("as_of")), stable_sha, serialized, _iso(now)),
            )
            connection.execute(
                "UPDATE quote_store_state SET generation=generation+1 WHERE singleton=1"
            )
            generation = int(connection.execute(
                "SELECT generation FROM quote_store_state WHERE singleton=1"
            ).fetchone()[0])
            connection.commit()
        self._cache_key = None
        return {"inserted": True, "duplicate": False, "generation": generation, "validated_groups": valid_observations}

    def _load(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        def stat(path: Path) -> tuple[int, int] | None:
            try:
                value = path.stat()
                return value.st_mtime_ns, value.st_size
            except OSError:
                return None

        key = (stat(self.path), stat(Path(str(self.path) + "-wal")), stat(self.target_data))
        if self._cache_key == key and self._cached_data is not None:
            return self._cached_snapshots, self._cached_data
        snapshots: list[dict[str, Any]] = []
        generation = 0
        if self.path.exists():
            uri = self.path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=10.0)) as connection:
                connection.execute("PRAGMA query_only=ON")
                connection.execute("BEGIN")
                rows = connection.execute(
                    "SELECT snapshot_json FROM quote_snapshots ORDER BY run_finished_at DESC, source_run_id DESC"
                ).fetchall()
                state_row = connection.execute(
                    "SELECT generation FROM quote_store_state WHERE singleton=1"
                ).fetchone()
                generation = int(state_row[0]) if state_row else 0
                connection.commit()
            for (raw,) in rows:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        snapshots.append(parsed)
                except (TypeError, json.JSONDecodeError):
                    continue
        data: dict[str, Any] = {}
        try:
            data = json.loads(self.target_data.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        self._cache_key = key
        self._cached_snapshots = snapshots
        self._cached_data = data
        self._loaded_generation = generation
        return snapshots, data

    def effective_snapshot(self, data: dict[str, Any] | None = None, *, now: datetime | None = None) -> dict[str, Any]:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        current = current.astimezone(timezone.utc)
        captures, source_data = self._load()
        target_data = data if data is not None else source_data
        target_index = _target_match_index(target_data)
        candidates: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}

        for capture in captures:
            capture_id = str(capture.get("source_capture_id") or "").strip()
            source = capture.get("source") if isinstance(capture.get("source"), dict) else {}
            if (
                capture.get("schema") != SNAPSHOT_SCHEMA
                or str(capture.get("bookmaker") or "").upper() != "WINAMAX"
                or capture.get("historical_replay_only") is True
                or capture.get("publishable") is not True
                or not capture_id
                or str(source.get("status") or "").casefold() != "ok"
            ):
                continue
            for fixture in capture.get("fixtures", []) or []:
                if not isinstance(fixture, dict) or fixture.get("event_metadata_source") != "validated_fixture_match":
                    continue
                target_id = str(fixture.get("target_match_id") or "")
                matches = target_index.get(target_id, [])
                if len(matches) != 1 or not _same_target_fixture(matches[0], fixture):
                    continue
                target = matches[0]
                if str(target.get("status") or "").upper() not in {"", "SCHEDULED", "PENDING"}:
                    continue
                kickoff = _kickoff(target.get("date"))
                if kickoff is None or kickoff <= current:
                    continue
                for raw_group in fixture.get("groups", []) or []:
                    normalized, _ = _validate_group(
                        raw_group, {capture_id}, current,
                        max_age_seconds=MAX_AGE_SECONDS,
                        max_future_skew_seconds=MAX_FUTURE_SKEW_SECONDS,
                    )
                    kind = "active" if normalized else "withdrawn"
                    group = normalized or _valid_tombstone_group(raw_group, capture_id, current)
                    if group is None:
                        continue
                    captured = _parse_aware(group.get("captured_at"))
                    if captured is None:
                        continue
                    key = (target_id, *_group_key(group))
                    candidates.setdefault(key, []).append({
                        "kind": kind,
                        "captured_at": captured,
                        "capture_id": capture_id,
                        "group": group,
                        "fixture": fixture,
                        "target": target,
                    })

        selected: dict[str, list[dict[str, Any]]] = {}
        latest_capture: tuple[datetime, str] | None = None
        source_ids: set[str] = set()
        source_run_ids: set[int] = set()
        source_by_capture = {
            str(item.get("source_capture_id")): item.get("source") or {}
            for item in captures if item.get("source_capture_id")
        }
        for key, rows in candidates.items():
            rows.sort(key=lambda item: item["captured_at"], reverse=True)
            newest_at = rows[0]["captured_at"]
            newest = [item for item in rows if item["captured_at"] == newest_at]
            signatures = {_canonical_json(item["group"]) for item in newest}
            if len(signatures) != 1:
                continue
            winner = newest[0]
            if winner["kind"] != "active":
                continue
            target_id = key[0]
            selected.setdefault(target_id, []).append(winner)
            source_ids.add(winner["capture_id"])
            run = source_by_capture.get(winner["capture_id"], {})
            if run.get("run_id") is not None:
                source_run_ids.add(int(run["run_id"]))
            if latest_capture is None or winner["captured_at"] > latest_capture[0]:
                latest_capture = (winner["captured_at"], winner["capture_id"])

        fixtures: list[dict[str, Any]] = []
        for target_id, rows in sorted(selected.items()):
            target = rows[0]["target"]
            groups = [copy.deepcopy(item["group"]) for item in rows]
            fixture_ids = sorted({str(group.get("capture_id")) for group in groups})
            primary_id = max(rows, key=lambda item: item["captured_at"])["capture_id"]
            fixtures.append({
                "target_match_id": target_id,
                "competition_id": target.get("competition_id"),
                "home_team": copy.deepcopy(target.get("home_team")),
                "away_team": copy.deepcopy(target.get("away_team")),
                "date": target.get("date"),
                "jornada": target.get("jornada"),
                "status": target.get("status"),
                "event_metadata_source": "validated_fixture_match",
                "source_capture_id": primary_id,
                "source_capture_ids": fixture_ids,
                "groups": groups,
            })
        primary_capture_id = latest_capture[1] if latest_capture else (sorted(source_ids)[-1] if source_ids else "local-quote-store-empty")
        if not source_ids:
            source_ids = {primary_capture_id}
        return {
            "schema": SNAPSHOT_SCHEMA,
            "bookmaker": "WINAMAX",
            "source_capture_id": primary_capture_id,
            "source_capture_ids": sorted(source_ids),
            "as_of": _iso(current),
            "publishable": bool(fixtures),
            "historical_replay_only": False,
            "freshness_policy": {"max_age_seconds": MAX_AGE_SECONDS, "max_future_skew_seconds": MAX_FUTURE_SKEW_SECONDS},
            "source": {"kind": "local_sqlite_quote_store", "status": "ok", "run_ids": sorted(source_run_ids)},
            "store_generation": self._loaded_generation,
            "fixtures": fixtures,
        }

    def lookup_odds(
        self,
        competition_id: str,
        home_team: str,
        away_team: str,
        match_date_time: Any = None,
        *,
        now: datetime | None = None,
        validated_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        current = now or datetime.now(timezone.utc)
        _, target_data = self._load()
        if not target_data:
            return None
        effective = validated_snapshot or self.effective_snapshot(target_data, now=current)
        home_key, away_key = _normalize_name(home_team), _normalize_name(away_team)
        requested_time = _kickoff(match_date_time)
        found: list[dict[str, Any]] = []
        allowed = set(effective.get("source_capture_ids") or [])
        for fixture in effective.get("fixtures", []):
            if str(fixture.get("competition_id") or "").upper() != str(competition_id or "").upper():
                continue
            if home_key not in _team_values(fixture.get("home_team")) or away_key not in _team_values(fixture.get("away_team")):
                continue
            fixture_time = _kickoff(fixture.get("date"))
            if requested_time and fixture_time and abs((requested_time - fixture_time).total_seconds()) > 60:
                continue
            groups: list[dict[str, Any]] = []
            for raw_group in fixture.get("groups", []):
                group, reason = _validate_group(
                    raw_group, allowed, current,
                    max_age_seconds=MAX_AGE_SECONDS,
                    max_future_skew_seconds=MAX_FUTURE_SKEW_SECONDS,
                )
                if group and not reason:
                    groups.append(group)
            view = _market_maps(groups)
            if not all(view.get("1X2", {}).get(code) for code in ("1", "X", "2")):
                continue
            capture_times = [
                _parse_aware(group.get("captured_at"))
                for group in groups if group.get("market_type") == "1X2" and group.get("period", "ft") == "ft"
            ]
            captured = max((value for value in capture_times if value is not None), default=None)
            if captured is None:
                continue
            view.update({
                "source": "WINAMAX",
                "url": "https://www.winamax.es/apuestas-deportivas",
                "match_id": str(fixture.get("provider_event_id") or ""),
                "matched_title": f"{home_team} vs {away_team}",
                "matched": True,
                "captured_at": _iso(captured),
                "freshness": "FRESH",
                "is_stale": False,
                "freshness_reason": "validated_local_capture",
                "age_seconds": max(0.0, (current.astimezone(timezone.utc) - captured).total_seconds()),
                "fetch_status": "CAPTURE_IMPORT",
                "fetch_error": None,
                "match_status": "PREMATCH",
                "lookup_status": "MATCHED_WITH_1X2",
                "feed_integrity": "COMPLETE",
                "source_capture_id": fixture.get("source_capture_id"),
                "source_capture_ids": fixture.get("source_capture_ids") or [],
                "local_store_generation": effective.get("store_generation"),
                "diagnostics": {"local_quote_fallback": {
                    "source_capture_ids": fixture.get("source_capture_ids") or [],
                    "validated_groups": len(groups),
                    "max_age_seconds": MAX_AGE_SECONDS,
                }},
            })
            found.append(view)
        return found[0] if len(found) == 1 else None

    def state(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"generation": 0, "exported_generation": 0, "pending_export": False}
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=10.0)) as connection:
            connection.execute("PRAGMA query_only=ON")
            row = connection.execute(
                "SELECT generation, exported_generation, exported_sha256, exported_at FROM quote_store_state WHERE singleton=1"
            ).fetchone()
            count = connection.execute("SELECT COUNT(*) FROM quote_snapshots").fetchone()[0]
        if row is None:
            return {"generation": 0, "exported_generation": 0, "pending_export": False, "captures": int(count)}
        return {
            "generation": int(row[0]), "exported_generation": int(row[1]),
            "exported_sha256": row[2], "exported_at": row[3],
            "pending_export": int(row[0]) > int(row[1]), "captures": int(count),
        }

    def mark_exported(self, digest: str, *, generation: int | None = None, now: datetime | None = None) -> None:
        if not self.path.exists():
            return
        with sqlite3.connect(self.path, timeout=30.0) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(_SCHEMA)
            if generation is None:
                row = connection.execute("SELECT generation FROM quote_store_state WHERE singleton=1").fetchone()
                generation = int(row[0]) if row else 0
            connection.execute(
                "UPDATE quote_store_state SET exported_generation=?, exported_sha256=?, exported_at=? WHERE singleton=1",
                (int(generation), str(digest), _iso(now or datetime.now(timezone.utc))),
            )
            connection.commit()


def choose_persisted_fallback(current: Any, persisted: Any) -> dict[str, Any] | None:
    """Prefer the newest fresh Winamax 1X2; keep imports when a direct run fails."""
    from scraper.winamax_scraper import has_fresh_winamax_1x2

    if not isinstance(persisted, dict) or not has_fresh_winamax_1x2(persisted):
        return current if isinstance(current, dict) else None
    if not isinstance(current, dict):
        return copy.deepcopy(persisted)

    direct_at = _parse_aware(current.get("captured_at"))
    persisted_at = _parse_aware(persisted.get("captured_at"))
    explicit_withdrawal = bool(current.get("matched")) and str(current.get("lookup_status") or "") == "MATCHED_NO_VALID_1X2" and any(
        isinstance(status, dict) and (
            status.get("suspended") is True
            or str(status.get("status") or "").casefold() in _TOMBSTONE_STATUSES
            or str(status.get("rejection_reason") or "").casefold() in _TOMBSTONE_STATUSES
        )
        for status in (current.get("market_status") or {}).values()
    )
    if explicit_withdrawal and (direct_at is None or persisted_at is None or direct_at >= persisted_at):
        return current

    if has_fresh_winamax_1x2(current) and direct_at and persisted_at and direct_at > persisted_at:
        merged = copy.deepcopy(current)
        for field in ("double_chance", "goals", "over_under_2_5", "team_goals", "btts", "cards", "corners"):
            if not merged.get(field) and persisted.get(field):
                merged[field] = copy.deepcopy(persisted[field])
        if not merged.get("market_groups"):
            merged["market_groups"] = copy.deepcopy(persisted.get("market_groups") or [])
        merged["source_capture_ids"] = sorted(set(
            [str(current.get("source_capture_id") or "WINAMAX_DIRECT")] +
            [str(value) for value in (persisted.get("source_capture_ids") or [])]
        ))
        return merged

    result = copy.deepcopy(persisted)
    result.setdefault("diagnostics", {})["latest_direct_attempt"] = {
        "lookup_status": current.get("lookup_status"),
        "fetch_status": current.get("fetch_status"),
        "fetch_error": current.get("fetch_error"),
        "feed_integrity": current.get("feed_integrity"),
    }
    return result
