"""БТ-5 «Свежая тенденция»: серия отклонений и границы силы по снимку расчёта.

Диапазон кэфа на линии строится только если у хвоста серии есть воспроизводимый
calculation_snapshot и closing. Идеалы без снимка в серию диапазона не входят;
best-effort backfill: scripts/backfill_ideal_calculation_snapshots.py.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

# Заморожено до валидации. Примеры из постановки — сценарии тестов, не эти числа.
THRESHOLD_PP = 2.0
CLEAR_FAVORITE_MAX_ODDS = 1.50
WEIGHTS: Dict[str, Dict[str, float]] = {
    "equal": {"favorite": 0.50, "underdog": 0.50, "underdog_cap": 1.0},
    "moderate": {"favorite": 0.70, "underdog": 0.30, "underdog_cap": 0.35},
    "clear": {"favorite": 1.00, "underdog": 0.00, "underdog_cap": 0.0},
}

REPLAY_TOL = 1e-3
RANGE_REASON_WAIT = (
    "На линии только базовый кэф: нет двух подряд матчей, у которых снимок силы "
    "воспроизводит сохранённые П1/X/П2 и есть closing. Старые прогнозы без снимка "
    "в серию диапазона не входят."
)
RANGE_REASON_READY = (
    "Границы силы серии есть. Кэф на линии — min/max сценариев тем же калькулятором "
    "и той же маржой, что база."
)


def win_dev_pp(p_o: Sequence[float], p_m: Sequence[float], *, role: str) -> float:
    """Наша вероятность победы команды минус closing, в п.п. Без маржи."""
    idx = 0 if role == "home" else 2
    return (float(p_o[idx]) - float(p_m[idx])) * 100.0


def active_series(events: Sequence[Mapping[str, Any]], threshold_pp: float = THRESHOLD_PP) -> Dict[str, Any]:
    """Хвост календаря с конца. Допуск, смена знака или дыра обрывают серию, дыру не перескакиваем.

    events — хронологический порядок одного клуба (дом и гости в одной ленте).
    У события: status 'ok' и devPp, иначе это разрыв.
    """
    picked: List[Mapping[str, Any]] = []
    direction = 0
    stopped_by = None
    for ev in reversed(list(events)):
        status = str(ev.get("status") or "")
        dev = ev.get("devPp")
        if status != "ok" or dev is None:
            stopped_by = status or "missing"
            break
        dev_f = float(dev)
        if abs(dev_f) <= threshold_pp:
            stopped_by = "within_tolerance"
            break
        sign = 1 if dev_f > 0 else -1
        if direction == 0:
            direction = sign
        elif sign != direction:
            stopped_by = "direction_flip"
            break
        picked.append(ev)
    picked.reverse()
    active = len(picked) >= 2
    return {
        "active": active,
        "direction": direction if active else 0,
        "length": len(picked) if active else 0,
        "matchIds": [int(ev["matchId"]) for ev in picked] if active else [],
        "stoppedBy": stopped_by,
    }


def range_series(events: Sequence[Mapping[str, Any]], threshold_pp: float = THRESHOLD_PP) -> Dict[str, Any]:
    """Как active_series, но матч без воспроизводимого снимка обрывает хвост и не перепрыгивается."""
    picked: List[Mapping[str, Any]] = []
    direction = 0
    stopped_by = None
    for ev in reversed(list(events)):
        status = str(ev.get("status") or "")
        dev = ev.get("devPp")
        if status != "ok" or dev is None:
            stopped_by = status or "missing"
            break
        if not ev.get("replayOk"):
            stopped_by = "no_reproducible_snapshot"
            break
        dev_f = float(dev)
        if abs(dev_f) <= threshold_pp:
            stopped_by = "within_tolerance"
            break
        sign = 1 if dev_f > 0 else -1
        if direction == 0:
            direction = sign
        elif sign != direction:
            stopped_by = "direction_flip"
            break
        picked.append(ev)
    picked.reverse()
    active = len(picked) >= 2
    return {
        "active": active,
        "direction": direction if active else 0,
        "length": len(picked) if active else 0,
        "matchIds": [int(ev["matchId"]) for ev in picked] if active else [],
        "stoppedBy": stopped_by,
    }


def _as_probs(value: Any) -> Optional[List[float]]:
    if isinstance(value, Mapping):
        try:
            return [float(value["home"]), float(value["draw"]), float(value["away"])]
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            return [float(value[0]), float(value[1]), float(value[2])]
        except (TypeError, ValueError):
            return None
    return None


def _close_probs(a: Sequence[float], b: Sequence[float], tol: float = REPLAY_TOL) -> bool:
    return max(abs(float(x) - float(y)) for x, y in zip(a, b)) <= tol


def _finite(value: Any) -> bool:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return False
    return n == n


def _curve_at_zero(snap: Mapping[str, Any]) -> Optional[List[float]]:
    steps = snap.get("steps") or []
    curve = snap.get("homeCurve") or []
    for i, step in enumerate(steps):
        try:
            if abs(float(step)) > 1e-9:
                continue
        except (TypeError, ValueError):
            continue
        if i >= len(curve):
            return None
        return _as_probs(curve[i])
    return None


def snapshot_replays(snap: Any, saved_probs: Sequence[float]) -> bool:
    """Нулевая поправка снимка обязана совпасть с сохранёнными вероятностями без маржи.

    Старый идеал без снимка, или снимок, чья кривая в нуле не равна сохранённому 1X2,
    не считается воспроизводимым. Задним числом силы не собираем.
    """
    if not isinstance(snap, Mapping) or not snap.get("replayOk"):
        return False
    saved = _as_probs(saved_probs)
    stored = _as_probs(snap.get("probs"))
    zero = _curve_at_zero(snap)
    if saved is None or stored is None or zero is None:
        return False
    if not _close_probs(zero, stored) or not _close_probs(zero, saved):
        return False
    settings = snap.get("settings") if isinstance(snap.get("settings"), Mapping) else {}
    if not isinstance(settings.get("neutral"), bool):
        return False
    if not _finite(settings.get("ha")) or not _finite(settings.get("hEff")):
        return False
    for side in ("home", "away"):
        club = snap.get(side)
        if not isinstance(club, Mapping):
            return False
        if not all(_finite(club.get(k)) for k in ("rating", "attack", "defense")):
            return False
    if not snap.get("savedAt"):
        return False
    return True


def strength_delta_toward_close(snap: Mapping[str, Any], role: str, target_p: float) -> Optional[float]:
    """δ силы команды, при которой её вероятность победы на кривой снимка ближе всего к closing.

    Если цель лежит между двумя шагами — линейная интерполяция. Иначе ближайший шаг.
    """
    steps = snap.get("steps") or []
    curve = snap.get("homeCurve") if role == "home" else snap.get("awayCurve")
    if not isinstance(curve, list):
        return None
    idx = 0 if role == "home" else 2
    pts: List[tuple] = []
    for step, row in zip(steps, curve):
        probs = _as_probs(row)
        if probs is None:
            continue
        try:
            pts.append((float(step), float(probs[idx])))
        except (TypeError, ValueError):
            continue
    if not pts:
        return None
    pts.sort(key=lambda item: item[0])
    target = float(target_p)
    for (s0, p0), (s1, p1) in zip(pts, pts[1:]):
        if (p0 - target) * (p1 - target) <= 0 and abs(p1 - p0) > 1e-12:
            t = (target - p0) / (p1 - p0)
            return float(s0 + t * (s1 - s0))
    best_s = pts[0][0]
    best_err = abs(pts[0][1] - target)
    for s, p in pts[1:]:
        err = abs(p - target)
        if err < best_err:
            best_s, best_err = s, err
    return float(best_s)


def range_bounds(timeline: Sequence[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """min/max δ по матчам воспроизводимой серии. None, пока таких матчей меньше двух подряд."""
    series = range_series(timeline)
    if not series["active"]:
        return None
    wanted = set(series["matchIds"])
    deltas: List[float] = []
    for ev in timeline:
        if int(ev.get("matchId") or 0) not in wanted:
            continue
        snap = ev.get("snapshot")
        if not isinstance(snap, Mapping):
            return None
        role = str(ev.get("role") or "")
        pm = ev.get("pM") or []
        if role == "home":
            target = pm[0]
        elif role == "away":
            target = pm[2] if len(pm) > 2 else None
        else:
            return None
        if target is None:
            return None
        delta = strength_delta_toward_close(snap, role, float(target))
        if delta is None:
            return None
        deltas.append(float(delta))
    if len(deltas) < 2:
        return None
    return {
        "lo": min(deltas),
        "hi": max(deltas),
        "deltas": deltas,
        "matchIds": series["matchIds"],
    }


def team_timeline(events: Sequence[Mapping[str, Any]], team_id: int) -> List[Dict[str, Any]]:
    """Лента клуба: дом и гости одним календарём."""
    tid = int(team_id)
    out = []
    for ev in events:
        hid = int(ev["homeTeamId"])
        aid = int(ev["awayTeamId"])
        if hid != tid and aid != tid:
            continue
        role = "home" if hid == tid else "away"
        item = dict(ev)
        item["role"] = role
        item["opponent"] = ev.get("awayTeam") if role == "home" else ev.get("homeTeam")
        if ev.get("status") == "ok" and ev.get("pO") and ev.get("pM"):
            item["devPp"] = round(win_dev_pp(ev["pO"], ev["pM"], role=role), 2)
        else:
            item["devPp"] = None
        out.append(item)
    out.sort(key=lambda r: (str(r.get("date") or ""), int(r.get("matchId") or 0)))
    return out


def match_category(
    home_odds: float,
    away_odds: float,
    equal_home_odds: Optional[float],
    equal_away_odds: Optional[float],
    *,
    clear_max: float = CLEAR_FAVORITE_MAX_ODDS,
) -> Dict[str, Any]:
    """Категория по базовой линии до поправок.

    Явный фаворит: его кэф ≤ clear_max.
    Умеренный: длиннее порога, но короче кэфа равных сил с учётом дома.
    Иначе равные.
    """
    home_fav = float(home_odds) <= float(away_odds)
    fav_side = "home" if home_fav else "away"
    fav_odds = float(home_odds) if home_fav else float(away_odds)
    eq = equal_home_odds if home_fav else equal_away_odds
    if fav_odds <= clear_max + 1e-9:
        cat = "clear"
    elif eq is not None and fav_odds < float(eq) - 1e-6:
        cat = "moderate"
    else:
        cat = "equal"
    return {"category": cat, "favorite": fav_side, "favoriteOdds": fav_odds, "equalStrengthOdds": eq}


def _capped_weight(spec: Mapping[str, float]) -> float:
    dog = float(spec["underdog"])
    cap = float(spec["underdog_cap"])
    return max(0.0, min(dog, cap))


def blend_deltas(
    fav_delta: Optional[float],
    dog_delta: Optional[float],
    category: str,
    *,
    weights: Optional[Mapping[str, Mapping[str, float]]] = None,
) -> Dict[str, Any]:
    """Веса фаворит/аутсайдер. Усиливающие сдвиги складываются, разнонаправленные гасятся весами.

    delta > 0 — силу этой стороны надо поднять (мы занижали её победу).
    """
    table = weights or WEIGHTS
    spec = table.get(category) or table["equal"]
    wf = float(spec["favorite"])
    wd = _capped_weight(spec)
    if fav_delta is None and dog_delta is None:
        return {"delta": None, "relation": "none", "favoriteWeight": wf, "underdogWeight": wd}
    a = 0.0 if fav_delta is None else float(fav_delta)
    b = 0.0 if dog_delta is None else float(dog_delta)
    if fav_delta is not None and dog_delta is not None and a * b < 0:
        relation = "canceling"
    elif fav_delta is not None and dog_delta is not None and a * b > 0:
        relation = "reinforcing"
    else:
        relation = "single"
    return {
        "delta": wf * a + wd * b,
        "relation": relation,
        "favoriteWeight": wf,
        "underdogWeight": wd,
    }


def side_block(events: Sequence[Mapping[str, Any]], team_id: int, threshold_pp: float = THRESHOLD_PP) -> Dict[str, Any]:
    timeline = team_timeline(events, team_id)
    series = active_series(timeline, threshold_pp)
    bounds = range_bounds(timeline)
    ids = set(series["matchIds"])
    range_ids = set(bounds["matchIds"]) if bounds else set()
    matches = []
    for ev in timeline:
        matches.append(
            {
                "matchId": ev.get("matchId"),
                "date": ev.get("date"),
                "role": ev.get("role"),
                "opponent": ev.get("opponent"),
                "homeTeam": ev.get("homeTeam"),
                "awayTeam": ev.get("awayTeam"),
                "status": ev.get("status"),
                "ourOdds": ev.get("ourOdds"),
                "marketOdds": ev.get("marketOdds"),
                "devPp": ev.get("devPp"),
                "inSeries": int(ev.get("matchId") or 0) in ids,
                "replayOk": bool(ev.get("replayOk")),
                "inRangeSeries": int(ev.get("matchId") or 0) in range_ids,
            }
        )
    return {
        "teamId": int(team_id),
        "signal": bool(series["active"]),
        "direction": series["direction"],
        "length": series["length"],
        "stoppedBy": series["stoppedBy"],
        "adjustment": bounds,
        "matches": matches,
    }


def fresh_block(events: Sequence[Mapping[str, Any]], home_id: int, away_id: int) -> Dict[str, Any]:
    home = side_block(events, home_id)
    away = side_block(events, away_id)
    ready = home.get("adjustment") is not None or away.get("adjustment") is not None
    return {
        "thresholdPp": THRESHOLD_PP,
        "clearFavoriteMaxOdds": CLEAR_FAVORITE_MAX_ODDS,
        "weights": WEIGHTS,
        "strengthKnob": "rating += δ, attack += δ, defense -= δ",
        # Кэфы считает линия на копии текущей модели. Сервер отдаёт только границы δ.
        "rangeAvailable": False,
        "range": None,
        "rangeReady": ready,
        "rangeReason": RANGE_REASON_READY if ready else RANGE_REASON_WAIT,
        "canShiftStrengthInCalculator": True,
        "canReproduceHistory": ready,
        "adjustments": {"home": home.get("adjustment"), "away": away.get("adjustment")},
        "home": home,
        "away": away,
    }
