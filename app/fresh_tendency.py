"""БТ-5 «Свежая тенденция»: серия отклонений нашей победы от closing.

Диапазон кэфа здесь не строится: в ideal_predictions нет снимка рейтинга,
с которым сохранённый прогноз можно повторить. Сигнал и история — да.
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

REPLAY_REASON = (
    "Диапазон не построен: сохранённый прогноз хранит вероятности и флаги "
    "(маржа, дерби, нейтраль, ротация), но не силы команд, H и калибровку. "
    "Подобрать поправку силы «как в том расчёте» нельзя. На линии остаётся базовый кэф."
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
    ids = set(series["matchIds"])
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
            }
        )
    return {
        "teamId": int(team_id),
        "signal": bool(series["active"]),
        "direction": series["direction"],
        "length": series["length"],
        "stoppedBy": series["stoppedBy"],
        "matches": matches,
    }


def fresh_block(events: Sequence[Mapping[str, Any]], home_id: int, away_id: int) -> Dict[str, Any]:
    return {
        "thresholdPp": THRESHOLD_PP,
        "clearFavoriteMaxOdds": CLEAR_FAVORITE_MAX_ODDS,
        "weights": WEIGHTS,
        "rangeAvailable": False,
        "range": None,
        "rangeReason": REPLAY_REASON,
        "canShiftStrengthInCalculator": True,
        "canReproduceHistory": False,
        "home": side_block(events, home_id),
        "away": side_block(events, away_id),
    }
