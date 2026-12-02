"""Read-only adapter for persisted Winamax soccer snapshots from SurebetMonitor.

This module intentionally has no persistence path. It imports one explicitly
identified source run into memory and requires a timezone-aware reference time
for freshness checks. Its historical output is for offline replay only.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
import unicodedata
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

from engine.combo_bet_engine import CANONICAL_TEAM_ALIASES
from scraper.winamax_scraper import _kickoff_candidates_utc


BOOKMAKER = "winamax"
SOCCER = "soccer"
MAX_AGE_HOURS = 2.0
MAX_FUTURE_SKEW_SECONDS = 300.0

COMPETITIONS: dict[str, str] = {
    "LALIGA": "España - LaLiga",
    "PREMIER": "Inglaterra - Premier League",
    "HYPERMOTION": "España - Segunda División",
    "CHAMPIONSHIP": "Inglaterra - Championship",
    "BUNDESLIGA": "Alemania - Bundesliga",
    "LIGUE1": "Francia - Ligue 1 McDonald's",
    "SERIEA": "Italia - Serie A",
}


def _normalize_text(value: Any) -> str:
    text = str(value or "").strip().casefold().replace("ß", "ss").replace("ø", "o")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _team_alias_map() -> dict[str, str]:
    """Use the project's exact aliases, dropping any normalized collisions."""
    aliases: dict[str, str] = {}
    ambiguous: set[str] = set()
    for label, team_id in CANONICAL_TEAM_ALIASES.items():
        key = _normalize_text(label)
        previous = aliases.get(key)
        if previous is not None and previous != team_id:
            ambiguous.add(key)
        else:
            aliases[key] = team_id
    for key in ambiguous:
        aliases.pop(key, None)
    return aliases


_BASE_TEAM_ALIASES = _team_alias_map()

# These are explicit, reviewed spellings found in the target fixtures and the
# captured Winamax catalogue. Each group refers to one club within one league.
_EXTRA_TEAM_GROUPS: dict[str, tuple[tuple[str, ...], ...]] = {
    "LALIGA": (
        ("Racing de Santander", "Racing De Santander"),
        ("RC Deportivo de La Coruña", "Deportivo de A Coruña", "RC Deportivo de A Coruña"),
        ("RC Celta de Vigo", "Celta Vigo"),
    ),
    "PREMIER": (
        ("Coventry", "Coventry City"),
        ("Ipswich Town", "Ipswich"),
        ("Hull", "Hull City"),
        ("Leeds Utd", "Leeds"),
        ("AFC Bournemouth", "Bournemouth"),
        ("Brighton & Hove Albion", "Brighton and Hove Albion", "Brighton"),
    ),
    "HYPERMOTION": (
        ("CD Castellón", "Castellón"),
    ),
    "CHAMPIONSHIP": (
        ("Bolton Wanderers", "Bolton"),
        ("Blackburn Rovers", "Blackburn"),
        ("Swansea City", "Swansea"),
        ("Cardiff City", "Cardiff"),
        ("Charlton Athletic", "Charlton"),
        ("Birmingham City", "Birmingham"),
        ("Norwich City", "Norwich"),
        ("West Bromwich Albion", "West Bromwich"),
        ("Wolverhampton Wanderers", "Wolverhampton"),
        ("Southampton", "Southampton"),
    ),
    "BUNDESLIGA": (
        ("SC Paderborn 07", "Paderborn"),
        ("FC Augsburg", "FC Augsburgo", "Augsburgo"),
        ("1. FC Köln", "1. FC Colonia", "FC Colonia"),
        ("Borussia M'gladbach", "Borussia Mönchengladbach"),
        ("SC Freiburg", "SC Friburgo", "Friburgo"),
        ("1. FSV Mainz 05", "Mainz 05"),
        ("1. FC Union Berlin", "Unión Berlín"),
        ("Hamburger SV", "Hamburgo"),
        ("Eintracht Frankfurt", "Eintracht Fráncfort", "Frankfurt"),
        ("FC Schalke 04", "Schalke 04"),
    ),
    "LIGUE1": (
        ("Toulouse FC", "Toulouse"),
        ("Lille OSC", "Lille"),
        ("AJ Auxerre", "Auxerre"),
        ("RC Strasbourg", "Estrasburgo"),
        ("FC Lorient", "Lorient"),
        ("RC Lens", "Lens"),
        ("Le Havre AC", "Le Havre"),
        ("Angers SCO", "Angers"),
        ("Paris FC", "Paris FC"),
        ("Le Mans FC", "Le Mans"),
        ("ES Troyes AC", "Troyes"),
        ("Olympique Lyonnais", "Lyon"),
        ("Olympique de Marseille", "Marsella"),
        ("Stade Rennais", "Rennes"),
        ("Stade Brestois 29", "Brest"),
        ("OGC Nice", "Niza"),
    ),
    "SERIEA": (
        ("Bologna FC", "Bolonia", "Bologna"),
        ("AC Monza", "Monza"),
        ("Como 1907", "Como"),
        ("Frosinone Calcio", "Frosinone"),
        ("Inter de Milán", "Inter Milán", "Inter Milan", "Inter"),
        ("SS Lazio", "Lazio"),
        ("SSC Napoli", "Nápoles", "Napoli"),
        ("US Lecce", "Lecce"),
        ("Genoa CFC", "Génova"),
        ("Atalanta BC", "Atalanta Bérgamo"),
        ("Juventus FC", "Juventus Turín"),
        ("Udinese Calcio", "Udinese"),
        ("Parma Calcio", "Parma"),
        ("Venezia FC", "Venecia"),
        ("US Sassuolo", "Sassuolo"),
        ("ACF Fiorentina", "Fiorentina"),
        ("Cagliari Calcio", "Cagliari"),
        ("Torino FC", "Torino"),
    ),
}


def _build_extra_aliases() -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for competition_id, groups in _EXTRA_TEAM_GROUPS.items():
        aliases: dict[str, str] = {}
        for variants in groups:
            # Use a deterministic league-scoped key; it is not a provider ID.
            canonical = _normalize_text(variants[0])
            for variant in variants:
                normalized = _normalize_text(variant)
                previous = aliases.get(normalized)
                if previous is not None and previous != canonical:
                    raise ValueError(f"Conflicting team alias {competition_id}:{variant}")
                aliases[normalized] = canonical
        result[competition_id] = aliases
    return result


_EXTRA_TEAM_ALIASES = _build_extra_aliases()


class ImportRejected(ValueError):
    """A source record cannot be safely associated or used."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _parse_aware_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        return value.astimezone(timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _to_iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _freshness(captured_at: Any, as_of: datetime) -> dict[str, Any]:
    captured = _parse_aware_datetime(captured_at)
    if captured is None:
        return {"freshness": "UNKNOWN", "age_seconds": None, "rejection_reason": "invalid_timestamp"}
    age = (as_of - captured).total_seconds()
    if age < -MAX_FUTURE_SKEW_SECONDS:
        return {"freshness": "UNKNOWN", "age_seconds": round(age, 2), "rejection_reason": "future_clock_skew"}
    age = max(0.0, age)
    if age > MAX_AGE_HOURS * 3600:
        return {"freshness": "STALE", "age_seconds": round(age, 2), "rejection_reason": "exceeded_max_age"}
    return {"freshness": "FRESH", "age_seconds": round(age, 2), "rejection_reason": "ok"}


def _readonly_connection(database: str | Path) -> sqlite3.Connection:
    path = Path(database).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def read_capture(database: str | Path, run_id: int, as_of: str | datetime) -> dict[str, Any]:
    """Read one Winamax run and its soccer snapshots without opening writes."""
    reference = _parse_aware_datetime(as_of)
    if reference is None:
        raise ValueError("as_of must be an explicit timezone-aware timestamp")

    with closing(_readonly_connection(database)) as connection:
        run = connection.execute(
            """SELECT id, bookmaker, started_at, finished_at, status, events_seen,
                      records_saved, bytes_transferred
               FROM scraper_runs WHERE id = ? AND bookmaker = ?""",
            (int(run_id), BOOKMAKER),
        ).fetchone()
        if run is None:
            raise ImportRejected("run_not_found", f"Winamax run {run_id} was not found")
        if str(run["status"] or "").casefold() != "ok":
            raise ImportRejected("run_not_successful", f"Winamax run {run_id} is not successful")
        started = _parse_aware_datetime(run["started_at"])
        finished = _parse_aware_datetime(run["finished_at"])
        if started is None or finished is None or finished < started:
            raise ImportRejected("invalid_run_interval", f"Winamax run {run_id} has invalid timestamps")

        # The source schema has no run_id foreign key on odds_snapshots. Reject
        # overlapping Winamax runs rather than guessing which one wrote a row.
        intervals = connection.execute(
            """SELECT id, started_at, finished_at FROM scraper_runs
               WHERE bookmaker = ? AND started_at IS NOT NULL AND finished_at IS NOT NULL""",
            (BOOKMAKER,),
        ).fetchall()
        overlaps = []
        for candidate in intervals:
            other_start = _parse_aware_datetime(candidate["started_at"])
            other_end = _parse_aware_datetime(candidate["finished_at"])
            if other_start is None or other_end is None:
                continue
            if int(candidate["id"]) != int(run_id) and max(started, other_start) <= min(finished, other_end):
                overlaps.append(int(candidate["id"]))
        if overlaps:
            raise ImportRejected("overlapping_run_intervals", f"Run interval overlaps Winamax runs {overlaps}")

        rows = connection.execute(
            """SELECT id, bookmaker, event_id, sport, competition, market_type,
                      market_period, market_line, market_variant, selection,
                      market_id, selection_id, decimal_odds, odds_status, phase,
                      start_time_utc, captured_at, source_updated_at, event_url,
                      raw_ref, scraper_version
               FROM odds_snapshots
               WHERE bookmaker = ? AND sport = 'soccer'
                 AND captured_at >= ? AND captured_at <= ?
               ORDER BY id""",
            (BOOKMAKER, run["started_at"], run["finished_at"]),
        ).fetchall()

        soccer_rows: list[dict[str, Any]] = []
        event_ids: set[str] = set()
        for row in rows:
            captured = _parse_aware_datetime(row["captured_at"])
            if captured is None or not (started <= captured <= finished):
                continue
            freshness = _freshness(row["captured_at"], reference)
            record = dict(row)
            record["source_run_id"] = int(run_id)
            record["freshness"] = freshness["freshness"]
            record["age_seconds"] = freshness["age_seconds"]
            record["freshness_rejection_reason"] = freshness["rejection_reason"]
            soccer_rows.append(record)
            event_ids.add(str(row["event_id"]))

        event_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if event_ids:
            placeholders = ",".join("?" for _ in event_ids)
            event_rows = connection.execute(
                f"""SELECT bookmaker, event_id, sport, competition, participants,
                           start_time_utc, phase, event_url, first_seen_at, last_seen_at
                    FROM events WHERE bookmaker = ? AND sport = 'soccer'
                      AND event_id IN ({placeholders})""",
                (BOOKMAKER, *sorted(event_ids)),
            ).fetchall()
            for event in event_rows:
                event_id = str(event["event_id"])
                event_map[event_id].append(dict(event))

    run_record = dict(run)
    run_record["started_at_utc"] = _to_iso_utc(started)
    run_record["finished_at_utc"] = _to_iso_utc(finished)
    return {
        "source_database": str(Path(database).expanduser().resolve()),
        "source_run": run_record,
        "as_of": _to_iso_utc(reference),
        "max_age_hours": MAX_AGE_HOURS,
        "max_future_skew_seconds": MAX_FUTURE_SKEW_SECONDS,
        "quotes": soccer_rows,
        "events": event_map,
        "metadata_limitation": "event participants are read from the mutable current events catalogue; odds row IDs and original timestamps remain preserved",
    }


def _team_name(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("short_name") or value.get("id") or "").strip()
    return str(value or "").strip()


def _team_identity(competition_id: str, name: Any) -> str | None:
    normalized = _normalize_text(_team_name(name))
    if not normalized:
        return None
    scoped = _EXTRA_TEAM_ALIASES.get(competition_id, {}).get(normalized)
    if scoped is not None:
        return scoped
    return _BASE_TEAM_ALIASES.get(normalized, f"raw:{normalized}")


def _participant_pair(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, str) or value.count("|") != 1:
        return None
    home, away = (part.strip() for part in value.split("|", 1))
    if not home or not away:
        return None
    return home, away


def _minute(value: Any) -> datetime | None:
    parsed = _parse_aware_datetime(value)
    if parsed is None:
        return None
    return parsed.replace(second=0, microsecond=0)


def resolve_fixture_event(capture: dict[str, Any], fixture: dict[str, Any]) -> dict[str, Any]:
    """Match one fixture by exact league, ordered teams, and exact UTC minute."""
    competition_id = str(fixture.get("competition_id") or "").strip().upper()
    expected_competition = COMPETITIONS.get(competition_id)
    if expected_competition is None:
        raise ImportRejected("unsupported_competition", f"Unsupported competition_id {competition_id!r}")

    home_name = _team_name(fixture.get("home_team") or fixture.get("home_name") or fixture.get("home"))
    away_name = _team_name(fixture.get("away_team") or fixture.get("away_name") or fixture.get("away"))
    home_id = _team_identity(competition_id, home_name)
    away_id = _team_identity(competition_id, away_name)
    if not home_id or not away_id:
        raise ImportRejected("missing_fixture_teams", "Fixture is missing an ordered team identity")

    candidates = _kickoff_candidates_utc(fixture.get("date") or fixture.get("start_time_utc"))
    target_minutes = {value.replace(second=0, microsecond=0) for value in candidates}
    if not target_minutes:
        raise ImportRejected("invalid_fixture_kickoff", "Fixture kickoff has no valid UTC interpretation")

    quotes_by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for quote in capture["quotes"]:
        quotes_by_event[str(quote["event_id"])].append(quote)

    matches: list[dict[str, Any]] = []
    for event_id, event_variants in capture["events"].items():
        # SurebetMonitor can store the same event twice: once with a display
        # competition and once with its internal source code. Accept that only
        # when participant, kickoff, phase, and URL metadata are identical.
        identity_profiles = {
            (row.get("participants"), _minute(row.get("start_time_utc")), row.get("phase"), row.get("event_url"))
            for row in event_variants
        }
        if len(identity_profiles) != 1:
            continue
        exact_variants = [row for row in event_variants if row.get("competition") == expected_competition]
        if not exact_variants:
            continue
        event = exact_variants[0]
        pair = _participant_pair(event.get("participants"))
        if pair is None:
            continue
        event_home = _team_identity(competition_id, pair[0])
        event_away = _team_identity(competition_id, pair[1])
        if (event_home, event_away) != (home_id, away_id):
            continue
        catalog_minute = _minute(event.get("start_time_utc"))
        if catalog_minute is None or catalog_minute not in target_minutes:
            continue

        event_quotes = quotes_by_event.get(str(event_id), [])
        if not event_quotes:
            continue
        snapshot_competitions = {quote.get("competition") for quote in event_quotes}
        snapshot_kickoffs = {_minute(quote.get("start_time_utc")) for quote in event_quotes}
        if snapshot_competitions != {expected_competition} or snapshot_kickoffs != {catalog_minute}:
            continue
        matches.append({"event": event, "quotes": event_quotes, "home_identity": home_id, "away_identity": away_id})

    if len(matches) != 1:
        code = "event_not_found" if not matches else "ambiguous_event_match"
        raise ImportRejected(code, f"Expected one event match; found {len(matches)}")
    return matches[0]


def _decimal_line(value: Any) -> str | None:
    if value is None or not str(value).strip():
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return format(number.normalize(), "f")


def _canonical_market(row: dict[str, Any]) -> tuple[str, str, str | None, str | None]:
    raw_type = str(row.get("market_type") or "").strip().upper().replace("-", "_").replace(" ", "_")
    raw_variant = _normalize_text(row.get("market_variant"))
    period_raw = _normalize_text(row.get("market_period"))
    period = "FT" if period_raw in {"ft", "full time", "fulltime", "match", "regular time"} else (period_raw.upper() or "UNKNOWN")
    line = _decimal_line(row.get("market_line"))

    if raw_type in {"1X2", "MATCH_RESULT", "FULL_TIME_RESULT"} and line is None and not raw_variant:
        return "1X2", period, None, None
    if raw_type in {"DOUBLE_CHANCE", "DOUBLECHANCE"} and line is None:
        return "DOUBLE_CHANCE", period, None, None
    if raw_type in {"BTTS", "BOTH_TEAMS_TO_SCORE"} and line is None:
        return "BTTS", period, None, None
    if raw_type in {"OVER_UNDER", "TOTALS", "TOTAL"}:
        variants = {
            "goal": "GOALS_OU", "goals": "GOALS_OU", "total goals": "GOALS_OU",
            "card": "CARDS_OU", "cards": "CARDS_OU", "total cards": "CARDS_OU",
            "corner": "CORNERS_OU", "corners": "CORNERS_OU", "total corners": "CORNERS_OU",
        }
        market = variants.get(raw_variant)
        if market and line is not None:
            return market, period, line, raw_variant
    return "UNSUPPORTED", period, line, raw_variant or raw_type.lower()


def _canonical_selection(market: str, raw: Any) -> str | None:
    value = _normalize_text(raw)
    aliases = {
        "1X2": {"home": "HOME", "1": "HOME", "home team": "HOME", "draw": "DRAW", "x": "DRAW", "tie": "DRAW", "away": "AWAY", "2": "AWAY", "away team": "AWAY"},
        "DOUBLE_CHANCE": {"1x": "1X", "home draw": "1X", "home or draw": "1X", "12": "12", "home away": "12", "home or away": "12", "x2": "X2", "draw away": "X2", "draw or away": "X2"},
        "GOALS_OU": {"over": "OVER", "more": "OVER", "under": "UNDER", "less": "UNDER"},
        "CARDS_OU": {"over": "OVER", "more": "OVER", "under": "UNDER", "less": "UNDER"},
        "CORNERS_OU": {"over": "OVER", "more": "OVER", "under": "UNDER", "less": "UNDER"},
        "BTTS": {"yes": "YES", "si": "YES", "true": "YES", "no": "NO", "false": "NO"},
    }
    return aliases.get(market, {}).get(value)


def _canonical_status(value: Any) -> str:
    status = _normalize_text(value)
    if status in {"active", "open", "available"}:
        return "active"
    if status in {"suspended", "paused", "temporarily suspended"}:
        return "suspended"
    if status in {"removed", "withdrawn", "closed", "cancelled", "canceled", "settled", "void", "deleted"}:
        return "removed"
    return "unknown"


def _usable_odd(value: Any) -> float | None:
    try:
        odd = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return odd if math.isfinite(odd) and odd > 1.0 else None


_REQUIRED_SELECTIONS = {
    "1X2": {"HOME", "DRAW", "AWAY"},
    "DOUBLE_CHANCE": {"1X", "12", "X2"},
    "GOALS_OU": {"OVER", "UNDER"},
    "CARDS_OU": {"OVER", "UNDER"},
    "CORNERS_OU": {"OVER", "UNDER"},
    "BTTS": {"YES", "NO"},
}


def market_groups(capture: dict[str, Any], event_quotes: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize and deduplicate only exact duplicate snapshot rows."""
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for raw in event_quotes:
        market, period, line, variant = _canonical_market(raw)
        selection = _canonical_selection(market, raw.get("selection"))
        status = _canonical_status(raw.get("odds_status"))
        odd = _usable_odd(raw.get("decimal_odds"))
        raw_ref = str(raw.get("raw_ref") or "")
        capture_token = raw_ref or f"@{raw.get('captured_at') or 'unknown-time'}"
        key = (capture_token, market, period, line, variant, str(raw.get("market_id") or ""), str(raw.get("phase") or ""))
        row = dict(raw)
        row.update({"canonical_market": market, "canonical_period": period, "canonical_line": line,
                    "canonical_variant": variant, "canonical_selection": selection,
                    "canonical_status": status, "usable_odd": odd})
        grouped[key].append(row)

    result: list[dict[str, Any]] = []
    for key, rows in grouped.items():
        selections: dict[str, dict[str, Any]] = {}
        conflicts: list[str] = []
        unknown_selection_rows = 0
        for row in rows:
            selection = row["canonical_selection"]
            if selection is None:
                unknown_selection_rows += 1
                continue
            existing = selections.get(selection)
            signature = (
                row["canonical_status"], row["usable_odd"], row.get("odds_status"),
                row.get("market_id"), row.get("selection_id"), row.get("captured_at"),
                row.get("source_updated_at"), row.get("phase"),
            )
            if existing is None:
                selections[selection] = {"signature": signature, "row": row, "snapshot_ids": [int(row["id"])]}
            else:
                if existing["signature"] == signature:
                    existing["snapshot_ids"].append(int(row["id"]))
                else:
                    conflicts.append(selection)

        market = key[1]
        required = _REQUIRED_SELECTIONS.get(market, set())
        present = set(selections)
        complete = bool(required) and required.issubset(present) and not conflicts and unknown_selection_rows == 0
        active_complete = complete and all(
            selections[name]["row"]["canonical_status"] == "active"
            and selections[name]["row"]["usable_odd"] is not None
            and selections[name]["row"].get("freshness") == "FRESH"
            for name in required
        )
        if not complete:
            group_status = "incomplete" if not conflicts else "conflicting_duplicates"
        elif active_complete:
            group_status = "active_complete"
        else:
            statuses = {selections[name]["row"]["canonical_status"] for name in required}
            if "suspended" in statuses:
                group_status = "suspended"
            elif "removed" in statuses:
                group_status = "removed"
            elif any(selections[name]["row"].get("freshness") != "FRESH" for name in required):
                group_status = "stale_or_unknown"
            else:
                group_status = "invalid_price_or_status"

        result.append({
            "raw_ref": rows[0].get("raw_ref"),
            "capture_group": key[0],
            "market_type": market,
            "period": key[2],
            "line": key[3],
            "variant": key[4],
            "market_id": key[5] or None,
            "phase": key[6] or None,
            "status": group_status,
            "complete": complete,
            "active_complete": active_complete,
            "required_selections": sorted(required),
            "selections": {
                name: {
                    "status": value["row"]["canonical_status"],
                    "decimal_odds": value["row"].get("usable_odd"),
                    "snapshot_ids": sorted(value["snapshot_ids"]),
                    "captured_at": value["row"].get("captured_at"),
                    "source_updated_at": value["row"].get("source_updated_at"),
                    "raw_ref": value["row"].get("raw_ref"),
                    "market_id": value["row"].get("market_id"),
                    "selection_id": value["row"].get("selection_id"),
                    "phase": value["row"].get("phase"),
                    "freshness": value["row"].get("freshness"),
                    "source_status": value["row"].get("odds_status"),
                }
                for name, value in selections.items()
            },
            "conflicting_selections": sorted(set(conflicts)),
            "unknown_selection_rows": unknown_selection_rows,
            "snapshot_ids": sorted(int(row["id"]) for row in rows),
        })
    return result


def import_fixture(capture: dict[str, Any], fixture: dict[str, Any]) -> dict[str, Any]:
    """Return one fixture's in-memory import, retaining quote provenance."""
    try:
        resolved = resolve_fixture_event(capture, fixture)
    except ImportRejected as exc:
        return {
            "status": "rejected",
            "reason_code": exc.code,
            "reason": str(exc),
            "fixture": fixture,
            "market_groups": [],
        }

    event = resolved["event"]
    groups = market_groups(capture, resolved["quotes"])
    current_catalog_as_of = event.get("last_seen_at")
    return {
        "status": "matched",
        "reason_code": None,
        "fixture": fixture,
        "identity_verification": "exact_competition+ordered_aliases+exact_utc_minute",
        "provider_event_id": str(event["event_id"]),
        "provider_competition": event.get("competition"),
        "provider_participants": event.get("participants"),
        "provider_start_time_utc": event.get("start_time_utc"),
        "provider_catalog_last_seen_at": current_catalog_as_of,
        "event_metadata_source": "mutable_current_events_catalogue",
        "source_run_id": int(capture["source_run"]["id"]),
        "market_groups": groups,
    }


def summarize_imports(imports: list[dict[str, Any]]) -> dict[str, Any]:
    by_competition: dict[str, dict[str, int]] = defaultdict(lambda: {"fixtures": 0, "matched": 0, "complete_1x2": 0, "fresh_active_1x2": 0})
    matched = complete_1x2 = fresh_active_1x2 = 0
    value_market_groups: dict[str, int] = defaultdict(int)
    status_counts: dict[str, int] = defaultdict(int)
    for item in imports:
        comp = str(item.get("fixture", {}).get("competition_id") or "unknown")
        stats = by_competition[comp]
        stats["fixtures"] += 1
        if item.get("status") != "matched":
            continue
        matched += 1
        stats["matched"] += 1
        for group in item.get("market_groups", []):
            status_counts[group["status"]] += 1
            value_market_groups[group["market_type"]] += 1
            if group["market_type"] == "1X2" and group["complete"]:
                complete_1x2 += 1
                stats["complete_1x2"] += 1
            if group["market_type"] == "1X2" and group["active_complete"]:
                fresh_active_1x2 += 1
                stats["fresh_active_1x2"] += 1
    return {
        "fixtures": len(imports),
        "matched": matched,
        "unmatched_or_ambiguous": len(imports) - matched,
        "complete_1x2_groups": complete_1x2,
        "fresh_active_complete_1x2_groups": fresh_active_1x2,
        "market_groups_by_type": dict(sorted(value_market_groups.items())),
        "market_group_statuses": dict(sorted(status_counts.items())),
        "by_competition": dict(sorted(by_competition.items())),
    }


def build_report(database: str | Path, run_id: int, as_of: str | datetime, fixtures: list[dict[str, Any]]) -> dict[str, Any]:
    capture = read_capture(database, run_id, as_of)
    imports = [import_fixture(capture, fixture) for fixture in fixtures]
    return {
        "historical_replay_only": True,
        "publishable": False,
        "source_run": capture["source_run"],
        "source_database": capture["source_database"],
        "as_of": capture["as_of"],
        "freshness_policy": {"max_age_hours": capture["max_age_hours"], "max_future_skew_seconds": capture["max_future_skew_seconds"]},
        "snapshot_rows_read": len(capture["quotes"]),
        "unique_event_ids": len(capture["events"]),
        "event_catalog_rows": sum(len(rows) for rows in capture["events"].values()),
        "metadata_limitation": capture["metadata_limitation"],
        "summary": summarize_imports(imports),
        "fixtures": imports,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline, read-only import report for persisted Winamax soccer snapshots")
    parser.add_argument("--database", required=True, help="SurebetMonitor SQLite database")
    parser.add_argument("--run-id", required=True, type=int, help="Explicit scraper_runs.id")
    parser.add_argument("--as-of", required=True, help="Explicit timezone-aware ISO timestamp")
    parser.add_argument("--source-data", default="web/data/data.json", help="PrediccionsLliga JSON containing odds_alerts")
    args = parser.parse_args(argv)

    source_path = Path(args.source_data)
    try:
        source = json.loads(source_path.read_text(encoding="utf-8"))
        fixtures = source.get("odds_alerts")
        if not isinstance(fixtures, list):
            raise ValueError("source data does not contain an odds_alerts array")
        report = build_report(args.database, args.run_id, args.as_of, fixtures)
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
