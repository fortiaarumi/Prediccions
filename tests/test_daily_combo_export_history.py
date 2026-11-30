from datetime import date, timedelta

from engine.combo_bet_engine import ComboBetEngine
from engine.web_data_exporter import WebDataExporter


class _EmptyCursor:
    def execute(self, *_args, **_kwargs):
        return self

    def fetchall(self):
        return []


class _EmptyConnection:
    def cursor(self):
        return _EmptyCursor()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _HistoricalComboDB:
    def __init__(self, stored_date, combos):
        self.stored_date = stored_date
        self.combos = combos

    def get_connection(self):
        return _EmptyConnection()

    def get_all_daily_combo_dates(self):
        return [self.stored_date]

    def get_daily_combos_for_date(self, target_date):
        return self.combos if target_date == self.stored_date else []


def _combo(profile, statuses):
    legs = [
        {
            "matchup": f"Home {index} vs Away {index}",
            "home_team_id": f"H{index}",
            "away_team_id": f"A{index}",
            "selection_name": f"Selection {index}",
            "category": "Test",
            "bookie_odd": 1.5,
            "model_prob": 70.0,
            "status": status,
            "actual_result": f"Stored {status}",
        }
        for index, status in enumerate(statuses, start=1)
    ]
    return {
        "profile": profile,
        "stake": 10,
        "combined_odd": 2.25,
        "status": "LOST" if "LOST" in statuses else "PENDING",
        "legs": legs,
    }


def test_partial_daily_history_exports_terminal_results_and_missing_reasons():
    stored_date = (date.today() - timedelta(days=1)).isoformat()
    combos = [
        _combo("SAFE_1", ["LOST", "WON"]),
        _combo("SAFE_2", ["LOST", "WON"]),
        _combo("SEMI_1", ["LOST", "WON"]),
    ]
    exporter = WebDataExporter.__new__(WebDataExporter)
    exporter.db = _HistoricalComboDB(stored_date, combos)
    exporter.combo_engine = ComboBetEngine()
    exporter.tracker = None
    exporter._resolve_leg_matchup_and_teams = lambda leg, default_date="": (
        leg["matchup"], leg["home_team_id"], leg["away_team_id"]
    )
    exporter._find_match_row_for_leg = lambda *args, **kwargs: None
    reasons = {
        "SEMI": "No s'han desat les quotes candidates originals.",
        "RISKY": "No s'han desat les quotes candidates originals.",
    }
    previous_data = {
        "daily_combos": {
            "available_dates": [stored_date],
            "by_date": {stored_date: {"unavailable_reasons": reasons}},
        }
    }

    result = exporter.get_daily_combos_suite([], previous_data=previous_data)
    historical = result["by_date"][stored_date]

    assert [combo["status"] for combo in historical["safe"]] == ["LOST", "LOST"]
    assert [combo["status"] for combo in historical["semi"]] == ["LOST"]
    assert historical["risky"] == []
    assert historical["unavailable_reasons"] == reasons
    assert all(leg["status"] != "PENDING" for combo in historical["safe"] + historical["semi"] for leg in combo["legs"])


def test_export_preserves_failure_evidence_after_empty_matchday(monkeypatch):
    from datetime import datetime
    import engine.web_data_exporter as module

    class Matchday(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 30, 8, tzinfo=tz)

    monkeypatch.setattr(module, "datetime", Matchday)
    exporter = WebDataExporter.__new__(WebDataExporter)
    exporter.db = _HistoricalComboDB("2026-11-30", [])
    exporter.db.delete_daily_combos_for_date = lambda _: None
    exporter.combo_engine = ComboBetEngine()
    fixtures = [{"match_id": str(i), "matchup": f"Home {i} vs Away {i}", "date": "30.11.2026 18:00",
                 "odds_winamax": {"matched": False, "lookup_status": "SOURCE_UNAVAILABLE"}} for i in range(4)]
    data = exporter.get_daily_combos_suite(fixtures)
    day = data["by_date"]["2026-11-30"]
    assert day["diagnostics"]["matches_with_odds"] == 0
    assert day["diagnostics"]["matches_count"] == 4
    monkeypatch.setattr(Matchday, "now", classmethod(lambda cls, tz=None: cls(2026, 12, 1, 8, tzinfo=tz)))
    assert exporter.get_daily_combos_suite([], {"daily_combos": data})["by_date"]["2026-11-30"] == day
