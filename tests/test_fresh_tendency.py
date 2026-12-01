"""БТ-5: серия, обрыв, веса. Без живой базы."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import fresh_tendency as ft  # noqa: E402


def _ok(mid, date, dev, *, home=1, away=2):
    # dev is home-win pp if we look from team 1 at home. Build p so win_dev matches.
    p_m = [0.40, 0.30, 0.30]
    p_o = [0.40 + dev / 100.0, 0.30 - dev / 200.0, 0.30 - dev / 200.0]
    return {
        "matchId": mid,
        "date": date,
        "homeTeamId": home,
        "awayTeamId": away,
        "homeTeam": "H",
        "awayTeam": "A",
        "status": "ok",
        "pO": p_o,
        "pM": p_m,
        "ourOdds": {"home": 2.2, "draw": 3.3, "away": 3.4},
        "marketOdds": {"home": 2.4, "draw": 3.2, "away": 3.1},
    }


def _gap(mid, date, status="missing_ideal"):
    return {
        "matchId": mid,
        "date": date,
        "homeTeamId": 1,
        "awayTeamId": 2,
        "homeTeam": "H",
        "awayTeam": "A",
        "status": status,
    }


def test_case_two_consecutive_same_direction_fires():
    events = [_ok(1, "2026-09-01", 3.0), _ok(2, "2026-09-08", 4.0)]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is True
    assert series["direction"] == 1
    assert series["length"] == 2


def test_case_tolerance_ends_series():
    events = [_ok(1, "2026-09-01", 5.0), _ok(2, "2026-09-08", 0.5)]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is False
    assert series["stoppedBy"] == "within_tolerance"


def test_case_direction_flip_stops_before_older_run():
    # newest is the opposite sign, so the older pair is not the fresh tail
    events = [_ok(1, "2026-09-01", 4.0), _ok(2, "2026-09-08", 4.0), _ok(3, "2026-09-15", -3.5)]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is False
    assert series["stoppedBy"] == "direction_flip"
    # two newest agree, third flips: signal is only the fresh tail
    events2 = [_ok(1, "2026-09-01", -4.0), _ok(2, "2026-09-08", 3.0), _ok(3, "2026-09-15", 3.2)]
    series2 = ft.active_series(ft.team_timeline(events2, 1))
    assert series2["active"] is True
    assert series2["matchIds"] == [2, 3]
    assert series2["direction"] == 1


def test_case_missing_cannot_be_skipped():
    events = [_ok(1, "2026-09-01", 4.0), _gap(2, "2026-09-08"), _ok(3, "2026-09-15", 4.0), _ok(4, "2026-09-22", 3.0)]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is True
    assert series["matchIds"] == [3, 4]
    # hole is the latest match → no signal, even if older matches agree
    events2 = [_ok(1, "2026-09-01", 4.0), _ok(2, "2026-09-08", 4.0), _gap(3, "2026-09-15", "missing_closing")]
    series2 = ft.active_series(ft.team_timeline(events2, 1))
    assert series2["active"] is False
    assert series2["stoppedBy"] == "missing_closing"


def test_home_and_away_are_one_sequence():
    # team 1 away (win dev uses p2), then home
    away = _ok(1, "2026-09-01", 0.0, home=9, away=1)
    away["pO"] = [0.30, 0.30, 0.45]
    away["pM"] = [0.30, 0.30, 0.40]  # +5 pp on team 1's win
    home = _ok(2, "2026-09-08", 3.0, home=1, away=8)
    series = ft.active_series(ft.team_timeline([away, home], 1))
    assert series["active"] is True
    assert series["length"] == 2


def test_category_and_weights_are_scenarios_not_a_fixed_match():
    # clear favorite at 1.40 regardless of names
    cat = ft.match_category(1.40, 6.0, equal_home_odds=2.10, equal_away_odds=3.40)
    assert cat["category"] == "clear" and cat["favorite"] == "home"
    # moderate: longer than 1.50, shorter than equal-strength home price
    cat2 = ft.match_category(1.80, 4.2, equal_home_odds=2.10, equal_away_odds=3.40)
    assert cat2["category"] == "moderate"
    # equal: favorite price is not shorter than the equal-strength line
    cat3 = ft.match_category(2.20, 3.10, equal_home_odds=2.10, equal_away_odds=3.40)
    assert cat3["category"] == "equal"
    # reinforcing deltas add; canceling deltas oppose; underdog weight is capped
    reinf = ft.blend_deltas(0.20, 0.10, "moderate")
    assert reinf["relation"] == "reinforcing"
    assert abs(reinf["delta"] - (0.70 * 0.20 + 0.30 * 0.10)) < 1e-9
    cancel = ft.blend_deltas(0.20, -0.10, "clear")
    assert cancel["relation"] == "canceling"
    assert cancel["underdogWeight"] == 0.0
    assert abs(cancel["delta"] - 0.20) < 1e-9


def test_block_has_no_odds_range():
    events = [_ok(1, "2026-09-01", 3.0), _ok(2, "2026-09-08", 4.0)]
    block = ft.fresh_block(events, 1, 2)
    assert block["home"]["signal"] is True
    assert block["rangeAvailable"] is False
    assert block["range"] is None
    assert block["canReproduceHistory"] is False
    assert "базовый кэф" in block["rangeReason"]
    assert any(m["inSeries"] for m in block["home"]["matches"])
