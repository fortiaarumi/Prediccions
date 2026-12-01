from engine.combo_bet_engine import ComboBetEngine
from engine.web_data_exporter import WebDataExporter
from daily_runner import DAILY_PIPELINE_SCHEDULE, get_canonical_pipeline_status


def match(index, feed, markets=()):
    return {
        "match_id": str(index), "matchup": f"Local {index} vs Visitant {index}",
        "odds_winamax": feed, "markets": list(markets), "date": "30.11.2026 20:00",
    }


def test_four_unmatched_stale_feeds_report_source_failure():
    feed = {"matched": False, "freshness": "STALE", "lookup_status": "SOURCE_UNAVAILABLE",
            "fetch_error": "missing_or_empty_matches"}
    suite = ComboBetEngine().generate_daily_combos_suite([match(i, feed) for i in range(4)])
    coverage = suite["diagnostics"]
    assert coverage["matches_count"] == 4 and coverage["matches_with_odds"] == 0
    assert coverage["eligible_selections"] == coverage["discarded_prepared"] == 0
    assert [m["fetch_error"] for m in coverage["excluded_matches"]] == ["missing_or_empty_matches"] * 4
    assert all(m["reason_code"] == "SOURCE_UNAVAILABLE" for m in coverage["excluded_matches"])
    assert coverage["reason_code"] == "SOURCE_UNAVAILABLE"
    assert coverage["excluded_by_reason"] == {"SOURCE_UNAVAILABLE": 4}
    assert all(not suite[c] for c in ("safe", "semi", "risky"))


def _prepared_match(index, odd):
    market = {
        "name": f"Victòria local {index}", "category": "1X2", "bookie": "Winamax",
        "bookie_odd": odd, "model_prob": 60,
    }
    return match(index, {
        "matched": True, "is_stale": False, "freshness": "FRESH",
        "lookup_status": "MATCHED_WITH_1X2",
    }, [market])


def test_zero_fixtures_have_distinct_no_matches_diagnostic():
    suite = ComboBetEngine().generate_daily_combos_suite([])

    assert suite["has_matches"] is False
    assert suite["diagnostics"]["reason_code"] == "NO_MATCHES"
    assert suite["diagnostics"]["matches_count"] == 0
    assert suite["diagnostics"]["category_results"]["SAFE"]["search_performed"] is False


def test_one_verified_match_reports_math_constraint_and_real_matchup():
    single = _prepared_match(1, 1.6)
    single.pop("matchup")
    single["home_team"] = {"name": "Coventry"}
    single["away_team"] = {"name": "Ipswich Town"}

    suite = ComboBetEngine().generate_daily_combos_suite([single])

    assert suite["diagnostics"]["matches_with_odds"] == 1
    assert suite["diagnostics"]["reason_code"] == "INSUFFICIENT_DISTINCT_MATCHES"
    assert "Coventry vs Ipswich Town" in suite["league_note"]
    assert "dos partits diferents" in suite["diagnostics"]["reason"]


def test_two_verified_matches_without_prices_in_profile_ranges_are_infeasible():
    suite = ComboBetEngine().generate_daily_combos_suite([
        _prepared_match(1, 1.2), _prepared_match(2, 1.2),
    ])

    assert suite["diagnostics"]["matches_with_odds"] == 2
    assert suite["diagnostics"]["reason_code"] == "NO_FEASIBLE_COMBINATION"
    assert suite["diagnostics"]["category_results"]["SAFE"]["interval"] == {"min": 2.0, "max": 3.0}
    assert suite["diagnostics"]["category_results"]["SAFE"]["generated"] == 0
    assert not any(suite[category] for category in ("safe", "semi", "risky"))


def test_persisted_old_cron_label_is_replaced_by_current_utc_mapping():
    status = get_canonical_pipeline_status({"schedule": "08:23, 15:23 i 00:23 BCN"})
    assert status["schedule"] == DAILY_PIPELINE_SCHEDULE


def test_stale_feed_cannot_reenter_through_flattened_or_prepared_market():
    candidate = {"name":"Empat", "category":"1X2", "bookie":"Winamax", "bookie_odd":1.55, "model_prob":55}
    good = match(1, {"matched":True, "freshness":"FRESH"}, [candidate])
    old = match(2, {"matched":True, "is_stale":True}, [candidate])
    old.update(odds_1x2_winamax={"X":1.55}, prob_x=55)
    suite = ComboBetEngine().generate_daily_combos_suite([good, old])
    assert suite["diagnostics"]["matches_with_odds"] == 1
    assert suite["diagnostics"]["discarded_prepared"] == 1
    assert not suite["safe"]


def test_distinct_1x2_matches_generate_all_categories_with_sufficient_prices():
    markets = [{"name":name, "category":"1X2", "bookie":"Winamax", "model_prob":prob, "bookie_odd":odd}
               for name, prob, odd in [("1 - Victòria Local", 60, 1.6), ("X - Empat", 25, 3.1), ("2 - Victòria Visitant", 15, 5.5)]]
    suite = ComboBetEngine().generate_daily_combos_suite([match(i, {"freshness":"FRESH"}, markets) for i in range(3)])
    assert suite["diagnostics"]["eligible_selections"] == 9
    for cat, low, high in [("safe",2,3),("semi",9,11),("risky",29,31)]:
        assert len(suite[cat]) == 2
        for combo in suite[cat]:
            assert low <= combo["combined_odd"] <= high
            assert len({leg["match_id"] for leg in combo["legs"]}) == len(combo["legs"])


def test_offset_kickoffs_use_madrid_calendar_date():
    for stamp in ("2026-11-29T23:30:00Z", "2026-11-30T00:30:00+01:00", "30.11.2026 00:30"):
        assert WebDataExporter._normalize_date_iso(stamp) == "2026-11-30"
