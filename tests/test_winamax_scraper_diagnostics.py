import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scraper.winamax_scraper import (
    WinamaxScraper,
    WINAMAX_FOOTBALL_FEED_CACHE,
    WINAMAX_FOOTBALL_FEED_URL,
    extract_preloaded_state,
    has_current_cycle_winamax_result,
    has_fresh_winamax_1x2,
)


def _state(
    *,
    competition_id="LALIGA",
    tournament_id=36,
    category_id=32,
    competitor1="Real Madrid",
    competitor2="Barcelona",
    status="PREMATCH",
):
    future = (datetime.now(timezone.utc) + timedelta(hours=8)).timestamp()
    return {
        "matches": {
            "9001": {
                "matchId": 9001,
                "title": f"{competitor1} - {competitor2}",
                "competitor1Name": competitor1,
                "competitor2Name": competitor2,
                "sportId": 1,
                "categoryId": category_id,
                "tournamentId": tournament_id,
                "status": status,
                "matchStart": future,
                "mainBetId": 5001,
            }
        },
        "bets": {"5001": {"outcomes": ["7001", "7002", "7003"]}},
        "outcomes": {
            "7001": {"code": "1"},
            "7002": {"code": "X"},
            "7003": {"code": "2"},
        },
        "odds": {"7001": 2.1, "7002": 3.2, "7003": 3.4},
        "categories": {str(category_id): {"tournaments": [tournament_id]}},
        "tournaments": {str(tournament_id): {"tournamentName": {
            "LALIGA": "LaLiga EA Sports",
            "PREMIER": "Premier League",
            "HYPERMOTION": "LaLiga Hypermotion",
            "CHAMPIONSHIP": "Championship",
            "BUNDESLIGA": "Bundesliga",
            "LIGUE1": "Ligue 1",
            "SERIEA": "Serie A",
        }[competition_id]}},
    }


def test_preloaded_state_reports_missing_matches_and_bad_html():
    state, error = extract_preloaded_state('var PRELOADED_STATE = {"matches": {}};')
    assert state == {"matches": {}}
    assert error == "empty_matches_index"

    state, error = extract_preloaded_state('var PRELOADED_STATE = {"bets": {}};')
    assert state == {"bets": {}}
    assert error == "missing_matches_key"

    state, error = extract_preloaded_state('var PRELOADED_STATE = {"matches": []};')
    assert state == {"matches": []}
    assert error == "invalid_matches_index"

    state, error = extract_preloaded_state("<html>challenge</html>")
    assert state is None
    assert error == "PRELOADED_STATE_ABSENT"


def test_only_current_captured_winamax_quotes_are_reusable():
    fresh = {
        "matched": True,
        "is_stale": False,
        "freshness": "FRESH",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "fetch_status": "FETCHED",
        "lookup_status": "MATCHED_WITH_1X2",
        "1X2": {"1": 2.1, "X": 3.2, "2": 3.4},
    }
    previous_export = {
        "matched": True,
        "1X2": {"1": 2.1, "X": 3.2, "2": 3.4},
    }
    assert has_fresh_winamax_1x2(fresh) is True
    assert has_fresh_winamax_1x2(previous_export) is False
    assert has_fresh_winamax_1x2({**fresh, "is_stale": True}) is False
    assert has_current_cycle_winamax_result(fresh) is True
    failed_lookup = {
        "fetch_status": "BLOCKED",
        "fetch_error": "BLOCKED_HTTP_403",
        "lookup_status": "SOURCE_UNAVAILABLE",
        "matched": False,
    }
    assert has_current_cycle_winamax_result(failed_lookup) is True
    assert has_current_cycle_winamax_result(previous_export) is False


def test_http_403_is_reported_without_retry():
    response = type("Response", (), {
        "returncode": 0,
        "stdout": "<html>Forbidden</html>\n__WINAMAX_HTTP_STATUS__:403",
    })()
    with patch("scraper.winamax_scraper.subprocess.run", return_value=response) as run:
        state, error, status = WinamaxScraper._fetch_preloaded_state(
            WINAMAX_FOOTBALL_FEED_URL
        )

    assert state is None
    assert error == "BLOCKED_HTTP_403"
    assert status == 403
    run.assert_called_once()


def test_dynamic_competition_resolution_uses_provider_metadata():
    for comp_id, tournament_id, category_id, _name in (
        ("LALIGA", 36, 32, "LaLiga EA Sports"),
        ("PREMIER", 1, 1, "Premier League"),
        ("HYPERMOTION", 37, 32, "LaLiga Hypermotion"),
        ("CHAMPIONSHIP", 2, 1, "Championship"),
        ("BUNDESLIGA", 42, 30, "Bundesliga"),
        ("LIGUE1", 4, 7, "Ligue 1"),
        ("SERIEA", 33, 31, "Serie A"),
    ):
        payload = _state(
            competition_id=comp_id,
            tournament_id=tournament_id,
            category_id=category_id,
        )
        assert WinamaxScraper._resolve_tournament_id(payload, comp_id) == str(tournament_id)
        assert WinamaxScraper._resolve_category_id(payload, comp_id, str(tournament_id)) == str(category_id)


def test_predictive_scraper_replays_existing_real_winamax_capture_offline(tmp_path):
    capture_path = Path(__file__).parent / "fixtures" / "winamax_match_71945378.json"
    payload = json.loads(capture_path.read_text(encoding="utf-8"))
    payload["_metadata"] = {
        "source": "winamax",
        "sport_id": "1",
        "feed_scope": "football",
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    (tmp_path / WINAMAX_FOOTBALL_FEED_CACHE).write_text(
        json.dumps(payload), encoding="utf-8"
    )

    scraper = WinamaxScraper(cache_dir=tmp_path, offline=True)
    odds = scraper.get_match_odds("Lecce", "Genoa", "SERIEA")

    assert odds["matched"] is True
    assert odds["match_id"] == "71945378"
    assert odds["lookup_status"] == "MATCHED_WITH_1X2"
    assert set(odds["1X2"]) == {"1", "X", "2"}
    assert all(float(value) > 1.0 for value in odds["1X2"].values())


def test_shared_football_feed_is_fetched_once_for_multiple_competitions(tmp_path):
    payload = _state()
    fetch_response = lambda url: (
        (payload, None, 200)
        if url == WINAMAX_FOOTBALL_FEED_URL
        else (None, "BLOCKED_HTTP_403", 403)
    )
    scraper = WinamaxScraper(cache_dir=tmp_path, offline=False)
    with patch.object(
        WinamaxScraper,
        "_fetch_preloaded_state",
        side_effect=fetch_response,
    ) as fetch:
        scraper.get_match_odds("Real Madrid", "Barcelona", "LALIGA")
        scraper.get_match_odds("Other Home", "Other Away", "HYPERMOTION")

    feed_calls = [call for call in fetch.call_args_list if call.args[0] == WINAMAX_FOOTBALL_FEED_URL]
    assert len(feed_calls) == 1


def test_blocked_shared_feed_is_not_requested_again_for_another_competition(tmp_path):
    scraper = WinamaxScraper(cache_dir=tmp_path, offline=False)
    with patch.object(
        WinamaxScraper,
        "_fetch_preloaded_state",
        return_value=(None, "BLOCKED_HTTP_403", 403),
    ) as fetch:
        first = scraper.get_match_odds("Real Madrid", "Barcelona", "LALIGA")
        second = scraper.get_match_odds("Lecce", "Genoa", "SERIEA")

    assert fetch.call_count == 1
    assert first["fetch_status"] == second["fetch_status"] == "BLOCKED"
    assert first["fetch_error"] == second["fetch_error"] == "BLOCKED_HTTP_403"
    assert first["fetch_http_status"] == second["fetch_http_status"] == 403
    assert first["diagnostics"]["latest_capture"] == {
        "status": "BLOCKED", "error": "BLOCKED_HTTP_403", "http_status": 403,
    }
    assert first["diagnostics"]["feed"]["capture"]["snapshot_source"] == "no_usable_snapshot"


def test_empty_shared_feed_gets_one_bounded_retry_and_recovers(tmp_path):
    payload = _state()
    scraper = WinamaxScraper(cache_dir=tmp_path, offline=False)
    with patch.object(
        WinamaxScraper,
        "_fetch_preloaded_state",
        side_effect=[({"matches": {}}, "empty_matches_index", 200), (payload, None, 200), (payload, None, 200)],
    ) as fetch, patch("scraper.winamax_scraper.time.sleep") as sleep:
        odds = scraper.get_match_odds("Real Madrid", "Barcelona", "LALIGA")

    feed_calls = [call for call in fetch.call_args_list if call.args[0] == WINAMAX_FOOTBALL_FEED_URL]
    assert len(feed_calls) == 2
    sleep.assert_called_once_with(0.5)
    assert odds["fetch_status"] == "FETCHED"
    assert odds["fetch_error"] is None
    assert odds["matched"] is True
    assert odds["freshness"] == "FRESH"


def test_empty_shared_feed_retry_remains_unavailable_when_both_responses_are_empty(tmp_path):
    scraper = WinamaxScraper(cache_dir=tmp_path, offline=False)
    with patch.object(
        WinamaxScraper,
        "_fetch_preloaded_state",
        return_value=({"matches": {}}, "empty_matches_index", 200),
    ) as fetch, patch("scraper.winamax_scraper.time.sleep"):
        odds = scraper.get_match_odds("Real Madrid", "Barcelona", "LALIGA")

    assert fetch.call_count == 2
    assert odds["fetch_status"] == "INVALID_PAYLOAD"
    assert odds["fetch_error"] == "empty_matches_index"
    assert odds["matched"] is False


def test_malformed_matches_shapes_are_not_retried(tmp_path):
    for payload, error in (
        ({"bets": {}}, "missing_matches_key"),
        ({"matches": []}, "invalid_matches_index"),
    ):
        scraper = WinamaxScraper(cache_dir=tmp_path / error, offline=False)
        with patch.object(
            WinamaxScraper, "_fetch_preloaded_state", return_value=(payload, error, 200)
        ) as fetch, patch("scraper.winamax_scraper.time.sleep") as sleep:
            odds = scraper.get_match_odds("Real Madrid", "Barcelona", "LALIGA")

        assert fetch.call_count == 1
        sleep.assert_not_called()
        assert odds["fetch_error"] == error
        assert odds["fetch_status"] == "INVALID_PAYLOAD"


def test_alias_matching_and_reversed_provider_order_are_handled(tmp_path):
    # La font publica el local com a competidor 1 i el visitant com a 2;
    # la predicció arriba en l'ordre invers, així que cal invertir 1 i 2.
    payload = _state(
        competitor1="Real Madrid",
        competitor2="Barcelona",
    )
    payload["_metadata"] = {
        "source": "winamax",
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    (tmp_path / "winamax_cache_tid_32.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    scraper = WinamaxScraper(cache_dir=tmp_path, offline=True)
    odds = scraper.get_match_odds("Barcelona", "Real Madrid", "LALIGA")
    assert odds["matched"] is True
    assert odds["1X2"] == {"1": 3.4, "X": 3.2, "2": 2.1}
    assert odds["lookup_status"] == "MATCHED_WITH_1X2"


def test_multword_alias_normalization_matches_manchester_variants(tmp_path):
    payload = _state(
        competition_id="PREMIER",
        tournament_id=1,
        category_id=1,
        competitor1="Man City",
        competitor2="Liverpool",
    )
    payload["_metadata"] = {
        "source": "winamax",
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    (tmp_path / "winamax_cache_tid_1.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    odds = WinamaxScraper(cache_dir=tmp_path, offline=True).get_match_odds(
        "Manchester City", "Liverpool", "PREMIER"
    )
    assert odds["matched"] is True
    assert odds["lookup_status"] == "MATCHED_WITH_1X2"


def test_finished_fixture_is_not_associated_as_current(tmp_path):
    payload = _state(status="ENDED")
    payload["_metadata"] = {
        "source": "winamax",
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    (tmp_path / "winamax_cache_tid_32.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    response = type("Response", (), {
        "returncode": 1,
        "stdout": "",
        "stderr": "network unavailable in fixture",
    })()
    with patch("scraper.winamax_scraper.subprocess.run", return_value=response):
        odds = WinamaxScraper(cache_dir=tmp_path, offline=False).get_match_odds(
            "Real Madrid", "Barcelona", "LALIGA"
        )
    assert odds["matched"] is False
    assert odds["match_status"] == "NO_MATCHES_FOR_COMPETITION"
    assert odds["lookup_status"] == "SOURCE_UNAVAILABLE"
