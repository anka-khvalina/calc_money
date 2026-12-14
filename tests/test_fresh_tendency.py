"""БТ-5: серия, обрыв, пропуски дыр, веса. Без живой базы."""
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


def test_case_two_same_direction_fires():
    events = [_ok(1, "2026-09-01", 1.5), _ok(2, "2026-09-08", 2.0)]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is True
    assert series["direction"] == 1
    assert series["length"] == 2
    assert ft.THRESHOLD_PP == 1.0


def test_case_tolerance_ends_series():
    # |Δ| ≤ 1 pp breaks; strictly > 1 required
    events = [_ok(1, "2026-09-01", 5.0), _ok(2, "2026-09-08", 1.0)]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is False
    assert series["stoppedBy"] == "within_tolerance"
    events2 = [_ok(1, "2026-09-01", 5.0), _ok(2, "2026-09-08", 0.5)]
    series2 = ft.active_series(ft.team_timeline(events2, 1))
    assert series2["active"] is False
    assert series2["stoppedBy"] == "within_tolerance"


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


def test_case_missing_skipped_does_not_break_series():
    # hole in the middle: keep both sides if same sign and |Δ| > 1
    events = [
        _ok(1, "2026-09-01", 4.0),
        _gap(2, "2026-09-08"),
        _ok(3, "2026-09-15", 4.0),
        _ok(4, "2026-09-22", 3.0),
    ]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is True
    assert series["matchIds"] == [1, 3, 4]
    assert any(s["status"] == "missing_ideal" for s in series["skipped"])
    # hole is the latest match → skip and keep older agreeing tail
    events2 = [_ok(1, "2026-09-01", 4.0), _ok(2, "2026-09-08", 4.0), _gap(3, "2026-09-15", "missing_closing")]
    series2 = ft.active_series(ft.team_timeline(events2, 1))
    assert series2["active"] is True
    assert series2["matchIds"] == [1, 2]
    assert series2["skipped"][0]["status"] == "missing_closing"


def test_acceptance_missing_closing_in_series_note():
    # −1.4 → −2.0 → missing closing → −1.8 (newest → older or chrono — same set)
    events = [
        _ok(1, "2026-09-01", -1.8),
        _gap(2, "2026-09-08", "missing_closing"),
        _ok(3, "2026-09-15", -2.0),
        _ok(4, "2026-09-22", -1.4),
    ]
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is True
    assert series["direction"] == -1
    assert series["length"] == 3
    assert series["matchIds"] == [1, 3, 4]
    summary = series["signalSummary"]
    assert "Рынок оценил шансы команды выше нас в 3 матчах" in summary
    assert "По 1 матчу: Нет closing" in summary
    block = ft.fresh_block(events, 1, 2)
    assert block["thresholdPp"] == 1.0
    assert "выше нас в 3 матчах" in block["home"]["signalSummary"]
    assert "Нет closing" in block["home"]["signalSummary"]
    assert block["home"]["teamName"] == "H"
    assert block["home"]["conclusion"]
    win_rows = [m for m in block["home"]["matches"] if m.get("hasWinOdds")]
    assert all(m.get("ourWinOdds") is not None and m.get("marketWinOdds") is not None for m in win_rows)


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


def _curve(base, steps, slope, *, index):
    rows = []
    for s in steps:
        row = [base[0], base[1], base[2]]
        row[index] = base[index] + s * slope
        # keep a simplex-ish row; replay only checks the zero step against stored probs
        rows.append(row)
    return rows


def _attach_snapshot(ev):
    p = list(ev["pO"])
    steps = [-0.4, 0.0, 0.4]
    ev["snapshot"] = {
        "version": 1,
        "replayOk": True,
        "savedAt": "2026-09-01T12:00:00+00:00",
        "probs": {"home": p[0], "draw": p[1], "away": p[2]},
        "settings": {"neutral": False, "derby": False, "ha": 0.2, "hEff": 0.2},
        "home": {"teamId": ev["homeTeamId"], "rating": 0.1, "attack": 0.2, "defense": -0.05},
        "away": {"teamId": ev["awayTeamId"], "rating": -0.1, "attack": 0.0, "defense": 0.05},
        "strengthKnob": "rating += δ, attack += δ, defense -= δ",
        "steps": steps,
        "homeCurve": _curve(p, steps, 0.25, index=0),
        "awayCurve": _curve(p, steps, 0.25, index=2),
    }
    ev["replayOk"] = ft.snapshot_replays(ev["snapshot"], p)
    return ev


def test_block_without_snapshot_uses_deviation_fallback():
    # Сигнал есть; снимков нет → fallback «По отклонениям серии», не пустой хвост.
    events = [_ok(1, "2026-09-01", 3.0), _ok(2, "2026-09-08", 4.0)]
    block = ft.fresh_block(events, 1, 2)
    assert block["home"]["signal"] is True
    assert block["rangeReady"] is True
    assert block["rangeAvailable"] is False
    assert block["range"] is None
    adj = block["home"]["adjustment"]
    assert adj is not None
    assert adj["method"] == ft.RANGE_METHOD_DEVIATION
    assert adj["label"] == ft.RANGE_LABEL_DEVIATION
    # closing−our = −dev: −3 … −4
    assert abs(adj["lo"] - (-4.0)) < 1e-9
    assert abs(adj["hi"] - (-3.0)) < 1e-9
    assert block["canReproduceHistory"] is False
    assert "отклонениям" in block["rangeReason"]
    assert any(m["inSeries"] for m in block["home"]["matches"])


def test_snapshot_replay_must_match_saved_probs():
    ev = _attach_snapshot(_ok(1, "2026-09-01", 3.0))
    assert ev["replayOk"] is True
    broken = dict(ev["snapshot"])
    broken["probs"] = {"home": 0.9, "draw": 0.05, "away": 0.05}
    assert ft.snapshot_replays(broken, ev["pO"]) is False
    assert ft.snapshot_replays(None, ev["pO"]) is False


def test_two_reproducible_snapshots_give_strength_bounds():
    # closing home win is 0.40; our probs sit above it. δ moves home win by 0.25 per unit.
    a = _attach_snapshot(_ok(1, "2026-09-01", 3.0))
    b = _attach_snapshot(_ok(2, "2026-09-08", 4.0))
    block = ft.fresh_block([a, b], 1, 2)
    assert block["rangeReady"] is True
    adj = block["home"]["adjustment"]
    assert adj is not None
    assert adj["method"] == ft.RANGE_METHOD_STRENGTH
    # dev 3 → p=0.43, target 0.40, δ=-0.12; dev 4 → p=0.44, δ=-0.16
    assert abs(adj["lo"] - (-0.16)) < 1e-9
    assert abs(adj["hi"] - (-0.12)) < 1e-9
    assert block["range"] is None  # кэфы считает линия, не сервер
    assert all(m["inRangeSeries"] for m in block["home"]["matches"])


def test_missing_closing_skipped_for_range_when_snapshots_ok():
    # missing closing between two reproducible snapshots → range still ready
    old = _attach_snapshot(_ok(1, "2026-09-01", 4.0))
    hole = _gap(2, "2026-09-08", "missing_closing")
    newest = _attach_snapshot(_ok(3, "2026-09-15", 4.0))
    block = ft.fresh_block([old, hole, newest], 1, 2)
    assert block["home"]["signal"] is True
    assert block["home"]["length"] == 2
    assert block["rangeReady"] is True
    assert block["home"]["adjustment"]["matchIds"] == [1, 3]


def test_snapshot_gap_skipped_for_strength_keeps_signal():
    # newest without snapshot: остаётся в сигнале; strength берёт два старых снимка
    old = _attach_snapshot(_ok(1, "2026-09-01", 4.0))
    mid = _attach_snapshot(_ok(2, "2026-09-08", 4.0))
    newest = _ok(3, "2026-09-15", 4.0)
    block = ft.fresh_block([old, mid, newest], 1, 2)
    assert block["home"]["signal"] is True
    assert block["home"]["length"] == 3
    assert block["rangeReady"] is True
    adj = block["home"]["adjustment"]
    assert adj["method"] == ft.RANGE_METHOD_STRENGTH
    assert adj["matchIds"] == [1, 2]
    # один снимок + один без → strength нет, fallback по всей серии сигнала
    only_one = _attach_snapshot(_ok(1, "2026-09-01", 4.0))
    bare = _ok(2, "2026-09-08", 4.0)
    block2 = ft.fresh_block([only_one, bare], 1, 2)
    assert block2["home"]["signal"] is True
    assert block2["home"]["adjustment"]["method"] == ft.RANGE_METHOD_DEVIATION
    assert set(block2["home"]["adjustment"]["matchIds"]) == {1, 2}
    # older bare + two fresh snapshots → strength на двух свежих
    newest_ok = _attach_snapshot(_ok(3, "2026-09-15", 4.0))
    bare_old = _ok(1, "2026-09-01", 4.0)
    mid_ok = _attach_snapshot(_ok(2, "2026-09-08", 4.0))
    block3 = ft.fresh_block([bare_old, mid_ok, newest_ok], 1, 2)
    assert block3["rangeReady"] is True
    assert block3["home"]["adjustment"]["method"] == ft.RANGE_METHOD_STRENGTH
    assert block3["home"]["adjustment"]["matchIds"] == [2, 3]


def test_madrid_fallback_deviation_example():
    """Anna: Δ −4.14…−6.05, base П2 71.7% → 75.84–77.75% → 1.25–1.28 @ 3%."""
    # Real Madrid away/home mix; our−closing negative → рынок выше нас
    rows = [
        ("2026-10-01", -6.05),
        ("2026-10-08", -4.32),
        ("2026-10-15", -5.51),
        ("2026-10-22", -4.14),
    ]
    events = []
    for i, (date, dev) in enumerate(rows, start=1):
        # team 35 always away so win uses p2
        ev = _ok(i, date, 0.0, home=99, away=35)
        # rebuild p so away-win Δ = dev
        p_m = [0.20, 0.20, 0.60]
        p_o = [0.20, 0.20, 0.60 + dev / 100.0]
        s = sum(p_o)
        p_o = [x / s for x in p_o]
        # exact win_dev on away
        target_po2 = p_m[2] + dev / 100.0
        rest = 1.0 - target_po2
        p_o = [rest * 0.5, rest * 0.5, target_po2]
        ev["pO"] = p_o
        ev["pM"] = p_m
        ev["homeTeam"] = "Opp"
        ev["awayTeam"] = "Real Madrid"
        events.append(ev)
    # hole at the end — skip, series keeps four
    events.append(_gap(99, "2026-10-29", "missing_closing"))
    events[-1]["homeTeamId"] = 99
    events[-1]["awayTeamId"] = 35
    events[-1]["awayTeam"] = "Real Madrid"

    block = ft.fresh_block(events, 21, 35)
    side = block["away"]
    assert side["signal"] is True
    assert side["direction"] == -1
    assert side["length"] == 4
    adj = side["adjustment"]
    assert adj["method"] == ft.RANGE_METHOD_DEVIATION
    assert adj["label"] == "По отклонениям серии"
    # closing−our = −dev → +4.14 … +6.05
    assert abs(adj["lo"] - 4.14) < 1e-9
    assert abs(adj["hi"] - 6.05) < 1e-9

    base_p2 = 0.717
    p_lo, p_hi = ft.apply_deviation_pp(base_p2, adj["lo"], adj["hi"])
    assert abs(p_lo - 0.7584) < 1e-9
    assert abs(p_hi - 0.7775) < 1e-9
    k_lo = ft.odds_from_prob(p_hi, 0.03)  # higher p → lower odds
    k_hi = ft.odds_from_prob(p_lo, 0.03)
    assert abs(k_lo - 1.25) < 0.01
    assert abs(k_hi - 1.28) < 0.01


def test_signal_ignores_replay_ok_gate():
    # Два идеала без снимка — сигнал есть; snapshot не гейтит.
    events = [_ok(1, "2026-09-01", -2.5), _ok(2, "2026-09-08", -3.0)]
    for ev in events:
        ev["replayOk"] = False
    series = ft.active_series(ft.team_timeline(events, 1))
    assert series["active"] is True
    assert series["length"] == 2


def test_history_both_directions_beats_season_bias():
    # Серия +, затем серия − → пояснение «в разные стороны», без сезонной доли.
    events = [
        _ok(1, "2026-09-01", 3.0),
        _ok(2, "2026-09-08", 3.2),
        _ok(3, "2026-09-15", -3.5),
        _ok(4, "2026-09-22", -3.1),
        _ok(5, "2026-09-29", -3.0),
        _ok(6, "2026-10-06", -2.5),
        _ok(7, "2026-10-13", -2.2),
        _ok(8, "2026-10-20", -2.1),
        _ok(9, "2026-10-27", -2.4),
        _ok(10, "2026-11-03", -2.0),
    ]
    block = ft.fresh_block(events, 1, 2)
    note = block["home"]["historyNote"]
    assert note is not None
    assert note["kind"] == ft.HISTORY_BOTH
    assert "разные стороны" in note["text"]
    assert "Показать матчи" in note["text"]
    assert len(note["series"]) >= 2
    # newest series first
    assert note["series"][0]["direction"] == -1
    assert block["historyNotes"]
    # нет сезонной доли рядом
    assert note["kind"] != ft.HISTORY_BIAS


def test_history_season_bias_not_a_series():
    # 9/10 |Δ|>1 в одну сторону, один в допуске — доля есть, активной серии нет.
    events = [_ok(i, f"2026-09-{i:02d}", -3.0) for i in range(1, 10)]
    events.append(_ok(10, "2026-09-10", -0.5))  # tolerance ends series + counts in denom
    block = ft.fresh_block(events, 1, 2)
    assert block["home"]["signal"] is False
    assert block["home"]["adjustment"] is None
    note = block["home"]["historyNote"]
    assert note["kind"] == ft.HISTORY_BIAS
    assert "9 из 10" in note["text"]
    assert "выше нас" in note["text"]
    assert block["rangeReady"] is False


def test_history_interrupted_series_alaves_style():
    # +3.20, +2.34, затем −2.69 → серия из 2 прервалась; новый сигнал не набирает 2.
    events = [
        _ok(1, "2026-09-01", 0.33),
        _ok(2, "2026-09-08", 3.20),
        _ok(3, "2026-09-15", 2.34),
        _ok(4, "2026-09-22", -2.69),
    ]
    events[0]["awayTeam"] = "Sevilla"
    events[1]["awayTeam"] = "Deportivo"
    events[2]["awayTeam"] = "Real Madrid"
    events[3]["awayTeam"] = "Espanyol"
    for ev in events:
        ev["homeTeam"] = "Alaves"
    block = ft.fresh_block(events, 1, 2)
    assert block["home"]["signal"] is False
    note = block["home"]["historyNote"]
    assert note is not None
    assert note["kind"] == ft.HISTORY_INTERRUPT
    assert "Серия из 2 матчей прервалась против Espanyol" in note["text"]
    assert "Alaves" in note["text"]
    assert "2,69" in note["text"]
    assert "выше нас" in note["text"]


def test_tendency_odds_only_when_active_series_and_fork():
    # Нет активной серии → нет adjustment / rangeReady, даже если история есть.
    events = [_ok(1, "2026-09-01", 3.0), _ok(2, "2026-09-08", -3.0)]
    block = ft.fresh_block(events, 1, 2)
    assert block["home"]["signal"] is False
    assert block["home"]["adjustment"] is None
    assert block["rangeReady"] is False
    assert block["adjustments"]["home"] is None


def _ok_ou(mid, date, over_dev, *, home=1, away=2, line=2.5):
    """OU event: over_dev = our P(Over) − market P(Over) in pp."""
    p_m_o = 0.48
    p_o_o = p_m_o + over_dev / 100.0
    p_m_u = 1.0 - p_m_o
    p_o_u = 1.0 - p_o_o
    return {
        "matchId": mid,
        "date": date,
        "homeTeamId": home,
        "awayTeamId": away,
        "homeTeam": "H",
        "awayTeam": "A",
        "status": "ok",  # 1X2 unused for Total block
        "ouStatus": "ok",
        "ouPO": [p_o_o, p_o_u],
        "ouPM": [p_m_o, p_m_u],
        "ourOuOdds": {"over": 1.0 / p_o_o, "under": 1.0 / p_o_u},
        "marketOuOdds": {"over": 1.0 / p_m_o, "under": 1.0 / p_m_u},
        "ourTotalLine": line,
        "marketTotalLine": line,
    }


def _gap_ou(mid, date, status="missing_ideal"):
    return {
        "matchId": mid,
        "date": date,
        "homeTeamId": 1,
        "awayTeamId": 2,
        "homeTeam": "H",
        "awayTeam": "A",
        "ouStatus": status,
    }


def test_total_series_two_same_sign_fires():
    events = [_ok_ou(1, "2026-09-01", 1.5), _ok_ou(2, "2026-09-08", 2.0)]
    series = ft.active_series(ft.team_timeline_ou(events, 1), summary_fn=ft.ou_signal_summary_text)
    assert series["active"] is True
    assert series["direction"] == 1
    assert series["length"] == 2
    assert "Over" in series["signalSummary"]


def test_total_missing_ou_does_not_break_series():
    events = [
        _ok_ou(1, "2026-09-01", -2.0),
        _gap_ou(2, "2026-09-08", "missing_closing"),
        _ok_ou(3, "2026-09-15", -2.5),
    ]
    series = ft.active_series(ft.team_timeline_ou(events, 1), summary_fn=ft.ou_signal_summary_text)
    assert series["active"] is True
    assert series["matchIds"] == [1, 3]
    assert "Нет closing" in series["signalSummary"]


def test_total_tolerance_and_flip_break():
    events = [_ok_ou(1, "2026-09-01", 3.0), _ok_ou(2, "2026-09-08", 0.5)]
    s = ft.active_series(ft.team_timeline_ou(events, 1))
    assert s["active"] is False
    assert s["stoppedBy"] == "within_tolerance"
    events2 = [_ok_ou(1, "2026-09-01", 3.0), _ok_ou(2, "2026-09-08", -2.0)]
    s2 = ft.active_series(ft.team_timeline_ou(events2, 1))
    assert s2["active"] is False
    assert s2["stoppedBy"] == "direction_flip"


def test_total_block_deviation_range_no_role_filter():
    events = [_ok_ou(1, "2026-09-01", 3.0), _ok_ou(2, "2026-09-08", 4.0)]
    block = ft.fresh_total_block(events, 1, 2)
    assert block["trackedSide"] == "over"
    assert block["home"]["signal"] is True
    assert block["rangeReady"] is True
    assert block["canShiftStrengthInCalculator"] is False
    adj = block["adjustment"]
    assert adj is not None
    assert adj["method"] == ft.RANGE_METHOD_DEVIATION
    # closing−our = −dev → −4 … −3
    assert abs(adj["lo"] - (-4.0)) < 1e-9
    assert abs(adj["hi"] - (-3.0)) < 1e-9
    assert block["adjustments"]["over"] is adj
    # different total lines still count (no line-equality filter)
    events2 = [
        _ok_ou(1, "2026-09-01", -2.2, line=2.0),
        _ok_ou(2, "2026-09-08", -2.8, line=3.0),
    ]
    block2 = ft.fresh_total_block(events2, 1, 2)
    assert block2["home"]["signal"] is True
    assert block2["rangeReady"] is True


def test_total_home_away_calendar_merged():
    # team 1 away then home — one calendar; Over Δ same-sign
    away = _ok_ou(1, "2026-09-01", 2.5, home=9, away=1)
    home = _ok_ou(2, "2026-09-08", 3.0, home=1, away=8)
    block = ft.fresh_total_block([away, home], 1, 2)
    assert block["home"]["signal"] is True
    assert block["home"]["length"] == 2
    assert block["rangeReady"] is True
