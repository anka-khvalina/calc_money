"""Unit tests for calendar --dates-only planning (no network)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "import_epl_calendar_xlsx.py"


def _load_script():
    import sys

    spec = importlib.util.spec_from_file_location("import_epl_calendar_xlsx", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_plan_date_updates_unique_pair():
    mod = _load_script()
    fixtures = [
        mod.CalendarFixture("2026-11-23", "Arsenal", "Chelsea", "Подтверждена"),
    ]
    team_map = {"Arsenal": 1, "Chelsea": 2}
    db = [{"id": 10, "match_date": "2026-11-21", "home_team_id": 1, "away_team_id": 2}]
    plan = mod.plan_date_updates(fixtures, team_map, db)
    assert plan["unchanged"] == 0
    assert len(plan["updates"]) == 1
    assert plan["updates"][0]["match_id"] == 10
    assert plan["updates"][0]["new_date"] == "2026-11-23"
    assert plan["updates"][0]["old_date"] == "2026-11-21"
    assert plan["skipped"] == []


def test_plan_date_updates_skips_unclear():
    mod = _load_script()
    fixtures = [
        mod.CalendarFixture("2026-01-01", "Unknown FC", "Chelsea"),
        mod.CalendarFixture("2026-01-02", "Arsenal", "Chelsea"),
        mod.CalendarFixture("2026-01-03", "Liverpool", "Everton"),
    ]
    team_map = {"Arsenal": 1, "Chelsea": 2, "Liverpool": 3, "Everton": 4}
    db = [
        {"id": 10, "match_date": "2026-01-02", "home_team_id": 1, "away_team_id": 2},
        {"id": 11, "match_date": "2026-01-01", "home_team_id": 3, "away_team_id": 4},
        {"id": 12, "match_date": "2026-06-01", "home_team_id": 3, "away_team_id": 4},
    ]
    plan = mod.plan_date_updates(fixtures, team_map, db)
    reasons = {s["reason"] for s in plan["skipped"]}
    assert "unknown_team" in reasons
    assert "ambiguous_pair" in reasons
    assert plan["unchanged"] == 1
    assert plan["updates"] == []
