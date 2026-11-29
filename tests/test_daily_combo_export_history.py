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
