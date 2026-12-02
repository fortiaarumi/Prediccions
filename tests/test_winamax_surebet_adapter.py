from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from adapters.winamax_surebet_sqlite import (
    ImportRejected,
    _canonical_market,
    _freshness,
    _readonly_connection,
    import_fixture,
    market_groups,
    read_capture,
    resolve_fixture_event,
)


RUN_START = "2026-12-01T17:59:00+00:00"
RUN_END = "2026-12-01T18:01:00+00:00"
CAPTURED = "2026-12-01T18:00:00+00:00"
EVENT_START = "2026-12-01T18:00:00+00:00"
FIXTURE = {
    "competition_id": "LALIGA",
    "home_team": "Racing de Santander",
    "away_team": "RC Deportivo de La Coruña",
    "date": "01.12.2026 19:00",
    "matchup": "Racing de Santander vs Deportivo de La Coruña",
}


def _database(path, *, overlapping_run=False, extra_sport=False):
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE scraper_runs (
            id INTEGER, bookmaker TEXT, started_at TEXT, finished_at TEXT,
            status TEXT, events_seen INTEGER, records_saved INTEGER, bytes_transferred INTEGER
        );
        CREATE TABLE odds_snapshots (
            id INTEGER, bookmaker TEXT, event_id TEXT, sport TEXT, competition TEXT,
            market_type TEXT, market_period TEXT, market_line TEXT, market_variant TEXT,
            selection TEXT, market_id TEXT, selection_id TEXT, decimal_odds REAL,
            odds_status TEXT, phase TEXT, start_time_utc TEXT, captured_at TEXT,
            source_updated_at TEXT, event_url TEXT, raw_ref TEXT, scraper_version TEXT
        );
        CREATE TABLE events (
            bookmaker TEXT, event_id TEXT, sport TEXT, competition TEXT, participants TEXT,
            start_time_utc TEXT, phase TEXT, event_url TEXT, first_seen_at TEXT, last_seen_at TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO scraper_runs VALUES (283, 'winamax', ?, ?, 'ok', 1, 3, 10)",
        (RUN_START, RUN_END),
    )
    if overlapping_run:
        connection.execute(
            "INSERT INTO scraper_runs VALUES (284, 'winamax', ?, ?, 'failed', 0, 0, 0)",
            ("2026-12-01T18:00:30+00:00", "2026-12-01T18:02:00+00:00"),
        )
    connection.execute(
        """INSERT INTO events VALUES
           ('winamax', 'event-1', 'soccer', 'España - LaLiga',
            'Racing De Santander|Deportivo de A Coruña', ?, 'prematch', 'event-1-url', ?, ?)""",
        (EVENT_START, RUN_START, RUN_END),
    )
    # SurebetMonitor can store a second current catalogue row with the exact
    # same event identity but an internal competition code.
    connection.execute(
        """INSERT INTO events VALUES
           ('winamax', 'event-1', 'soccer', 'soccer_laliga_es',
            'Racing De Santander|Deportivo de A Coruña', ?, 'prematch', 'event-1-url', ?, ?)""",
        (EVENT_START, RUN_START, RUN_END),
    )
    rows = [
        (1, "HOME", 2.2, "active"),
        (2, "DRAW", 3.1, "active"),
        (3, "AWAY", 3.7, "active"),
    ]
    for row_id, selection, odd, status in rows:
        connection.execute(
            """INSERT INTO odds_snapshots VALUES
               (?, 'winamax', 'event-1', 'soccer', 'España - LaLiga', '1X2', 'ft',
                NULL, NULL, ?, 'market-1x2', ?, ?, ?, 'prematch', ?, ?, ?, 'event-1-url',
                'raw-1', 'test')""",
            (row_id, selection, f"selection-{selection}", odd, status, EVENT_START, CAPTURED, CAPTURED),
        )
    if extra_sport:
        connection.execute(
            """INSERT INTO odds_snapshots VALUES
               (99, 'winamax', 'other-event', 'basketball', 'Unrelated', '1X2', 'ft',
                NULL, NULL, 'HOME', 'm', 's', 2.0, 'active', 'prematch', ?, ?, ?, NULL,
                'other-raw', 'test')""",
            (EVENT_START, CAPTURED, CAPTURED),
        )
    connection.commit()
    connection.close()
    return path


def _market_rows(statuses=("active", "active", "active"), odds=(2.2, 3.1, 3.7)):
    rows = []
    for index, (selection, status, odd) in enumerate(zip(("HOME", "DRAW", "AWAY"), statuses, odds), start=1):
        rows.append({
            "id": index,
            "event_id": "event-1",
            "competition": "España - LaLiga",
            "start_time_utc": EVENT_START,
            "raw_ref": "raw-1",
            "market_type": "1X2",
            "market_period": "ft",
            "market_line": None,
            "market_variant": None,
            "selection": selection,
            "odds_status": status,
            "decimal_odds": odd,
            "market_id": "market-1x2",
            "selection_id": f"selection-{selection}",
            "phase": "prematch",
            "captured_at": CAPTURED,
            "source_updated_at": CAPTURED,
            "freshness": "FRESH",
        })
    return rows


def _capture(rows=None):
    event = {
        "bookmaker": "winamax",
        "event_id": "event-1",
        "sport": "soccer",
        "competition": "España - LaLiga",
        "participants": "Racing De Santander|Deportivo de A Coruña",
        "start_time_utc": EVENT_START,
        "phase": "prematch",
        "event_url": "event-1-url",
        "first_seen_at": RUN_START,
        "last_seen_at": RUN_END,
    }
    return {
        "source_run": {"id": 283},
        "as_of": "2026-12-01T18:10:00+00:00",
        "quotes": rows if rows is not None else _market_rows(),
        "events": {"event-1": [event]},
    }


def test_read_capture_is_read_only_filters_to_soccer_and_preserves_run_and_row_ids(tmp_path):
    database = _database(tmp_path / "source.db", extra_sport=True)
    connection = _readonly_connection(database)
    try:
        assert connection.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("UPDATE scraper_runs SET status='changed' WHERE id=283")
    finally:
        connection.close()

    capture = read_capture(database, 283, "2026-12-01T18:10:00+00:00")
    assert len(capture["quotes"]) == 3
    assert {row["sport"] for row in capture["quotes"]} == {"soccer"}
    assert {row["source_run_id"] for row in capture["quotes"]} == {283}
    assert {row["id"] for row in capture["quotes"]} == {1, 2, 3}
    assert len(capture["events"]["event-1"]) == 2
    assert import_fixture(capture, FIXTURE)["status"] == "matched"


def test_read_capture_requires_explicit_aware_as_of_and_rejects_overlapping_runs(tmp_path):
    database = _database(tmp_path / "source.db", overlapping_run=True)
    with pytest.raises(ValueError, match="timezone-aware"):
        read_capture(database, 283, "2026-12-01T18:10:00")
    with pytest.raises(ImportRejected) as exc:
        read_capture(database, 283, "2026-12-01T18:10:00+00:00")
    assert exc.value.code == "overlapping_run_intervals"


@pytest.mark.parametrize(
    ("captured_at", "as_of", "expected"),
    [
        ("2026-12-01T18:00:00+00:00", "2026-12-01T20:00:00+00:00", "FRESH"),
        ("2026-12-01T18:00:00+00:00", "2026-12-01T20:00:01+00:00", "STALE"),
        ("2026-12-01T20:04:59+00:00", "2026-12-01T20:00:00+00:00", "FRESH"),
        ("2026-12-01T20:05:01+00:00", "2026-12-01T20:00:00+00:00", "UNKNOWN"),
        ("not-a-time", "2026-12-01T20:00:00+00:00", "UNKNOWN"),
    ],
)
def test_freshness_enforces_two_hour_age_and_five_minute_future_skew(captured_at, as_of, expected):
    assert _freshness(captured_at, datetime.fromisoformat(as_of))['freshness'] == expected


def test_market_group_preserves_active_suspended_and_removed_states():
    suspended = _market_rows(statuses=("active", "suspended", "active"))
    removed = _market_rows(statuses=("active", "removed", "active"))
    active = market_groups(_capture(), suspended)[0]
    withdrawn = market_groups(_capture(), removed)[0]
    assert active["complete"] is True
    assert active["active_complete"] is False
    assert active["status"] == "suspended"
    assert active["selections"]["DRAW"]["status"] == "suspended"
    assert withdrawn["status"] == "removed"
    assert withdrawn["selections"]["DRAW"]["source_status"] == "removed"


def test_market_group_only_deduplicates_exact_rows_and_rejects_conflicting_prices():
    rows = _market_rows()
    duplicate = dict(rows[0], id=44)
    exact_group = market_groups(_capture(), rows + [duplicate])[0]
    assert exact_group["active_complete"] is True
    assert exact_group["selections"]["HOME"]["snapshot_ids"] == [1, 44]

    conflict = dict(rows[0], id=45, decimal_odds=2.3)
    conflicted = market_groups(_capture(), rows + [conflict])[0]
    assert conflicted["complete"] is False
    assert conflicted["status"] == "conflicting_duplicates"
    assert conflicted["conflicting_selections"] == ["HOME"]


def test_market_group_rejects_missing_selection_and_normalizes_lines():
    incomplete = market_groups(_capture(), _market_rows()[:2])[0]
    assert incomplete["complete"] is False
    assert incomplete["active_complete"] is False

    normalized = _canonical_market({
        "market_type": "OVER_UNDER",
        "market_period": "ft",
        "market_line": "2.50",
        "market_variant": "goals",
    })
    assert normalized == ("GOALS_OU", "FT", "2.5", "goals")


def test_event_matching_requires_exact_competition_ordered_teams_and_kickoff():
    resolved = resolve_fixture_event(_capture(), FIXTURE)
    assert resolved["event"]["event_id"] == "event-1"

    wrong_order = dict(FIXTURE, home_team=FIXTURE["away_team"], away_team=FIXTURE["home_team"])
    with pytest.raises(ImportRejected) as exc:
        resolve_fixture_event(_capture(), wrong_order)
    assert exc.value.code == "event_not_found"

    wrong_competition = dict(FIXTURE, competition_id="PREMIER")
    with pytest.raises(ImportRejected) as exc:
        resolve_fixture_event(_capture(), wrong_competition)
    assert exc.value.code == "event_not_found"

    duplicate_capture = _capture()
    duplicate = dict(duplicate_capture["events"]["event-1"][0], event_id="event-2")
    duplicate_capture["events"]["event-2"] = [duplicate]
    duplicate_capture["quotes"] += [dict(row, id=row["id"] + 100, event_id="event-2") for row in duplicate_capture["quotes"]]
    with pytest.raises(ImportRejected) as exc:
        resolve_fixture_event(duplicate_capture, FIXTURE)
    assert exc.value.code == "ambiguous_event_match"


def test_import_preserves_original_snapshot_provenance_and_historical_only_status():
    imported = import_fixture(_capture(), FIXTURE)
    group = imported["market_groups"][0]
    assert imported["source_run_id"] == 283
    assert imported["provider_event_id"] == "event-1"
    assert imported["identity_verification"] == "exact_competition+ordered_aliases+exact_utc_minute"
    assert group["selections"]["HOME"]["captured_at"] == CAPTURED
    assert group["selections"]["HOME"]["raw_ref"] == "raw-1"
    assert group["selections"]["HOME"]["market_id"] == "market-1x2"
    assert group["selections"]["HOME"]["selection_id"] == "selection-HOME"


def test_detailed_market_responses_keep_independent_capture_timestamps():
    capture = _capture()
    rows = _market_rows()
    for row in rows:
        row["captured_at"] = "2026-12-01T18:00:00+00:00"
    for row_id, selection, odd in ((4, "OVER", 2.0), (5, "UNDER", 1.8)):
        rows.append({
            "id": row_id,
            "event_id": "event-1",
            "competition": "España - LaLiga",
            "start_time_utc": EVENT_START,
            "raw_ref": "raw-goals-detail-response",
            "market_type": "OVER_UNDER",
            "market_period": "ft",
            "market_line": "2.5",
            "market_variant": "goals",
            "selection": selection,
            "odds_status": "active",
            "decimal_odds": odd,
            "market_id": "market-goals-2.5",
            "selection_id": f"selection-{selection}",
            "phase": "prematch",
            "captured_at": "2026-12-01T18:00:45+00:00",
            "source_updated_at": "2026-12-01T18:00:45+00:00",
            "freshness": "FRESH",
        })
    capture["quotes"] = rows

    imported = import_fixture(capture, FIXTURE)

    assert imported["status"] == "matched"
    groups = {group["market_type"]: group for group in imported["market_groups"]}
    assert groups["1X2"]["selections"]["HOME"]["captured_at"] == "2026-12-01T18:00:00+00:00"
    assert groups["GOALS_OU"]["selections"]["OVER"]["captured_at"] == "2026-12-01T18:00:45+00:00"
    assert groups["GOALS_OU"]["raw_ref"] == "raw-goals-detail-response"
    assert groups["1X2"]["raw_ref"] == "raw-1"
