"""One-shot, redacted Winamax feed diagnostic for GitHub Actions.

Exactly one GET is issued. The response body is held in a runner temp file,
summarized without values, and deleted. The JSON report contains metadata only.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

# Executing this file directly sets sys.path[0] to ``scripts/``. Add the
# repository root explicitly so the production scraper imports work the same
# way here as they do when the daily pipeline imports the module.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scraper.winamax_scraper import (
    DEFAULT_MAX_FUTURE_SKEW_SECONDS,
    DEFAULT_MAX_ODDS_AGE_HOURS,
    WINAMAX_FOOTBALL_FEED_URL,
    WinamaxScraper,
    _validate_football_feed,
    extract_preloaded_state,
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
ACCEPT_LANGUAGE = "es-ES,es;q=0.9"
CONNECT_TIMEOUT_SECONDS = 5
TOTAL_TIMEOUT_SECONDS = 15
DIAGNOSTIC_SOURCES = {
    "shared-football-feed": WINAMAX_FOOTBALL_FEED_URL,
    # This fixed category route is the one used by the historical production
    # scraper for LaLiga; do not accept arbitrary URLs in a diagnostic run.
    "historical-laliga-category-32": (
        "https://www.winamax.es/apuestas-deportivas/sports/1/32"
    ),
}


def _safe_url(value: str) -> str:
    """Keep scheme/host/path for diagnosis, dropping userinfo/query/fragment."""
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except (TypeError, ValueError):
        return "unavailable"


def _shape(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {"type": "object", "count": len(value)}
    if isinstance(value, list):
        return {"type": "array", "count": len(value)}
    if value is None:
        return {"type": "null", "count": None}
    return {"type": type(value).__name__, "count": None}


def _package_versions() -> dict[str, str]:
    names: set[str] = set()
    requirements = Path("requirements.txt")
    if requirements.exists():
        for line in requirements.read_text(encoding="utf-8", errors="replace").splitlines():
            candidate = line.strip()
            if not candidate or candidate.startswith(("#", "-")):
                continue
            match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)", candidate)
            if match:
                names.add(match.group(1))
    versions: dict[str, str] = {}
    for name in sorted(names, key=str.casefold):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "not-installed"
    return versions


def _relationship_counts(state: dict[str, Any]) -> dict[str, int]:
    matches = state.get("matches")
    bets = state.get("bets")
    outcomes = state.get("outcomes")
    odds = state.get("odds")
    if not isinstance(matches, dict):
        return {
            "matches_with_two_competitor_names": 0,
            "matches_with_main_bet_id": 0,
            "main_bets_resolved": 0,
            "main_bets_with_three_outcomes": 0,
            "main_bets_with_all_outcomes_and_prices": 0,
            "main_bets_with_valid_three_way_roles": 0,
        }
    if not isinstance(bets, dict):
        bets = {}
    if not isinstance(outcomes, dict):
        outcomes = {}
    if not isinstance(odds, dict):
        odds = {}

    named = with_main = resolved = three_way = fully_priced = valid_roles = 0
    role_codes = {
        "1": "home", "home": "home", "local": "home",
        "x": "draw", "draw": "draw", "empate": "draw",
        "2": "away", "away": "away", "visitor": "away", "visitante": "away",
    }
    for match in matches.values():
        if not isinstance(match, dict):
            continue
        if match.get("competitor1Name") and match.get("competitor2Name"):
            named += 1
        bet_id = match.get("mainBetId")
        if bet_id is None:
            continue
        with_main += 1
        bet = bets.get(str(bet_id))
        if bet is None:
            try:
                bet = bets.get(bet_id)
            except TypeError:
                bet = None
        if not isinstance(bet, dict):
            continue
        resolved += 1
        outcome_ids = bet.get("outcomes") or []
        if isinstance(outcome_ids, dict):
            outcome_ids = list(outcome_ids.keys())
        if not isinstance(outcome_ids, (list, tuple, set)):
            continue
        if len(outcome_ids) == 3:
            three_way += 1
        roles: set[str] = set()
        complete = len(outcome_ids) > 0
        for outcome_id in outcome_ids:
            outcome = outcomes.get(str(outcome_id))
            if outcome is None:
                try:
                    outcome = outcomes.get(outcome_id)
                except TypeError:
                    outcome = None
            price = odds.get(str(outcome_id))
            if price is None:
                try:
                    price = odds.get(outcome_id)
                except TypeError:
                    price = None
            try:
                valid_price = math.isfinite(float(price)) and float(price) > 1.0
            except (TypeError, ValueError, OverflowError):
                valid_price = False
            if not isinstance(outcome, dict) or not valid_price:
                complete = False
            if isinstance(outcome, dict):
                code = str(outcome.get("code") or outcome.get("label") or "").strip().casefold()
                role = role_codes.get(code)
                if role:
                    roles.add(role)
        if complete:
            fully_priced += 1
        if len(outcome_ids) == 3 and roles == {"home", "draw", "away"}:
            valid_roles += 1
    return {
        "matches_with_two_competitor_names": named,
        "matches_with_main_bet_id": with_main,
        "main_bets_resolved": resolved,
        "main_bets_with_three_outcomes": three_way,
        "main_bets_with_all_outcomes_and_prices": fully_priced,
        "main_bets_with_valid_three_way_roles": valid_roles,
    }


def _payload_summary(body: bytes, status: int | None) -> dict[str, Any]:
    text = body.decode("utf-8", errors="replace")
    marker_present = "PRELOADED_STATE" in text
    result: dict[str, Any] = {
        "preloaded_state_marker_present": marker_present,
        "decode_attempted": False,
        "decode_result": "not_attempted_http_gate",
        "top_level_keys": [],
        "structures": {},
        "relationships": {},
        "validation": {},
        "failure_stage": "http_status_gate",
    }
    # Match the production scraper's status gate: blocked/non-200 bodies are
    # never interpreted as an offer, even if they happen to contain JSON.
    if status != 200:
        return result

    result["decode_attempted"] = True
    state, decode_result = extract_preloaded_state(text)
    result["decode_result"] = decode_result
    if not isinstance(state, dict):
        result["failure_stage"] = "preloaded_state_decode"
        return result

    result["top_level_keys"] = sorted(str(key) for key in state.keys())[:80]
    structure_names = (
        "matches", "bets", "outcomes", "odds", "events", "sports",
        "sportIds", "categories", "tournaments", "competitors",
        "betCategories", "calendar", "mainMatchCount", "liveMatchCount",
    )
    result["structures"] = {
        key: _shape(state[key]) for key in structure_names if key in state
    }
    result["relationships"] = _relationship_counts(state)
    if decode_result != "ok":
        result["failure_stage"] = "matches_schema"
        return result

    try:
        new_valid, new_reason = _validate_football_feed(state)
        result["validation"]["current_football_feed"] = {
            "accepted": bool(new_valid),
            "reason": str(new_reason),
        }
    except Exception as exc:  # noqa: BLE001 - report type only, never raw values
        result["validation"]["current_football_feed"] = {
            "accepted": False,
            "exception_type": type(exc).__name__,
        }
    try:
        old_valid, old_reason = WinamaxScraper.validate_tournament_payload(state)
        result["validation"]["legacy_tournament"] = {
            "accepted": bool(old_valid),
            "reason": str(old_reason),
        }
    except Exception as exc:  # noqa: BLE001 - report type only, never raw values
        result["validation"]["legacy_tournament"] = {
            "accepted": False,
            "exception_type": type(exc).__name__,
        }
    result["failure_stage"] = (
        "accepted_by_both_validators"
        if all(item.get("accepted") for item in result["validation"].values())
        else "ingest_validation"
    )
    return result


def inspect_reply(
    *,
    body: bytes,
    status: int | None,
    content_type: str,
    requested_url: str,
    final_url: str,
    redirects: int | None,
    downloaded_bytes: float | None,
    curl_exit_code: int,
    elapsed_seconds: float | None,
    source_name: str = "shared-football-feed",
) -> dict[str, Any]:
    request_completed = curl_exit_code == 0 and status is not None
    if curl_exit_code != 0:
        stage = "transport"
    elif status in (401, 403, 405, 451):
        stage = "http_blocked"
    elif status != 200:
        stage = "http_status"
    else:
        stage = "payload_or_validation"
    return {
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "request": {
            "method": "GET",
            "count": 1,
            "automatic_retries": False,
            "requested_url": _safe_url(requested_url),
            "final_url": _safe_url(final_url),
            "redirect_count": redirects,
            "redirect_target_url": None,
            "redirected": bool(redirects),
            "http_status": status,
            "content_type": content_type or None,
            "curl_exit_code": curl_exit_code,
            "transport_completed": request_completed,
            "elapsed_seconds": elapsed_seconds,
            "body_size_bytes": len(body),
            "curl_downloaded_bytes": downloaded_bytes,
            "body_sha256": hashlib.sha256(body).hexdigest(),
        },
        "runtime": {
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "platform": platform.platform(),
            "curl": _curl_version(),
            "requirements_versions": _package_versions(),
        },
        "effective_config": {
            "production_feed_url": _safe_url(WINAMAX_FOOTBALL_FEED_URL),
            "diagnostic_source": source_name,
            "diagnostic_matches_production_user_agent": True,
            "user_agent": USER_AGENT,
            "accept_language": ACCEPT_LANGUAGE,
            "connect_timeout_seconds": CONNECT_TIMEOUT_SECONDS,
            "total_timeout_seconds": TOTAL_TIMEOUT_SECONDS,
            "follows_redirects": False,
            "max_odds_age_hours": _effective_max_age(),
            "max_future_skew_seconds": DEFAULT_MAX_FUTURE_SKEW_SECONDS,
            "partial_feed_acceptance_enabled": os.environ.get(
                "WINAMAX_PARTIAL_FEED_ACCEPTANCE", "0"
            ).strip() == "1",
            "partial_feed_shadow_enabled": os.environ.get(
                "WINAMAX_PARTIAL_FEED_SHADOW", "1"
            ).strip() == "1",
            "production_empty_index_retry_limit": 1,
            "diagnostic_request_limit": 1,
        },
        "ingestion_stage": stage,
        "payload": _payload_summary(body, status),
        "redaction": {
            "response_body_stored": False,
            "cookies_or_headers_logged": False,
            "query_and_fragment_removed_from_urls": True,
            "response_body_attached": False,
        },
    }


def _effective_max_age() -> float:
    raw = os.environ.get("WINAMAX_MAX_ODDS_AGE_HOURS")
    try:
        return float(raw) if raw is not None else DEFAULT_MAX_ODDS_AGE_HOURS
    except (TypeError, ValueError):
        return DEFAULT_MAX_ODDS_AGE_HOURS


def _curl_version() -> str:
    try:
        proc = subprocess.run(
            ["curl", "--version"], capture_output=True, text=True, timeout=5, check=False
        )
        return (proc.stdout.splitlines() or ["unavailable"])[0]
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _parse_write_out(value: str) -> tuple[int | None, str, float | None, str, int | None, float | None, str]:
    parts = value.rstrip("\r\n").split("\t")
    if len(parts) != 7:
        return None, "", None, "", None, None, ""
    status_text, content_type, size_text, final_url, redirects_text, elapsed_text, redirect_target = parts
    try:
        status = int(status_text) if status_text.isdigit() and int(status_text) > 0 else None
    except ValueError:
        status = None
    try:
        size = float(size_text)
    except ValueError:
        size = None
    try:
        redirects = int(redirects_text)
    except ValueError:
        redirects = None
    try:
        elapsed = float(elapsed_text)
    except ValueError:
        elapsed = None
    return status, content_type, size, final_url, redirects, elapsed, redirect_target


def run_one_request(source_name: str = "shared-football-feed") -> dict[str, Any]:
    """Fetch one allowlisted source exactly once, without retrying any status."""
    if source_name not in DIAGNOSTIC_SOURCES:
        raise ValueError(f"Unsupported diagnostic source: {source_name}")
    requested_url = DIAGNOSTIC_SOURCES[source_name]
    with tempfile.TemporaryDirectory(prefix="winamax-diagnostic-") as temp_dir:
        body_path = Path(temp_dir) / "response.body"
        command = [
            "curl", "--silent", "--show-error", "--compressed",
            "--connect-timeout", str(CONNECT_TIMEOUT_SECONDS), "--max-time",
            str(TOTAL_TIMEOUT_SECONDS), "--user-agent", USER_AGENT,
            "--header", f"Accept-Language: {ACCEPT_LANGUAGE}",
            "--output", str(body_path), "--write-out",
            "%{http_code}\t%{content_type}\t%{size_download}\t%{url_effective}\t%{num_redirects}\t%{time_total}\t%{redirect_url}",
            requested_url,
        ]
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=TOTAL_TIMEOUT_SECONDS + 5,
                check=False,
            )
            curl_exit = proc.returncode
            write_out = proc.stdout or ""
        except subprocess.TimeoutExpired:
            curl_exit = 124
            write_out = ""
        except OSError:
            curl_exit = 127
            write_out = ""
        body = body_path.read_bytes() if body_path.exists() else b""
        status, content_type, downloaded_bytes, final_url, redirects, elapsed, redirect_target = _parse_write_out(write_out)
        if not final_url:
            final_url = requested_url
        report = inspect_reply(
            body=body,
            status=status,
            content_type=content_type,
            requested_url=requested_url,
            final_url=final_url,
            redirects=redirects,
            downloaded_bytes=downloaded_bytes,
            curl_exit_code=curl_exit,
            elapsed_seconds=elapsed,
            source_name=source_name,
        )
        report["request"]["redirect_target_url"] = _safe_url(redirect_target) if redirect_target else None
        report["request"]["redirected"] = bool(redirect_target) or bool(redirects)
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Path for sanitized JSON metadata")
    parser.add_argument(
        "--source",
        choices=sorted(DIAGNOSTIC_SOURCES),
        default="shared-football-feed",
        help="Fixed allowlisted source to inspect once",
    )
    args = parser.parse_args()
    report = run_one_request(args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    args.output.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    if report["request"]["http_status"] in (401, 403, 405, 451):
        print("Winamax denied this single request; no additional source request was made.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
