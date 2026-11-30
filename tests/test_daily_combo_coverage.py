from engine.combo_bet_engine import ComboBetEngine
from engine.web_data_exporter import WebDataExporter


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
    assert [m["error"] for m in coverage["excluded_matches"]] == ["missing_or_empty_matches"] * 4
    assert all(not suite[c] for c in ("safe", "semi", "risky"))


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

\n