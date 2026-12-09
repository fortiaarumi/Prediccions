"""Source-independent, validated odds refresh for the existing web snapshot.

This module accepts a normalized capture manifest. It never fetches odds, runs
the prediction model, writes a database, or publishes data. Applying a refresh
is an explicit CLI operation implemented by the wrapper script.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from engine.combo_bet_engine import ComboBetEngine
from engine.value_bet_engine import ValueBetEngine


SNAPSHOT_SCHEMA = "prediccions.validated-odds-capture/v1"
MAX_AGE_SECONDS = 2 * 60 * 60
MAX_FUTURE_SKEW_SECONDS = 300
APPLY_AS_OF_TOLERANCE_SECONDS = 60
MAX_SELECTION_CAPTURE_SKEW_SECONDS = 60

_REQUIRED = {
    "1X2": {"HOME", "DRAW", "AWAY"},
    "DOUBLE_CHANCE": {"HOME_OR_DRAW", "HOME_OR_AWAY", "DRAW_OR_AWAY"},
    "GOALS_OU": {"OVER", "UNDER"},
    "BTTS": {"YES", "NO"},
    "CARDS_OU": {"OVER", "UNDER"},
    "CORNERS_OU": {"OVER", "UNDER"},
}
_QUOTE_FIELDS = (
    "1X2", "double_chance", "goals", "over_under_2_5", "team_goals",
    "btts", "cards", "corners", "dnb", "market_status", "market_groups",
)
_FINISHED_STATUSES = {"FINISHED", "ENDED", "CANCELLED", "CANCELED", "LIVE", "IN_PLAY", "SUSPENDED"}


class SnapshotRejected(ValueError):
    """The input manifest is malformed or cannot be used safely."""


def _parse_aware(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return result.astimezone(timezone.utc) if result.tzinfo else None


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _team(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("name") or value.get("short_name") or value.get("id")
    return str(value or "").strip()


def _plain(value: Any) -> str:
    text = unicodedata.normalize("NFD", str(value or "").casefold())
    return "".join(char for char in text if unicodedata.category(char) != "Mn")


def _date_key(value: Any) -> str | None:
    text = str(value or "").strip()
    for pattern in ("%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            pass
    parsed = _parse_aware(text)
    return parsed.astimezone(ZoneInfo("Europe/Madrid")).date().isoformat() if parsed else None


def _kickoff(value: Any) -> datetime | None:
    text = str(value or "").strip()
    parsed = _parse_aware(text)
    if parsed:
        return parsed
    for pattern in ("%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            naive = datetime.strptime(text, pattern)
            return naive.replace(tzinfo=ZoneInfo("Europe/Madrid")).astimezone(timezone.utc)
        except ValueError:
            pass
    return None


def _group_key(group: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(group.get("market_type") or ""),
        str(group.get("period") or "ft"),
        str(group.get("variant") or ""),
        str(group.get("line") or ""),
    )


def _validate_group(
    group: Any,
    source_capture_ids: set[str],
    as_of: datetime,
    *,
    max_age_seconds: int,
    max_future_skew_seconds: int,
) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(group, dict):
        return None, "invalid_market_group"
    market = str(group.get("market_type") or "")
    required = _REQUIRED.get(market)
    if not required:
        return None, "unsupported_market"
    if group.get("complete") is not True:
        return None, "incomplete_or_inactive_market"
    if group.get("active_complete") is not True:
        status = str(group.get("status") or "").casefold()
        if status in {"stale_or_unknown", "stale", "unknown"}:
            return None, "stale_market_group"
        if status in {"suspended", "removed", "invalid_price_or_status"}:
            return None, "inactive_market_group"
        return None, "incomplete_or_inactive_market"
    if market != "1X2" and str(group.get("period") or "ft").casefold() not in {"ft", "full_time", "fulltime"}:
        return None, "unsupported_period"
    raw_ref = str(group.get("raw_ref") or "").strip()
    capture_group = str(group.get("capture_group") or "").strip()
    if not raw_ref or capture_group != raw_ref:
        return None, "missing_or_inconsistent_raw_ref"
    group_capture_id = str(group.get("capture_id") or "")
    if group_capture_id not in source_capture_ids:
        return None, "market_capture_id_mismatch"
    selections = group.get("selections")
    if not isinstance(selections, dict) or set(selections) != required:
        return None, "selection_set_mismatch"

    capture_times: set[datetime] = set()
    source_refs: set[str] = set()
    normalized: dict[str, dict[str, Any]] = {}
    for code in sorted(required):
        row = selections.get(code)
        if not isinstance(row, dict) or row.get("status") != "active" or row.get("freshness") != "FRESH":
            return None, "selection_not_fresh_active"
        try:
            odd = float(row.get("decimal_odds"))
        except (TypeError, ValueError):
            return None, "invalid_decimal_odds"
        if not math.isfinite(odd) or odd <= 1.0:
            return None, "invalid_decimal_odds"
        captured = _parse_aware(row.get("captured_at"))
        if captured is None:
            return None, "invalid_capture_timestamp"
        age = (as_of - captured).total_seconds()
        if age < -max_future_skew_seconds:
            return None, "future_capture_timestamp"
        if age > max_age_seconds:
            return None, "stale_quote"
        ref = str(row.get("raw_ref") or "").strip()
        if ref != raw_ref:
            return None, "selection_raw_ref_mismatch"
        capture_times.add(captured)
        source_refs.add(ref)
        normalized[code] = {
            **row,
            "decimal_odds": odd,
            "captured_at": _iso(captured),
        }
    if len(source_refs) != 1:
        return None, "mixed_selection_captures"
    # SurebetMonitor persists selections as separate SQLite rows. Their
    # original timestamps naturally differ by milliseconds even when the
    # same raw market capture produced all selections. Keep every original
    # timestamp, but reject groups spread over a minute as mixed captures.
    if not capture_times or (max(capture_times) - min(capture_times)).total_seconds() > MAX_SELECTION_CAPTURE_SKEW_SECONDS:
        return None, "mixed_selection_captures"
    group_time = max(capture_times)
    result = copy.deepcopy(group)
    result["market_type"] = market
    result["period"] = "ft" if str(group.get("period") or "ft").casefold() in {"ft", "full_time", "fulltime"} else str(group.get("period"))
    result["capture_id"] = group_capture_id
    result["raw_ref"] = raw_ref
    result["captured_at"] = _iso(group_time)
    result["selections"] = normalized
    return result, None


def _select_groups(
    fixture: dict[str, Any], source_capture_ids: set[str], as_of: datetime,
    *, max_age_seconds: int, max_future_skew_seconds: int,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    selected: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    rejected: list[dict[str, str]] = []
    for raw_group in fixture.get("groups", []) if isinstance(fixture.get("groups"), list) else []:
        group, reason = _validate_group(
            raw_group, source_capture_ids, as_of,
            max_age_seconds=max_age_seconds,
            max_future_skew_seconds=max_future_skew_seconds,
        )
        if reason:
            market_name = raw_group.get("market_type") if isinstance(raw_group, dict) else None
            rejected.append({"market_type": str(market_name or "unknown"), "reason": reason})
            continue
        selected[_group_key(group)].append(group)

    output: list[dict[str, Any]] = []
    for key, candidates in selected.items():
        candidates.sort(key=lambda item: _parse_aware(item["captured_at"]) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        newest_at = candidates[0]["captured_at"]
        newest = [item for item in candidates if item["captured_at"] == newest_at]
        if len({item.get("raw_ref") for item in newest}) != 1:
            rejected.append({"market_type": key[0], "reason": "ambiguous_same_time_market_groups"})
            continue
        output.append(newest[0])
    output.sort(key=lambda item: _group_key(item))
    return output, rejected


def _existing_is_newer(match: dict[str, Any], incoming_at: datetime) -> bool:
    existing = match.get("odds_winamax")
    if not isinstance(existing, dict):
        return False
    existing_at = _parse_aware(existing.get("captured_at"))
    if existing_at is None:
        return False
    # Keep any later capture, even if a separate freshness check will reject it.
    return existing_at >= incoming_at


def _selection_codes(group: dict[str, Any]) -> dict[str, str]:
    market = group["market_type"]
    if market == "1X2":
        return {"HOME": "1", "DRAW": "X", "AWAY": "2"}
    if market == "DOUBLE_CHANCE":
        return {"HOME_OR_DRAW": "1X", "HOME_OR_AWAY": "12", "DRAW_OR_AWAY": "X2"}
    if market == "BTTS":
        return {"YES": "yes", "NO": "no"}
    return {"OVER": "over", "UNDER": "under"}


def _market_maps(groups: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "1X2": {}, "double_chance": {}, "goals": {}, "over_under_2_5": {},
        "team_goals": {}, "btts": {}, "cards": {}, "corners": {},
        "market_status": {}, "market_groups": [],
    }
    for group in groups:
        market = group["market_type"]
        line = str(group.get("line") or "")
        period = str(group.get("period") or "ft").casefold()
        variant = str(group.get("variant") or "").casefold()
        raw_values = {code: float(group["selections"][code]["decimal_odds"]) for code in group["selections"]}
        if market == "1X2":
            result["1X2"] = {key: raw_values[code] for code, key in _selection_codes(group).items()}
        elif market == "DOUBLE_CHANCE":
            result["double_chance"].update({key: raw_values[code] for code, key in _selection_codes(group).items()})
        elif market == "BTTS":
            if period == "ft":
                result["btts"].update({key: raw_values[code] for code, key in _selection_codes(group).items()})
        elif market == "GOALS_OU" and period == "ft" and variant in {"", "goals", "goals_total", "total_goals"}:
            over = raw_values.get("OVER")
            under = raw_values.get("UNDER")
            if line == "2.5":
                result["over_under_2_5"] = {"over": over, "under": under}
            if line:
                result["goals"][f"Over {line}"] = over
                result["goals"][f"Under {line}"] = under
        elif market in {"CARDS_OU", "CORNERS_OU"} and period == "ft":
            container = "cards" if market == "CARDS_OU" else "corners"
            if line:
                result[container][f"Over {line}"] = raw_values.get("OVER")
                result[container][f"Under {line}"] = raw_values.get("UNDER")

        status_key = "|".join(_group_key(group))
        result["market_status"][status_key] = {
            "valid": True,
            "stale": False,
            "suspended": False,
            "rejection_reason": "ok",
            "captured_at": group["captured_at"],
        }
        result["market_groups"].append({
            "market_type": market,
            "period": period,
            "line": line or None,
            "variant": group.get("variant"),
            "source_capture_id": group.get("capture_id"),
            "raw_ref": group["raw_ref"],
            "captured_at": group["captured_at"],
            "selections": copy.deepcopy(group["selections"]),
        })
    return result


def _line_match(selection: str, line: str) -> bool:
    target = re.sub(r"\.0+$", "", line.replace(",", "."))
    numbers = re.findall(r"\d+(?:[.,]\d+)?", selection)
    return any(re.sub(r"\.0+$", "", number.replace(",", ".")) == target for number in numbers)


def _market_row(match: dict[str, Any], group: dict[str, Any], selection_code: str) -> dict[str, Any] | None:
    detail = match.get("match_details") if isinstance(match.get("match_details"), dict) else {}
    rows = detail.get("markets_analysis") if isinstance(detail.get("markets_analysis"), list) else []
    market = group["market_type"]
    line = str(group.get("line") or "")
    category_map = {
        "1X2": {"1x2"},
        "DOUBLE_CHANCE": {"doble oportunidad", "doble oportunitat", "double chance"},
        "GOALS_OU": {"total gols", "total goals"},
        "BTTS": {"ambdos marquen", "ambos equipos marcan", "btts"},
        "CARDS_OU": {"total targetes", "targetes", "total cards", "cards", "total tarjetas", "tarjetas"},
        "CORNERS_OU": {"total corners", "corners"},
    }
    categories = category_map.get(market, set())
    for row in rows:
        if not isinstance(row, dict) or _plain(row.get("category")) not in categories:
            continue
        selection = _plain(row.get("selection"))
        if market == "1X2":
            prefix = {"HOME": "1", "DRAW": "x", "AWAY": "2"}.get(selection_code)
            if prefix and selection.startswith(prefix):
                return row
        elif market == "DOUBLE_CHANCE":
            prefix = {"HOME_OR_DRAW": "1x", "HOME_OR_AWAY": "12", "DRAW_OR_AWAY": "x2"}.get(selection_code)
            if prefix and selection.startswith(prefix):
                return row
        elif market == "BTTS":
            if (selection_code == "YES" and ("si" in selection or "yes" in selection)) or (
                selection_code == "NO" and "no" in selection and "si" not in selection
            ):
                return row
        else:
            sides = {"mes de", "over", "more than"} if selection_code == "OVER" else {"menys de", "under", "less than"}
            if any(selection.startswith(side) for side in sides) and _line_match(selection, line):
                return row
    return None


def _direct_probability(match: dict[str, Any], group: dict[str, Any], selection_code: str) -> tuple[float | None, float]:
    market = group["market_type"]
    if market == "1X2":
        key = {"HOME": "prob_1", "DRAW": "prob_x", "AWAY": "prob_2"}.get(selection_code)
        value = match.get(key) if key else None
        return (float(value), 0.0) if value is not None else (None, 0.0)
    if market == "DOUBLE_CHANCE":
        p1, px, p2 = (match.get(key) for key in ("prob_1", "prob_x", "prob_2"))
        if any(value is None for value in (p1, px, p2)):
            return None, 0.0
        value = {
            "HOME_OR_DRAW": float(p1) + float(px),
            "HOME_OR_AWAY": float(p1) + float(p2),
            "DRAW_OR_AWAY": float(px) + float(p2),
        }.get(selection_code)
        return (value, 0.0) if value is not None else (None, 0.0)
    if market == "GOALS_OU" and str(group.get("line")) == "2.5":
        key = "prob_over_25" if selection_code == "OVER" else "prob_under_25"
        value = match.get(key)
        return (float(value), 0.0) if value is not None else (None, 0.0)
    if market == "BTTS":
        key = "prob_btts_yes" if selection_code == "YES" else "prob_btts_no"
        value = match.get(key)
        return (float(value), 0.0) if value is not None else (None, 0.0)
    if market in {"CARDS_OU", "CORNERS_OU"}:
        line_digits = str(group.get("line") or "").replace(".", "")
        known_lines = {"CARDS_OU": {"35", "45"}, "CORNERS_OU": {"85", "95"}}
        if line_digits not in known_lines[market]:
            return None, 0.0
        prefix = "prob_over_cards_" if market == "CARDS_OU" else "prob_over_corners_"
        over = match.get(prefix + line_digits)
        if over is None:
            return None, 0.0
        probability = float(over) if selection_code == "OVER" else 100.0 - float(over)
        return probability, 0.0
    return None, 0.0


def _probability(match: dict[str, Any], group: dict[str, Any], selection_code: str) -> tuple[float | None, float]:
    row = _market_row(match, group, selection_code)
    if row:
        try:
            return float(row.get("prob")), float(row.get("prob_push") or 0.0)
        except (TypeError, ValueError):
            pass
    return _direct_probability(match, group, selection_code)


def _selection_label(match: dict[str, Any], group: dict[str, Any], code: str) -> tuple[str, str]:
    home = _team(match.get("home_team")) or "Local"
    away = _team(match.get("away_team")) or "Visitant"
    market = group["market_type"]
    line = str(group.get("line") or "")
    if market == "1X2":
        return ({"HOME": f"1 - Victòria {home}", "DRAW": "X - Empat", "AWAY": f"2 - Victòria {away}"}[code], "1X2")
    if market == "DOUBLE_CHANCE":
        return ({"HOME_OR_DRAW": f"1X - {home} o Empat", "HOME_OR_AWAY": f"12 - {home} o {away}", "DRAW_OR_AWAY": f"X2 - Empat o {away}"}[code], "Doble Oportunitat")
    if market == "GOALS_OU":
        return (f"{'Més' if code == 'OVER' else 'Menys'} de {line} Gols", "Gols")
    if market == "BTTS":
        return (f"Ambdós Equips Marquen ({'Sí' if code == 'YES' else 'No'})", "BTTS")
    if market == "CARDS_OU":
        return (f"{'Més' if code == 'OVER' else 'Menys'} de {line} Targetes", "Targetes")
    if market == "CORNERS_OU":
        return (f"{'Més' if code == 'OVER' else 'Menys'} de {line} Córners", "Córners")
    return (f"{market} {code}", market)


def _is_winamax_market(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    labels = (item.get("bookie"), item.get("bookmaker"), item.get("provenance"), item.get("source"))
    return any(str(value or "").strip().casefold().startswith("winamax") for value in labels)


def _refresh_market_rows(match: dict[str, Any], groups: list[dict[str, Any]]) -> None:
    detail = match.get("match_details")
    if not isinstance(detail, dict) or not isinstance(detail.get("markets_analysis"), list):
        return
    for group in groups:
        for code in group["selections"]:
            row = _market_row(match, group, code)
            if row is None:
                continue
            odd = float(group["selections"][code]["decimal_odds"])
            model_prob, push_prob = _probability(match, group, code)
            row["odd_winamax"] = odd
            row["freshness_winamax"] = "FRESH"
            row["provenance_winamax"] = "WINAMAX"
            if model_prob is not None:
                calc = ValueBetEngine().calculate_market_value(model_prob / 100.0, odd, push_prob / 100.0)
                row["ev_winamax"] = calc["ev_pct"]
            else:
                row["ev_winamax"] = None
                calc = None
            try:
                best_odd = float(row.get("best_odd") or 0.0)
            except (TypeError, ValueError):
                best_odd = 0.0
            best_bookie = str(row.get("best_bookie") or "")
            if odd > best_odd or best_bookie.casefold() == "winamax":
                row["best_odd"] = odd
                row["best_bookie"] = "Winamax"
                if calc is not None:
                    row["best_ev"] = calc["ev_pct"]


def _single_markets(match: dict[str, Any], groups: list[dict[str, Any]], source_capture_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    engine = ValueBetEngine()
    all_markets: list[dict[str, Any]] = []
    value_bets: list[dict[str, Any]] = []
    for group in groups:
        for code, quote in group["selections"].items():
            probability, push = _probability(match, group, code)
            if probability is None or not 0.0 < probability <= 100.0 or not 0.0 <= push < 100.0:
                continue
            odd = float(quote["decimal_odds"])
            calc = engine.calculate_market_value(probability / 100.0, odd, push / 100.0)
            label, category = _selection_label(match, group, code)
            ev_val = calc.get("ev_pct")
            kelly_val = calc.get("kelly_pct")
            w_url = match.get("url_winamax") or (match.get("odds_winamax") or {}).get("url") or "https://www.winamax.es"
            market = {
                **calc,
                "name": label,
                "selection": label,
                "selection_name": label,
                "edge_pct": ev_val,
                "edge_pct_winamax": ev_val,
                "kelly_stake": kelly_val,
                "category": category,
                "market_type": group["market_type"],
                "market_period": group.get("period"),
                "market_line": group.get("line"),
                "market_variant": group.get("variant"),
                "bookie": "Winamax",
                "bookmaker": "Winamax",
                "bookie_odd": odd,
                "bookie_odd_winamax": odd,
                "provenance": "WINAMAX",
                "is_verified": True,
                "freshness": "FRESH",
                "captured_at": quote["captured_at"],
                "source_updated_at": quote.get("source_updated_at"),
                "raw_ref": quote.get("raw_ref"),
                "snapshot_ids": list(quote.get("snapshot_ids") or []),
                "source_capture_id": str(group.get("capture_id") or source_capture_id),
                "matchup": f"{_team(match.get('home_team'))} vs {_team(match.get('away_team'))}",
                "competition_id": match.get("competition_id"),
                "date": match.get("date"),
                "match_id": match.get("match_id"),
                "url": w_url,
                "winamax_url": w_url,
            }
            all_markets.append(market)
            if calc.get("is_value"):
                value_bets.append(copy.deepcopy(market))
    return all_markets, value_bets


def _format_combo(combo: dict[str, Any], *, category: str, index: int, date_key: str, competition_id: str | None = None, jornada: Any = None) -> dict[str, Any]:
    legs = []
    for leg in combo.get("legs", []):
        odd = float(leg.get("bookie_odd_winamax") or leg.get("bookie_odd") or 1.0)
        leg_item = {
            "matchup": leg.get("matchup", ""),
            "selection_name": leg.get("name") or leg.get("selection_name", ""),
            "category": leg.get("category", ""),
            "bookie_odd": odd,
            "bookie_odd_winamax": odd,
            "model_prob": float(leg.get("model_prob", 0.0)),
            "date": leg.get("date", date_key),
            "url": leg.get("url", ""),
            "url_winamax": leg.get("url_winamax") or leg.get("url", "https://www.winamax.es"),
            "status": "PENDING",
            "actual_result": "Pendent de disputar",
            "captured_at": leg.get("captured_at"),
            "source_capture_id": leg.get("source_capture_id"),
        }
        if leg.get("home_team_id"):
            leg_item["home_team_id"] = leg["home_team_id"]
        if leg.get("away_team_id"):
            leg_item["away_team_id"] = leg["away_team_id"]
        legs.append(leg_item)
    if not legs:
        return {}
    stake = float(combo.get("recommended_stake", 10.0))
    odd = float(combo.get("combined_odd", 1.0))
    booster = float(combo.get("booster_pct") or ComboBetEngine().calculate_winamax_booster(len(legs)))
    boosted = float(combo.get("boosted_odd") or (round(odd * (1.0 + booster / 100.0), 2) if booster else odd))
    category_code = str(combo.get("category_code") or category).upper()
    profile = str(combo.get("profile") or f"{category_code}_{index}")
    pending = len(legs)
    record = {
        "id": f"COMBO_{'DAILY_' + date_key if competition_id is None else competition_id + '_J' + str(jornada)}_{category_code}_{index}",
        "profile": profile,
        "category_code": category_code,
        "stake": stake,
        "combined_odd": odd,
        "combined_odd_winamax": odd,
        "combined_prob_pct": float(combo.get("combined_prob_pct", 0.0)),
        "fair_odd": float(combo.get("fair_odd", 1.0)),
        "ev_pct": float(combo.get("ev_pct", 0.0)),
        "booster_pct": booster,
        "boosted_odd": boosted,
        "potential_payout": round(stake * boosted, 2),
        "potential_profit": round(stake * boosted - stake, 2),
        "status": "PENDING",
        "winamax_url": combo.get("winamax_url", "https://www.winamax.es"),
        "progress": {
            "won_count": 0, "lost_count": 0, "pending_count": pending,
            "total_count": pending, "progress_pct": 0.0,
            "summary": f"0/{pending} encertats · {pending} pendents",
        },
        "legs": legs,
    }
    if competition_id is not None:
        record["competition_id"] = competition_id
        record["jornada"] = jornada
    return record


def _formatted_suite(suite: dict[str, Any], *, date_key: str, competition_id: str | None = None, jornada: Any = None) -> dict[str, Any]:
    result = {
        key: [
            _format_combo(item, category=key.upper(), index=index, date_key=date_key,
                          competition_id=competition_id, jornada=jornada)
            for index, item in enumerate(suite.get(key, []) or [], 1)
        ]
        for key in ("safe", "semi", "risky")
    }
    result = {key: [item for item in values if item] for key, values in result.items()}
    result.update({
        "unavailable_reasons": copy.deepcopy(suite.get("unavailable_reasons") or {}),
        "diagnostics": copy.deepcopy(suite.get("diagnostics") or {}),
        "has_matches": suite.get("has_matches", bool(suite.get("matches_count", 0))),
        "matches_count": suite.get("matches_count", 0),
        "league_note": suite.get("league_note", ""),
    })
    return result


def _day_group_has_started(predictions: dict[str, Any], date_key: str, now: datetime) -> bool:
    for comp in predictions.values() if isinstance(predictions, dict) else []:
        for match in comp.get("matches", []) if isinstance(comp, dict) else []:
            if _date_key(match.get("date")) != date_key:
                continue
            if str(match.get("status") or "").upper() in _FINISHED_STATUSES:
                return True
            kickoff = _kickoff(match.get("date"))
            if kickoff is not None and kickoff <= now:
                return True
    return False


def _suite_has_frozen_combos(suite_obj: Any) -> bool:
    if not isinstance(suite_obj, dict):
        return False
    for category in ("safe", "semi", "risky"):
        items = suite_obj.get(category)
        if isinstance(items, list) and any(isinstance(c, dict) and c.get("legs") for c in items):
            return True
    return False


def _enrich_matches_with_detailed_winamax(
    matches: list[dict[str, Any]],
    scraper: Any,
) -> list[dict[str, Any]]:
    """Enriqueix mercats detallats (/match/{id}) només quan es generen combinades no congelades."""
    if scraper is None or not matches:
        return matches
    enriched: list[dict[str, Any]] = []
    for item in matches:
        cloned = copy.deepcopy(item)
        odds = cloned.get("odds_winamax") or cloned.get("odds") or {}
        has_detailed = any(
            isinstance(odds.get(k), dict) and bool(odds.get(k))
            for k in ("Doble Oportunitat", "Gols", "BTTS", "Targetes", "Córners")
        )
        if not has_detailed:
            home = _team(cloned.get("home_team"))
            away = _team(cloned.get("away_team"))
            comp_id = str(cloned.get("competition_id") or "")
            try:
                detailed = scraper.get_match_odds(
                    home,
                    away,
                    competition_id=comp_id,
                    match_date_time=cloned.get("date"),
                )
                if isinstance(detailed, dict) and detailed.get("matched") and not detailed.get("is_stale"):
                    merged = copy.deepcopy(odds) if isinstance(odds, dict) else {}
                    for k in ("1X2", "Doble Oportunitat", "Gols", "BTTS", "Targetes", "Córners", "url", "match_id", "market_status"):
                        if detailed.get(k):
                            merged[k] = copy.deepcopy(detailed[k])
                    cloned["odds"] = merged
                    cloned["odds_winamax"] = merged
            except Exception:
                pass
        enriched.append(cloned)
    return enriched


def _round_earliest_date_key(data: dict[str, Any], competition_id: str, jornada: str) -> str | None:
    matches = [
        item for item in (data.get("predictions", {}).get(competition_id, {}).get("matches", []) or [])
        if str(item.get("jornada")) == str(jornada)
    ]
    date_keys = sorted(filter(None, (_date_key(item.get("date")) for item in matches)))
    return date_keys[0] if date_keys else None


def _update_combo_outputs(
    data: dict[str, Any],
    refreshed: list[tuple[dict[str, Any], dict[str, Any]]],
    now: datetime,
    source_capture_id: str,
    *,
    frozen_daily_dates: set[str] | None = None,
    frozen_jornadas: set[tuple[str, str]] | None = None,
    enrich_combo_markets: bool = False,
) -> dict[str, Any]:
    counts = {
        "daily_dates_recalculated": [], "jornades_recalculated": [],
        "daily_dates_skipped_started": [], "jornades_skipped_started": [],
        "daily_dates_preserved_frozen": [], "jornades_preserved_frozen": [],
        "daily_dates_not_today": [],
        "daily_recommendations_generated": {},
        "jornada_recommendations_generated": {},
    }
    if not refreshed:
        return counts
    frozen_days = set(frozen_daily_dates or ())
    frozen_rounds = {(str(c).upper(), str(j)) for c, j in (frozen_jornadas or ())}
    today = now.astimezone(ZoneInfo("Europe/Madrid")).date().isoformat()
    engine = ComboBetEngine()
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_round: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    used_capture_ids: set[str] = set()
    for match, market_view in refreshed:
        date_key = _date_key(match.get("date"))
        match_capture_ids = {
            str(item.get("source_capture_id"))
            for item in (market_view.get("market_groups") or [])
            if item.get("source_capture_id")
        }
        if date_key:
            used_capture_ids.update(match_capture_ids)
        engine_match = copy.deepcopy(match)
        captured_markets = [
            item for item in (match.get("markets") or [])
            if isinstance(item, dict)
            and _is_winamax_market(item)
            and str(item.get("source_capture_id") or "") in match_capture_ids
        ]
        home_team = match.get("home_team")
        away_team = match.get("away_team")
        if isinstance(home_team, dict) and home_team.get("id"):
            engine_match.setdefault("home_team_id", home_team["id"])
        if isinstance(away_team, dict) and away_team.get("id"):
            engine_match.setdefault("away_team_id", away_team["id"])
        engine_match.update({
            "matchup": f"{_team(match.get('home_team'))} vs {_team(match.get('away_team'))}",
            "odds_winamax": market_view,
            "odds": market_view,
            "markets": copy.deepcopy(captured_markets),
            "odds_source": "WINAMAX",
        })
        jornada = match.get("jornada")
        if jornada is not None and str(jornada).strip():
            by_round[(str(match.get("competition_id") or ""), str(jornada))].append(engine_match)
        if date_key == today:
            by_day[date_key].append(engine_match)

    all_dates = sorted({_date_key(match.get("date")) for match, _ in refreshed if _date_key(match.get("date"))})
    counts["daily_dates_not_today"] = [date for date in all_dates if date != today]

    daily = data.setdefault("daily_combos", {})
    daily_by_date = daily.setdefault("by_date", {})
    for date_key, matches in by_day.items():
        if date_key in frozen_days or _suite_has_frozen_combos(daily_by_date.get(date_key)):
            counts["daily_dates_preserved_frozen"].append(date_key)
            continue
        if _day_group_has_started(data.get("predictions", {}), date_key, now):
            counts["daily_dates_skipped_started"].append(date_key)
            continue
        combo_matches = matches
        if enrich_combo_markets:
            try:
                from scraper.winamax_scraper import WinamaxScraper
                combo_matches = _enrich_matches_with_detailed_winamax(matches, WinamaxScraper())
            except Exception:
                combo_matches = matches
        suite = engine.generate_daily_combos_suite(combo_matches)
        record = _formatted_suite(suite, date_key=date_key)
        record["date"] = date_key
        record["formatted_date"] = daily_by_date.get(date_key, {}).get("formatted_date", date_key)
        record["source_capture_id"] = source_capture_id
        record["source_capture_ids"] = sorted(used_capture_ids)
        date_group_times = [
            quote["captured_at"]
            for match, view in refreshed
            if _date_key(match.get("date")) == date_key
            for quote in view.get("market_groups", [])
        ]
        record["captured_at"] = min(date_group_times) if date_group_times else None
        daily_by_date[date_key] = record
        counts["daily_recommendations_generated"][date_key] = sum(
            len(record.get(category) or []) for category in ("safe", "semi", "risky")
        )
        info = next((item for item in daily.get("available_dates", []) if item.get("date") == date_key), None)
        if info is not None:
            info["matches_count"] = record["matches_count"]
            info["has_matches"] = record["has_matches"]
        counts["daily_dates_recalculated"].append(date_key)

    active_date = daily.get("active_date") or today
    if today in daily_by_date and not _day_group_has_started(data.get("predictions", {}), today, now):
        active_date = today
        daily["active_date"] = today
    active = daily_by_date.get(active_date, {})
    daily.update({key: copy.deepcopy(active.get(key, [] if key in {"safe", "semi", "risky"} else {})) for key in (
        "safe", "semi", "risky", "unavailable_reasons", "diagnostics", "has_matches", "matches_count", "league_note"
    )})
    daily.setdefault("competition_id", "DAILY")
    daily.setdefault("today_date", today)
    data["daily_combos"] = daily
    data.setdefault("combos", {})["DAILY"] = copy.deepcopy(daily)

    combos = data.setdefault("combos", {})
    for (competition_id, jornada), matches in by_round.items():
        if not competition_id:
            continue
        round_id = int(jornada) if jornada.isdigit() else jornada
        existing_comp = combos.setdefault(competition_id, {})
        if not isinstance(existing_comp, dict):
            continue
        existing_by_j = existing_comp.get("by_jornada") if isinstance(existing_comp.get("by_jornada"), dict) else {}
        existing_round = existing_by_j.get(jornada)
        if (
            (competition_id.upper(), str(jornada)) in frozen_rounds
            or _suite_has_frozen_combos(existing_round)
            or (str(existing_comp.get("active_jornada")) == str(jornada) and _suite_has_frozen_combos(existing_comp))
        ):
            counts["jornades_preserved_frozen"].append(f"{competition_id}:J{jornada}")
            continue
        all_round_matches = [
            item for item in (data.get("predictions", {}).get(competition_id, {}).get("matches", []) or [])
            if str(item.get("jornada")) == jornada
        ]
        if any(str(item.get("status") or "").upper() in _FINISHED_STATUSES or
               ((_kickoff(item.get("date")) is not None) and _kickoff(item.get("date")) <= now)
               for item in all_round_matches):
            counts["jornades_skipped_started"].append(f"{competition_id}:J{jornada}")
            continue
        round_combo_matches = matches
        if enrich_combo_markets and _round_earliest_date_key(data, competition_id, jornada) == today:
            try:
                from scraper.winamax_scraper import WinamaxScraper
                round_combo_matches = _enrich_matches_with_detailed_winamax(matches, WinamaxScraper())
            except Exception:
                round_combo_matches = matches
        suite = _formatted_suite(engine.analyze_jornada_combos(round_combo_matches), date_key=today,
                                 competition_id=competition_id, jornada=round_id)
        suite.update({"competition_id": competition_id, "jornada": round_id,
                      "source_capture_id": source_capture_id,
                      "source_capture_ids": sorted(used_capture_ids)})
        counts["jornada_recommendations_generated"][f"{competition_id}:J{jornada}"] = sum(
            len(suite.get(category) or []) for category in ("safe", "semi", "risky")
        )
        by_jornada = existing_comp.setdefault("by_jornada", {})
        by_jornada[jornada] = suite
        if str(existing_comp.get("active_jornada")) == jornada or not existing_comp.get("active_jornada"):
            existing_comp.update(suite)
            existing_comp["active_jornada"] = round_id
        counts["jornades_recalculated"].append(f"{competition_id}:J{jornada}")
    return counts


def persist_refreshed_combos_to_db(
    proposed: dict[str, Any],
    plan: dict[str, Any],
    db: Any,
    *,
    season: str = "2026-2027",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Desa a data/laliga.db únicament les combinades noves generades pel refresc.

    Mai no modifica ni sobreescriu combinades que ja estiguin congelades a SQLite,
    ni congela combinades de jornades futures abans del dia del seu primer partit.
    """
    persisted = {
        "daily_saved": 0,
        "jornada_saved": 0,
        "daily_skipped_frozen": [],
        "jornada_skipped_frozen": [],
        "jornada_skipped_future_matchday": [],
    }
    combo_info = plan.get("combo_recalculation") if isinstance(plan, dict) else None
    if not isinstance(combo_info, dict) or db is None:
        return persisted

    ref_now = _parse_aware(plan.get("snapshot_as_of")) if isinstance(plan, dict) else None
    effective_now = (now or ref_now or datetime.now(timezone.utc)).astimezone(ZoneInfo("Europe/Madrid"))
    today_madrid = effective_now.date().isoformat()

    daily_by_date = (proposed.get("daily_combos") or {}).get("by_date") or {}
    for date_key in combo_info.get("daily_dates_recalculated", []) or []:
        existing_daily = db.get_daily_combos_for_date(date_key)
        if existing_daily and any(c.get("legs") for c in existing_daily):
            persisted["daily_skipped_frozen"].append(date_key)
            continue
        record = daily_by_date.get(date_key) or {}
        for cat_key, cat_code, default_stake in (("safe", "SAFE", 25.0), ("semi", "SEMI", 10.0), ("risky", "RISKY", 5.0)):
            for idx, combo in enumerate(record.get(cat_key) or [], 1):
                if not isinstance(combo, dict) or not combo.get("legs"):
                    continue
                saved_id = db.save_daily_combo(
                    date_str=date_key,
                    profile=f"{cat_code}_{idx}",
                    stake=float(combo.get("stake") or default_stake),
                    combo_summary=combo,
                )
                if saved_id:
                    persisted["daily_saved"] += 1

    combos_map = proposed.get("combos") or {}
    for round_tag in combo_info.get("jornades_recalculated", []) or []:
        if ":J" not in str(round_tag):
            continue
        comp_id, j_str = str(round_tag).split(":J", 1)
        if not j_str.isdigit():
            continue
        jornada_int = int(j_str)
        existing_round = db.get_combos_for_jornada(comp_id, jornada_int)
        if existing_round and any(c.get("legs") for c in existing_round):
            persisted["jornada_skipped_frozen"].append(round_tag)
            continue
        earliest_day = _round_earliest_date_key(proposed, comp_id, j_str)
        if earliest_day is not None and earliest_day > today_madrid:
            persisted["jornada_skipped_future_matchday"].append(round_tag)
            continue
        comp_entry = combos_map.get(comp_id) or {}
        suite = (comp_entry.get("by_jornada") or {}).get(j_str) or comp_entry
        for cat_key, cat_code, default_stake in (("safe", "SAFE", 25.0), ("semi", "SEMI", 10.0), ("risky", "RISKY", 5.0)):
            for idx, combo in enumerate(suite.get(cat_key) or [], 1):
                if not isinstance(combo, dict) or not combo.get("legs"):
                    continue
                saved_id = db.save_combo_recommendation(
                    competition_id=comp_id,
                    season=season,
                    jornada=jornada_int,
                    profile=f"{cat_code}_{idx}",
                    stake=float(combo.get("stake") or default_stake),
                    combo_summary=combo,
                )
                if saved_id:
                    persisted["jornada_saved"] += 1

    return persisted


def _apply_fixture(match: dict[str, Any], fixture: dict[str, Any], groups: list[dict[str, Any]],
                   as_of: datetime, source_capture_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    odds = _market_maps(groups)
    timestamps = [_parse_aware(item["captured_at"]) for item in odds["market_groups"]]
    one_x_two_time = next((
        _parse_aware(group.get("captured_at")) for group in groups
        if group.get("market_type") == "1X2" and group.get("period", "ft") == "ft"
    ), None)
    group_time = one_x_two_time or min(item for item in timestamps if item is not None)
    age = max(0.0, (as_of - group_time).total_seconds())
    event_id = str(fixture.get("provider_event_id") or "")
    home, away = _team(match.get("home_team")), _team(match.get("away_team"))
    event_url = fixture.get("event_url") or (f"https://www.winamax.es/apuestas-deportivas/match/{event_id}" if event_id.isdecimal() else "https://www.winamax.es")
    odds.update({
        "source": "WINAMAX",
        "url": event_url,
        "match_id": event_id,
        "matched_title": f"{home} vs {away}",
        "matched": True,
        "tournament_id": fixture.get("provider_competition"),
        "captured_at": _iso(group_time),
        "freshness": "FRESH",
        "is_stale": False,
        "freshness_reason": "ok",
        "age_seconds": round(age, 2),
        "provider_updated_at": max(
            (row.get("source_updated_at") for group in odds["market_groups"] for row in group["selections"].values() if row.get("source_updated_at")),
            default=None,
        ),
        "fetch_status": "CAPTURE_IMPORT",
        "fetch_error": None,
        "match_status": "PREMATCH",
        "lookup_status": "MATCHED_WITH_1X2",
        "feed_integrity": "COMPLETE",
        "source_capture_id": source_capture_id,
        "source_capture_ids": sorted({str(group.get("capture_id")) for group in groups if group.get("capture_id")}),
        "diagnostics": {"refresh": {"source_capture_id": source_capture_id, "markets_imported": len(odds["market_groups"])}},
    })
    prior_odds = match.get("odds_winamax") or match.get("odds") or {}
    prior_ts = _parse_aware(prior_odds.get("captured_at")) if isinstance(prior_odds, dict) else None
    prior_detailed_fresh = (
        isinstance(prior_odds, dict)
        and not prior_odds.get("is_stale")
        and str(prior_odds.get("source") or "WINAMAX").upper() == "WINAMAX"
        and prior_ts is not None
        and 0.0 <= (as_of - prior_ts).total_seconds() <= MAX_AGE_SECONDS
    )
    imported_market_types = {str(g.get("market_type") or "") for g in groups}
    if prior_detailed_fresh:
        if "DOUBLE_CHANCE" not in imported_market_types:
            dc_prior = prior_odds.get("Doble Oportunitat") or prior_odds.get("double_chance")
            if isinstance(dc_prior, dict) and dc_prior:
                odds["double_chance"] = copy.deepcopy(dc_prior)
                odds["Doble Oportunitat"] = copy.deepcopy(dc_prior)
        if "GOALS_OU" not in imported_market_types:
            gols_prior = prior_odds.get("Gols") or prior_odds.get("over_under_2_5")
            if isinstance(gols_prior, dict) and gols_prior:
                odds["Gols"] = copy.deepcopy(gols_prior)
                if "Over 2.5" in gols_prior and "Under 2.5" in gols_prior:
                    odds["over_under_2_5"] = {"Over 2.5": gols_prior["Over 2.5"], "Under 2.5": gols_prior["Under 2.5"]}
        if "BTTS" not in imported_market_types:
            btts_prior = prior_odds.get("BTTS") or prior_odds.get("btts")
            if isinstance(btts_prior, dict) and btts_prior:
                odds["btts"] = copy.deepcopy(btts_prior)
                odds["BTTS"] = copy.deepcopy(btts_prior)
        if "CORNERS_OU" not in imported_market_types:
            corners_prior = prior_odds.get("Córners") or prior_odds.get("corners")
            if isinstance(corners_prior, dict) and corners_prior:
                odds["corners"] = copy.deepcopy(corners_prior)
                odds["Córners"] = copy.deepcopy(corners_prior)
        if "CARDS_OU" not in imported_market_types:
            cards_prior = prior_odds.get("Targetes") or prior_odds.get("cards")
            if isinstance(cards_prior, dict) and cards_prior:
                odds["cards"] = copy.deepcopy(cards_prior)
                odds["Targetes"] = copy.deepcopy(cards_prior)

    match["odds_winamax"] = odds
    match["odds"] = copy.deepcopy(odds)
    match["odds_1x2_winamax"] = copy.deepcopy(odds["1X2"])
    match["odds_1x2"] = copy.deepcopy(odds["1X2"])
    match["odds_dc_winamax"] = copy.deepcopy(odds["double_chance"])
    match["odds_ou25_winamax"] = copy.deepcopy(odds["over_under_2_5"])
    match["odds_ou25"] = copy.deepcopy(odds["over_under_2_5"])
    match["odds_btts_winamax"] = copy.deepcopy(odds["btts"])
    match["odds_btts"] = copy.deepcopy(odds["btts"])
    match["odds_corners_winamax"] = copy.deepcopy(odds["corners"])
    match["odds_cards_winamax"] = copy.deepcopy(odds["cards"])
    match["has_winamax_odds"] = True
    match["missing_odds"] = False
    match["missing_bookmakers"] = [value for value in (match.get("missing_bookmakers") or []) if "winamax" not in str(value).casefold()]

    singles, values = _single_markets(match, groups, source_capture_id)
    prior_markets = match.get("markets") if isinstance(match.get("markets"), list) else []
    prior_analysis = match.get("bet_analysis") if isinstance(match.get("bet_analysis"), dict) else {}
    raw_prior_values = match.get("value_bets") if isinstance(match.get("value_bets"), list) else None
    if not raw_prior_values and isinstance(prior_analysis.get("value_bets"), list):
        raw_prior_values = prior_analysis.get("value_bets")
    prior_values = raw_prior_values or []
    preserved_winamax_values: list[dict[str, Any]] = []
    if prior_detailed_fresh and imported_market_types == {"1X2"}:
        preserved_winamax_values = [
            item for item in prior_values
            if _is_winamax_market(item) and str(item.get("category") or "").upper() != "1X2"
        ]
    other_markets = [item for item in prior_markets if not _is_winamax_market(item)]
    other_values = [item for item in prior_values if not _is_winamax_market(item)] + preserved_winamax_values
    match["markets"] = other_markets + singles
    match["value_bets"] = other_values + values
    prior_single_markets = prior_analysis.get("single_markets") if isinstance(prior_analysis.get("single_markets"), list) else []
    match["bet_analysis"] = {
        **prior_analysis,
        "single_markets": [item for item in prior_single_markets if not _is_winamax_market(item)] + singles,
        "value_bets": other_values + values,
    }
    _refresh_market_rows(match, groups)
    details = match.get("match_details")
    if isinstance(details, dict):
        recommendations = details.get("recommendations")
        if isinstance(recommendations, dict):
            merged_values = other_values + values
            recommendations["best_value_bet"] = max(merged_values, key=lambda item: item.get("ev_pct", -math.inf), default=None)
            recommendations["value_bets"] = copy.deepcopy(merged_values)
    return preserved_winamax_values + values, odds


def prepare_refresh(
    data: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    now: datetime | None = None,
    frozen_daily_dates: set[str] | None = None,
    frozen_jornadas: set[tuple[str, str]] | None = None,
    enrich_combo_markets: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create an in-memory update and a report. The input objects are not mutated."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    current = current.astimezone(timezone.utc)
    if not isinstance(snapshot, dict) or snapshot.get("schema") != SNAPSHOT_SCHEMA:
        raise SnapshotRejected(f"snapshot schema must be {SNAPSHOT_SCHEMA}")
    if str(snapshot.get("bookmaker") or "").upper() != "WINAMAX":
        raise SnapshotRejected("snapshot bookmaker must be WINAMAX")
    source_capture_id = str(snapshot.get("source_capture_id") or "").strip()
    if not source_capture_id:
        raise SnapshotRejected("source_capture_id is required")
    source_capture_ids = {
        str(value).strip() for value in (snapshot.get("source_capture_ids") or [source_capture_id])
        if str(value).strip()
    }
    if not source_capture_ids or source_capture_id not in source_capture_ids:
        raise SnapshotRejected("source_capture_ids must include source_capture_id")
    if snapshot.get("historical_replay_only") is True:
        raise SnapshotRejected("historical replay snapshots can never be refreshed")
    snapshot_publishable = snapshot.get("publishable") is True
    as_of = _parse_aware(snapshot.get("as_of"))
    if as_of is None:
        raise SnapshotRejected("snapshot as_of must be timezone-aware")
    freshness_policy = snapshot.get("freshness_policy") if isinstance(snapshot.get("freshness_policy"), dict) else {}
    max_age = int(freshness_policy.get("max_age_seconds", MAX_AGE_SECONDS))
    max_skew = int(freshness_policy.get("max_future_skew_seconds", MAX_FUTURE_SKEW_SECONDS))
    if max_age <= 0 or max_age > MAX_AGE_SECONDS or max_skew < 0 or max_skew > MAX_FUTURE_SKEW_SECONDS:
        raise SnapshotRejected("snapshot freshness policy exceeds the 2-hour/5-minute safety limits")
    age_as_of = abs((current - as_of).total_seconds())
    current_snapshot = age_as_of <= APPLY_AS_OF_TOLERANCE_SECONDS
    fixtures = snapshot.get("fixtures")
    if not isinstance(fixtures, list):
        raise SnapshotRejected("snapshot fixtures must be an array")
    predictions = data.get("predictions") if isinstance(data, dict) else None
    if not isinstance(predictions, dict):
        raise SnapshotRejected("target data has no predictions map")

    proposed = copy.deepcopy(data)
    by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for competition_id, competition in proposed["predictions"].items():
        for match in competition.get("matches", []) if isinstance(competition, dict) else []:
            if isinstance(match, dict) and match.get("match_id"):
                by_id[str(match["match_id"])].append(match)

    updated_matches: list[tuple[dict[str, Any], dict[str, Any]]] = []
    new_value_bets: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    rejected_groups: list[dict[str, Any]] = []
    updated_ids: set[str] = set()

    for fixture in fixtures:
        if not isinstance(fixture, dict):
            skipped.append({"reason": "invalid_fixture"})
            continue
        target_id = str(fixture.get("target_match_id") or "")
        targets = by_id.get(target_id, [])
        if len(targets) != 1:
            skipped.append({"target_match_id": target_id or None, "reason": "target_match_not_unique"})
            continue
        match = targets[0]
        if target_id in updated_ids:
            skipped.append({"target_match_id": target_id, "reason": "duplicate_target_fixture"})
            continue
        if str(match.get("competition_id") or "").upper() != str(fixture.get("competition_id") or "").upper():
            skipped.append({"target_match_id": target_id, "reason": "competition_mismatch"})
            continue
        if str(fixture.get("event_metadata_source") or "") != "validated_fixture_match":
            skipped.append({
                "target_match_id": target_id,
                "reason": "fixture_identity_not_validated",
                "import_status": fixture.get("import_status"),
                "import_reason_code": fixture.get("import_reason_code"),
            })
            continue
        fixture_capture_ids = {
            str(value).strip() for value in (fixture.get("source_capture_ids") or [fixture.get("source_capture_id")])
            if str(value).strip()
        }
        if not fixture_capture_ids or not fixture_capture_ids.issubset(source_capture_ids):
            skipped.append({"target_match_id": target_id, "reason": "fixture_capture_id_mismatch"})
            continue
        kickoff = _kickoff(match.get("date"))
        if kickoff is None or kickoff <= as_of:
            skipped.append({"target_match_id": target_id, "reason": "historical_or_started_fixture"})
            continue
        if str(match.get("status") or "").upper() in _FINISHED_STATUSES:
            skipped.append({"target_match_id": target_id, "reason": "fixture_not_prematch"})
            continue

        groups, group_rejections = _select_groups(
            fixture, source_capture_ids, as_of,
            max_age_seconds=max_age,
            max_future_skew_seconds=max_skew,
        )
        rejected_groups.extend({"target_match_id": target_id, **item} for item in group_rejections)
        one_x_two = [group for group in groups if group["market_type"] == "1X2" and group.get("period", "ft") == "ft"]
        if len(one_x_two) != 1:
            skipped.append({"target_match_id": target_id, "reason": "no_unique_fresh_complete_1x2"})
            continue
        incoming_at = _parse_aware(one_x_two[0]["captured_at"])
        if incoming_at is None:
            skipped.append({"target_match_id": target_id, "reason": "invalid_1x2_capture_time"})
            continue
        if _existing_is_newer(match, incoming_at):
            skipped.append({"target_match_id": target_id, "reason": "newer_existing_quote_preserved"})
            continue
        if not current_snapshot:
            skipped.append({"target_match_id": target_id, "reason": "snapshot_as_of_is_historical"})
            continue
        if not snapshot_publishable:
            skipped.append({"target_match_id": target_id, "reason": "snapshot_not_marked_publishable"})
            continue

        proposed_match = targets[0]
        values, odds = _apply_fixture(proposed_match, fixture, groups, as_of, source_capture_id)
        new_value_bets.extend({
            **copy.deepcopy(value),
            "competition_name": fixture.get("competition_name") or match.get("competition_id"),
        } for value in values)
        updated_matches.append((proposed_match, odds))
        updated_ids.add(target_id)

    if updated_ids:
        existing_global = data.get("value_bets") if isinstance(data.get("value_bets"), list) else []
        refreshed_matchups = {
            (str(item.get("competition_id") or "").upper(), _plain(f"{_team(item.get('home_team'))} vs {_team(item.get('away_team'))}"))
            for item, _ in updated_matches
        }
        retained = []
        for item in existing_global:
            item_id = str(item.get("match_id") or "")
            matchup_key = (str(item.get("competition_id") or "").upper(), _plain(item.get("matchup")))
            if (item_id in updated_ids or matchup_key in refreshed_matchups) and _is_winamax_market(item):
                continue
            retained.append(item)
        proposed["value_bets"] = retained + new_value_bets
        alerts = proposed.get("odds_alerts")
        if isinstance(alerts, list):
            update_matchups = {
                (str(item.get("competition_id") or "").upper(), _plain(f"{_team(item.get('home_team'))} vs {_team(item.get('away_team'))}"))
                for item, _ in updated_matches
            }
            proposed["odds_alerts"] = [
                item for item in alerts
                if str(item.get("match_id") or "") not in updated_ids
                and (str(item.get("competition_id") or "").upper(), _plain(item.get("matchup"))) not in update_matchups
            ]
        proposed["has_missing_odds"] = bool(proposed.get("odds_alerts"))
        combo_counts = _update_combo_outputs(
            proposed, updated_matches, as_of, source_capture_id,
            frozen_daily_dates=frozen_daily_dates,
            frozen_jornadas=frozen_jornadas,
            enrich_combo_markets=enrich_combo_markets,
        )
        proposed["quote_refresh"] = {
            "source_capture_id": source_capture_id,
            "bookmaker": "WINAMAX",
            "captured_at": _iso(min(_parse_aware(view["captured_at"]) for _, view in updated_matches)),
            "refreshed_at": _iso(current),
            "updated_match_ids": sorted(updated_ids),
        }
    else:
        combo_counts = {
            "daily_dates_recalculated": [], "jornades_recalculated": [],
            "daily_dates_skipped_started": [], "jornades_skipped_started": [],
            "daily_dates_preserved_frozen": [], "jornades_preserved_frozen": [],
            "daily_dates_not_today": [], "daily_recommendations_generated": {},
            "jornada_recommendations_generated": {},
        }

    plan = {
        "schema": SNAPSHOT_SCHEMA,
        "source_capture_id": source_capture_id,
        "source_capture_ids": sorted(source_capture_ids),
        "bookmaker": "WINAMAX",
        "snapshot_as_of": _iso(as_of),
        "report_created_at": _iso(current),
        "current_snapshot": current_snapshot,
        "publishable_if_applied": bool(current_snapshot and snapshot_publishable and updated_ids),
        "writes_performed": False,
        "target_matches": len(fixtures),
        "updated_matches": len(updated_ids),
        "updated_match_ids": sorted(updated_ids),
        "updated_1x2_groups": len(updated_ids),
        "value_bets_after_refresh": len(new_value_bets),
        "combo_recalculation": combo_counts,
        "rejected_groups": rejected_groups,
        "skipped": skipped,
        "changes": {
            "predictions_matches": len(updated_ids),
            "global_value_bets_added": len(new_value_bets),
            "odds_alerts_removed": len(data.get("odds_alerts", []) or []) - len(proposed.get("odds_alerts", []) or []),
            "json_file_changes": bool(updated_ids),
            "writes_performed": False,
        },
        "limitations": [
            "No prediction model is recalculated.",
            "Only complete, active market groups with internally consistent source captures are imported.",
            "Combos receive only Winamax markets from individually validated capture IDs.",
            "No missing market or selection is synthesized.",
        ],
    }
    return proposed, plan


def atomic_write_json(path: str | Path, payload: dict[str, Any], expected_sha256: str | None) -> None:
    """Atomically replace JSON only if no concurrent writer changed the source."""
    target = Path(path).resolve()
    lock = target.with_name(target.name + ".quote-refresh.lock")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock_fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError(f"another odds refresh owns the lock: {lock}") from exc
    temp_name: str | None = None
    try:
        os.write(lock_fd, f"pid={os.getpid()}\ncreated_at={_iso(datetime.now(timezone.utc))}\n".encode("utf-8"))
        os.fsync(lock_fd)
        os.close(lock_fd)
        actual = hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
        if actual != expected_sha256:
            raise RuntimeError("target JSON changed after dry-run; rebuild the plan before applying")
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=target.parent, suffix=".tmp", delete=False) as handle:
            temp_name = handle.name
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
        temp_name = None
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
        try:
            os.close(lock_fd)
        except OSError:
            pass
        try:
            lock.unlink()
        except OSError:
            pass


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
