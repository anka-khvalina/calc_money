"""БТ-5 «Свежая тенденция»: серия отклонений и диапазон кэфа.

Сигнал — по финальной сохранённой вероятности победы vs closing (без маржи);
snapshot/replayOk сигнал не гейтят. Диапазон: сначала δ из воспроизводимых
снимков (BT-5 веса); если таких <2 — fallback min/max (closing−our) Δп.п.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

# Заморожено до валидации. Примеры из постановки — сценарии тестов, не эти числа.
THRESHOLD_PP = 1.0
CLEAR_FAVORITE_MAX_ODDS = 1.50
WEIGHTS: Dict[str, Dict[str, float]] = {
    "equal": {"favorite": 0.50, "underdog": 0.50, "underdog_cap": 1.0},
    "moderate": {"favorite": 0.70, "underdog": 0.30, "underdog_cap": 0.35},
    "clear": {"favorite": 1.00, "underdog": 0.00, "underdog_cap": 0.0},
}

REPLAY_TOL = 1e-3
RANGE_METHOD_STRENGTH = "strength"
RANGE_METHOD_DEVIATION = "deviation"
RANGE_LABEL_DEVIATION = "По отклонениям серии"
RANGE_REASON_WAIT = (
    "На линии только базовый кэф: нет серии отклонения (≥2 матча с |Δ|>1 п.п.). "
    "Дыры без closing/идеала серию не рвут. Снимок/replayOk сигнал не гейтят."
)
RANGE_REASON_STRENGTH = (
    "Границы силы серии есть. Кэф на линии — min/max сценариев тем же калькулятором "
    "и той же маржой, что база."
)
RANGE_REASON_DEVIATION = (
    "Меньше двух воспроизводимых снимков — диапазон по min/max (closing−our) Δ п.п. "
    "серии, к базовой вероятности победы команды, та же маржа. "
    f"Метка: «{RANGE_LABEL_DEVIATION}»."
)
RANGE_REASON_READY = RANGE_REASON_STRENGTH

_MISSING_NOTE = {
    "missing_closing": "Нет closing",
    "missing_ideal": "Нет сохранённого прогноза",
    "missing_our": "Нет сохранённого прогноза",
}

STATUS_LABEL = {
    "missing_closing": "Нет closing",
    "missing_ideal": "Нет сохранённого прогноза",
    "missing_our": "Нет сохранённого прогноза",
}
STATUS_SNAPSHOT_FAILED = "Снимок не прошёл проверку"


def win_dev_pp(p_o: Sequence[float], p_m: Sequence[float], *, role: str) -> float:
    """Наша вероятность победы команды минус closing, в п.п. Без маржи."""
    idx = 0 if role == "home" else 2
    return (float(p_o[idx]) - float(p_m[idx])) * 100.0


def _is_missing_event(status: str, dev: Any) -> bool:
    return status != "ok" or dev is None


def _ru_locative_matches(n: int) -> str:
    """в N матче / матчах (упрощённо: 1 → матче, иначе матчах)."""
    return "матче" if abs(int(n)) == 1 else "матчах"


def _ru_dative_matches(n: int) -> str:
    """По N матчу / матчам."""
    return "матчу" if abs(int(n)) == 1 else "матчам"


def status_label(status: str, *, replay_ok: Optional[bool] = None) -> Optional[str]:
    """Человекочитаемый статус для UI вместо tech-кодов и прочерков."""
    key = str(status or "")
    if key in STATUS_LABEL:
        return STATUS_LABEL[key]
    # replay_ok=False: no UI label («Снимок не прошёл проверку» removed — Anna).
    return None


def _skip_notes(skipped: Sequence[Mapping[str, Any]]) -> List[str]:
    """Сводка пропусков: «По 1 матчу: Нет closing.»"""
    if not skipped:
        return []
    counts: Dict[str, int] = {}
    for ev in skipped:
        key = str(ev.get("status") or "missing")
        counts[key] = counts.get(key, 0) + 1
    notes: List[str] = []
    for status, n in counts.items():
        label = _MISSING_NOTE.get(status, status.replace("_", " "))
        notes.append(f"По {n} {_ru_dative_matches(n)}: {label}.")
    return notes


def _win_odds_value(odds: Any, role: str) -> Optional[float]:
    """Кэф на победу этой команды: дом → П1, гости → П2."""
    if not isinstance(odds, Mapping):
        return None
    key = "away" if role == "away" else "home"
    try:
        n = float(odds.get(key))
    except (TypeError, ValueError):
        return None
    return n if n == n else None


def signal_summary_text(
    *,
    active: bool,
    direction: int,
    length: int,
    skipped: Sequence[Mapping[str, Any]],
) -> str:
    """Текст сигнала для UI: рынок vs мы + заметки о дырах."""
    if not active:
        return "серии нет"
    # Δ < 0 → closing выше наших шансов → рынок оценил выше нас
    market = "выше нас" if direction < 0 else "ниже нас"
    text = (
        f"Рынок оценил шансы команды {market} в {length} "
        f"{_ru_locative_matches(length)}."
    )
    notes = _skip_notes(skipped)
    if notes:
        text = text + " " + " ".join(notes)
    return text


def ou_signal_summary_text(
    *,
    active: bool,
    direction: int,
    length: int,
    skipped: Sequence[Mapping[str, Any]],
) -> str:
    """Текст сигнала Total (OU): рынок vs мы по Over + заметки о дырах."""
    if not active:
        return "серии нет"
    market = "выше нас" if direction < 0 else "ниже нас"
    text = (
        f"Рынок оценил Over {market} в {length} "
        f"{_ru_locative_matches(length)}."
    )
    notes = _skip_notes(skipped)
    if notes:
        text = text + " " + " ".join(notes)
    return text


def active_series(
    events: Sequence[Mapping[str, Any]],
    threshold_pp: float = THRESHOLD_PP,
    *,
    summary_fn=None,
) -> Dict[str, Any]:
    """Хвост календаря с конца (newest → older).

    Матч без closing/идеала пропускается и отмечается — серию не рвёт.
    Обрыв только у матча с данными: |Δ| ≤ порога или смена знака.
    Сигнал при ≥2 матчах с данными, одном знаке и |Δ| строго > порога.
    """
    summarize = summary_fn or signal_summary_text
    picked: List[Mapping[str, Any]] = []
    skipped: List[Mapping[str, Any]] = []
    direction = 0
    stopped_by = None
    for ev in reversed(list(events)):
        status = str(ev.get("status") or "")
        dev = ev.get("devPp")
        if _is_missing_event(status, dev):
            skipped.append(ev)
            continue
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
    # Пропуски после обрыва не входят в заметку активной серии — только до break.
    return {
        "active": active,
        "direction": direction if active else 0,
        "length": len(picked) if active else 0,
        "matchIds": [int(ev["matchId"]) for ev in picked] if active else [],
        "stoppedBy": stopped_by,
        "skipped": [
            {"matchId": ev.get("matchId"), "status": str(ev.get("status") or "missing")}
            for ev in skipped
        ],
        "signalSummary": summarize(
            active=active,
            direction=direction if active else 0,
            length=len(picked) if active else 0,
            skipped=skipped if active else [],
        ),
    }


def range_series(
    events: Sequence[Mapping[str, Any]],
    threshold_pp: float = THRESHOLD_PP,
    *,
    signal: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Силовые матчи = подтверждённая серия сигнала, у которых replayOk.

    Без снимка / ручная правка: матч остаётся в сигнале, из strength-fork выпадает
    (не обрывает хвост). Нужно ≥2 воспроизводимых для primary-диапазона.
    """
    series = signal if signal is not None else active_series(events, threshold_pp)
    if not series.get("active"):
        return {
            "active": False,
            "direction": 0,
            "length": 0,
            "matchIds": [],
            "stoppedBy": series.get("stoppedBy"),
            "skipped": list(series.get("skipped") or []),
            "skippedStrength": [],
        }
    wanted = set(int(x) for x in (series.get("matchIds") or []))
    by_id = {int(ev.get("matchId") or 0): ev for ev in events}
    picked: List[int] = []
    skipped_strength: List[Dict[str, Any]] = []
    for mid in series.get("matchIds") or []:
        mid_i = int(mid)
        ev = by_id.get(mid_i)
        if ev is not None and ev.get("replayOk"):
            picked.append(mid_i)
        else:
            skipped_strength.append({"matchId": mid_i, "status": "no_reproducible_snapshot"})
    active = len(picked) >= 2
    return {
        "active": active,
        "direction": int(series.get("direction") or 0) if active else 0,
        "length": len(picked) if active else 0,
        "matchIds": picked if active else [],
        "stoppedBy": None if active else "need_two_snapshots",
        "skipped": list(series.get("skipped") or []),
        "skippedStrength": skipped_strength,
        "_signalMatchIds": list(wanted),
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


def odds_from_prob(p: float, margin: float = 0.0) -> Optional[float]:
    """Кэф из вероятности с той же маржой, что база: 1/(p·(1+m))."""
    try:
        prob = float(p)
        mg = float(margin or 0.0)
    except (TypeError, ValueError):
        return None
    if not (prob > 0) or prob != prob:
        return None
    if mg > 0:
        return 1.0 / (prob * (1.0 + mg))
    return 1.0 / prob


def apply_deviation_pp(base_p: float, lo_pp: float, hi_pp: float) -> tuple:
    """Базовая вероятность победы + (closing−our) Δп.п. → (p_lo, p_hi)."""
    return float(base_p) + float(lo_pp) / 100.0, float(base_p) + float(hi_pp) / 100.0


def deviation_range_bounds(
    timeline: Sequence[Mapping[str, Any]],
    signal_match_ids: Sequence[int],
) -> Optional[Dict[str, Any]]:
    """Fallback: min/max (closing−our) Δп.п. по матчам подтверждённой серии сигнала."""
    wanted = set(int(x) for x in signal_match_ids)
    if len(wanted) < 2:
        return None
    deltas: List[float] = []
    ids: List[int] = []
    for ev in timeline:
        mid = int(ev.get("matchId") or 0)
        if mid not in wanted:
            continue
        if str(ev.get("status") or "") != "ok":
            continue
        dev = ev.get("devPp")
        if dev is None:
            continue
        # win_dev_pp = (our − closing)·100 → closing−our = −dev
        deltas.append(-float(dev))
        ids.append(mid)
    if len(deltas) < 2:
        return None
    return {
        "method": RANGE_METHOD_DEVIATION,
        "label": RANGE_LABEL_DEVIATION,
        "lo": min(deltas),
        "hi": max(deltas),
        "deltas": deltas,
        "matchIds": ids,
    }


def range_bounds(
    timeline: Sequence[Mapping[str, Any]],
    *,
    signal: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """min/max δ по воспроизводимым матчам серии. None, пока таких меньше двух."""
    series = range_series(timeline, signal=signal)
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
        "method": RANGE_METHOD_STRENGTH,
        "label": None,
        "lo": min(deltas),
        "hi": max(deltas),
        "deltas": deltas,
        "matchIds": series["matchIds"],
    }


def side_adjustment(
    timeline: Sequence[Mapping[str, Any]],
    signal: Mapping[str, Any],
) -> Optional[Dict[str, Any]]:
    """Primary strength δ; иначе fallback по отклонениям серии."""
    strength = range_bounds(timeline, signal=signal)
    if strength is not None:
        return strength
    if not signal.get("active"):
        return None
    return deviation_range_bounds(timeline, signal.get("matchIds") or [])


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


def _range_reason(home_adj: Any, away_adj: Any) -> str:
    methods = {
        (home_adj or {}).get("method") if isinstance(home_adj, Mapping) else None,
        (away_adj or {}).get("method") if isinstance(away_adj, Mapping) else None,
    }
    methods.discard(None)
    if not methods:
        return RANGE_REASON_WAIT
    if RANGE_METHOD_STRENGTH in methods and RANGE_METHOD_DEVIATION not in methods:
        return RANGE_REASON_STRENGTH
    if RANGE_METHOD_DEVIATION in methods and RANGE_METHOD_STRENGTH not in methods:
        return RANGE_REASON_DEVIATION
    return RANGE_REASON_STRENGTH + " " + RANGE_REASON_DEVIATION


SEASON_BIAS_SHARE = 0.80
HISTORY_BOTH = "both_directions"
HISTORY_BIAS = "season_bias"
HISTORY_INTERRUPT = "interrupted_series"
HISTORY_BOTH_TEXT = (
    "У команды были серии в разные стороны. Подробнее — «Показать матчи»."
)


def _fmt_pp(value: float) -> str:
    """2.69 → «2,69» (русский десятичный)."""
    return f"{abs(float(value)):.2f}".replace(".", ",")


def _market_vs_us(direction: int) -> str:
    return "выше нас" if direction < 0 else "ниже нас"


def _match_brief(ev: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "matchId": ev.get("matchId"),
        "date": ev.get("date"),
        "opponent": ev.get("opponent"),
        "role": ev.get("role"),
        "devPp": ev.get("devPp"),
        "status": str(ev.get("status") or ""),
    }


def season_confirmed_series(
    timeline: Sequence[Mapping[str, Any]],
    threshold_pp: float = THRESHOLD_PP,
) -> List[Dict[str, Any]]:
    """Все подтверждённые серии сезона (≥2, |Δ|>порога, один знак), oldest→newest в списке.

    Дыры пропускаются. |Δ|≤порога или смена знака закрывают текущую серию;
    матч-обрыв — breaker. Активный хвост (доходит до конца календаря) — без breaker.
    """
    runs: List[Dict[str, Any]] = []
    current: List[Mapping[str, Any]] = []
    direction = 0

    def _close(breaker: Optional[Mapping[str, Any]], reason: Optional[str]) -> None:
        nonlocal current, direction
        if len(current) >= 2:
            runs.append(
                {
                    "direction": direction,
                    "length": len(current),
                    "matchIds": [int(ev["matchId"]) for ev in current],
                    "matches": [_match_brief(ev) for ev in current],
                    "breaker": _match_brief(breaker) if breaker is not None else None,
                    "breakReason": reason,
                    "activeTail": breaker is None,
                }
            )
        current = []
        direction = 0

    for ev in timeline:  # oldest → newest
        status = str(ev.get("status") or "")
        dev = ev.get("devPp")
        if _is_missing_event(status, dev):
            continue
        dev_f = float(dev)
        if abs(dev_f) <= threshold_pp:
            _close(ev, "within_tolerance")
            continue
        sign = 1 if dev_f > 0 else -1
        if direction == 0:
            direction = sign
            current = [ev]
        elif sign == direction:
            current.append(ev)
        else:
            _close(ev, "direction_flip")
            direction = sign
            current = [ev]
    _close(None, None)
    return runs


def history_explanation(
    timeline: Sequence[Mapping[str, Any]],
    *,
    team_name: str,
    signal: Mapping[str, Any],
    threshold_pp: float = THRESHOLD_PP,
) -> Optional[Dict[str, Any]]:
    """Пояснения к истории тенденций — приоритет: обе стороны → сезонная доля → обрыв."""
    runs = season_confirmed_series(timeline, threshold_pp)
    dirs = {int(r["direction"]) for r in runs}
    # newest → older для деталей
    runs_newest_first = list(reversed(runs))

    if 1 in dirs and -1 in dirs:
        return {
            "kind": HISTORY_BOTH,
            "text": HISTORY_BOTH_TEXT,
            "series": runs_newest_first,
            "teamName": team_name,
        }

    data_rows = [
        ev
        for ev in timeline
        if str(ev.get("status") or "") == "ok" and ev.get("devPp") is not None
    ]
    missing_n = sum(
        1
        for ev in timeline
        if _is_missing_event(str(ev.get("status") or ""), ev.get("devPp"))
    )
    n_data = len(data_rows)
    if n_data > 0:
        pos = sum(1 for ev in data_rows if float(ev["devPp"]) > threshold_pp)
        neg = sum(1 for ev in data_rows if float(ev["devPp"]) < -threshold_pp)
        # |Δ|≤порога входят в знаменатель, в числитель — нет
        best_n, best_dir = (pos, 1) if pos >= neg else (neg, -1)
        if best_n / n_data > SEASON_BIAS_SHARE:
            market = _market_vs_us(best_dir)
            text = (
                f"В {best_n} из {n_data} матчей с данными рынок оценивал шансы команды "
                f"{market} более чем на 1 п.п."
            )
            miss_notes = _missing_count_notes(timeline)
            if miss_notes:
                text = text + " " + " ".join(miss_notes)
            return {
                "kind": HISTORY_BIAS,
                "text": text,
                "direction": best_dir,
                "count": best_n,
                "withData": n_data,
                "missing": missing_n,
                "series": [],
                "teamName": team_name,
            }

    # Обрыв: нет активного сигнала, но была серия ≥2, закрытая более новым матчем
    if not signal.get("active"):
        interrupted = next((r for r in runs_newest_first if r.get("breaker")), None)
        if interrupted is not None:
            br = interrupted["breaker"] or {}
            opp = str(br.get("opponent") or "соперника")
            n = int(interrupted["length"])
            dev = br.get("devPp")
            try:
                dev_f = float(dev)
            except (TypeError, ValueError):
                dev_f = 0.0
            br_dir = -1 if dev_f < 0 else (1 if dev_f > 0 else 0)
            market = _market_vs_us(br_dir) if br_dir else "иначе"
            pp = _fmt_pp(dev_f)
            text = (
                f"{team_name} · Серия из {n} матчей прервалась против {opp}. "
                f"В этом матче рынок оценил шансы {team_name} {market} на {pp} п.п."
            )
            return {
                "kind": HISTORY_INTERRUPT,
                "text": text,
                "series": [interrupted],
                "breaker": br,
                "teamName": team_name,
            }
    return None


def _missing_count_notes(timeline: Sequence[Mapping[str, Any]]) -> List[str]:
    skipped = []
    for ev in timeline:
        st = str(ev.get("status") or "")
        if _is_missing_event(st, ev.get("devPp")):
            skipped.append({"status": st or "missing"})
    return _skip_notes(skipped)


def side_block(events: Sequence[Mapping[str, Any]], team_id: int, threshold_pp: float = THRESHOLD_PP) -> Dict[str, Any]:
    timeline = team_timeline(events, team_id)
    series = active_series(timeline, threshold_pp)
    # Кэфы / fork только при активной серии (≥2)
    bounds = side_adjustment(timeline, series) if series.get("active") else None
    ids = set(series["matchIds"])
    range_ids = set(bounds["matchIds"]) if bounds else set()
    tid = int(team_id)
    team_name = None
    for ev in timeline:
        if int(ev.get("homeTeamId") or 0) == tid:
            team_name = ev.get("homeTeam")
            break
        if int(ev.get("awayTeamId") or 0) == tid:
            team_name = ev.get("awayTeam")
            break
    team_name = str(team_name or tid)
    hist = history_explanation(
        timeline, team_name=team_name, signal=series, threshold_pp=threshold_pp
    )
    matches = []
    for ev in timeline:
        role = str(ev.get("role") or "")
        st = str(ev.get("status") or "")
        replay_ok = bool(ev.get("replayOk")) if "replayOk" in ev else None
        our_win = _win_odds_value(ev.get("ourOdds"), role)
        mkt_win = _win_odds_value(ev.get("marketOdds"), role)
        label = status_label(st, replay_ok=replay_ok if st == "ok" else None)
        matches.append(
            {
                "matchId": ev.get("matchId"),
                "date": ev.get("date"),
                "role": role,
                "opponent": ev.get("opponent"),
                "homeTeam": ev.get("homeTeam"),
                "awayTeam": ev.get("awayTeam"),
                "status": st,
                "statusLabel": label,
                "ourOdds": ev.get("ourOdds"),
                "marketOdds": ev.get("marketOdds"),
                "ourWinOdds": our_win,
                "marketWinOdds": mkt_win,
                "devPp": ev.get("devPp"),
                "inSeries": int(ev.get("matchId") or 0) in ids,
                "replayOk": bool(ev.get("replayOk")),
                "inRangeSeries": int(ev.get("matchId") or 0) in range_ids,
                "hasWinOdds": our_win is not None and mkt_win is not None and ev.get("devPp") is not None,
            }
        )
    # conclusion: длина серии + рынок vs модель; иначе «серии нет».
    conclusion = series.get("signalSummary") or "серии нет"
    method = (bounds or {}).get("method") if bounds else None
    method_label = (bounds or {}).get("label") if bounds else None
    return {
        "teamId": tid,
        "teamName": team_name,
        "signal": bool(series["active"]),
        "direction": series["direction"],
        "length": series["length"],
        "stoppedBy": series["stoppedBy"],
        "skipped": series.get("skipped") or [],
        "signalSummary": series.get("signalSummary") or "серии нет",
        "conclusion": conclusion,
        "adjustment": bounds,
        "rangeMethod": method,
        "rangeMethodLabel": method_label,
        "historyNote": hist,
        "matches": matches,
    }


def fresh_block(events: Sequence[Mapping[str, Any]], home_id: int, away_id: int) -> Dict[str, Any]:
    home = side_block(events, home_id)
    away = side_block(events, away_id)
    h_adj = home.get("adjustment")
    a_adj = away.get("adjustment")
    # Только активная серия + посчитанный fork
    ready = (
        (home.get("signal") and h_adj is not None)
        or (away.get("signal") and a_adj is not None)
    )
    can_reproduce = (
        (isinstance(h_adj, Mapping) and h_adj.get("method") == RANGE_METHOD_STRENGTH)
        or (isinstance(a_adj, Mapping) and a_adj.get("method") == RANGE_METHOD_STRENGTH)
    )
    history_notes = []
    for side in (home, away):
        note = side.get("historyNote")
        if note:
            history_notes.append(note)
    return {
        "thresholdPp": THRESHOLD_PP,
        "clearFavoriteMaxOdds": CLEAR_FAVORITE_MAX_ODDS,
        "weights": WEIGHTS,
        "strengthKnob": "rating += δ, attack += δ, defense -= δ",
        # Кэфы считает линия (сила на копии / fallback Δ). Сервер отдаёт границы.
        "rangeAvailable": False,
        "range": None,
        "rangeReady": ready,
        "rangeReason": _range_reason(h_adj, a_adj) if ready else RANGE_REASON_WAIT,
        "canShiftStrengthInCalculator": True,
        "canReproduceHistory": can_reproduce,
        "adjustments": {
            "home": h_adj if home.get("signal") else None,
            "away": a_adj if away.get("signal") else None,
        },
        "historyNotes": history_notes,
        "home": home,
        "away": away,
    }


# --- Total (OU) calendar fresh tendency (parallel to 1X2, no role/|Δr| filters) ---

RANGE_REASON_WAIT_OU = (
    "На линии только базовый кэф Total: нет серии отклонения (≥2 матча с |Δ|>1 п.п. по Over). "
    "Дыры без closing/идеала тотала серию не рвут. Фильтры роли/|Δr| не применяются."
)
RANGE_REASON_DEVIATION_OU = (
    "Диапазон Total по min/max (closing−our) Δ п.п. серии Over, к базовым P(Over)/P(Under), "
    f"та же маржа. Метка: «{RANGE_LABEL_DEVIATION}»."
)


def ou_dev_pp(p_our_over: float, p_mkt_over: float) -> float:
    """Наша P(Over) минус closing P(Over), в п.п. Без маржи."""
    return (float(p_our_over) - float(p_mkt_over)) * 100.0


def team_timeline_ou(events: Sequence[Mapping[str, Any]], team_id: int) -> List[Dict[str, Any]]:
    """Лента клуба для Total: дом+гости одним календарём; Δ по Over."""
    tid = int(team_id)
    out: List[Dict[str, Any]] = []
    for ev in events:
        hid = int(ev["homeTeamId"])
        aid = int(ev["awayTeamId"])
        if hid != tid and aid != tid:
            continue
        role = "home" if hid == tid else "away"
        item = dict(ev)
        item["role"] = role
        item["opponent"] = ev.get("awayTeam") if role == "home" else ev.get("homeTeam")
        ou_status = str(ev.get("ouStatus") or "")
        if not ou_status:
            if ev.get("ouPO") and ev.get("ouPM"):
                ou_status = "ok"
            else:
                ou_status = "missing_our"
        item["status"] = ou_status
        item["ourOdds"] = ev.get("ourOuOdds")
        item["marketOdds"] = ev.get("marketOuOdds")
        item["ourTotalLine"] = ev.get("ourTotalLine")
        item["marketTotalLine"] = ev.get("marketTotalLine")
        if ou_status == "ok" and ev.get("ouPO") and ev.get("ouPM"):
            item["devPp"] = round(ou_dev_pp(ev["ouPO"][0], ev["ouPM"][0]), 2)
            item["pO"] = list(ev["ouPO"])
            item["pM"] = list(ev["ouPM"])
        else:
            item["devPp"] = None
        # Snapshots are 1X2 strength curves — not used for Total fork.
        item["replayOk"] = False
        item.pop("snapshot", None)
        out.append(item)
    out.sort(key=lambda r: (str(r.get("date") or ""), int(r.get("matchId") or 0)))
    return out


def _ou_odds_value(odds: Any, side: str) -> Optional[float]:
    if not isinstance(odds, Mapping):
        return None
    key = "under" if side == "under" else "over"
    try:
        n = float(odds.get(key))
    except (TypeError, ValueError):
        return None
    return n if n == n else None


def side_block_ou(
    events: Sequence[Mapping[str, Any]],
    team_id: int,
    threshold_pp: float = THRESHOLD_PP,
) -> Dict[str, Any]:
    """Календарная серия Total для одной команды (Δ = our−closing по Over)."""
    timeline = team_timeline_ou(events, team_id)
    series = active_series(timeline, threshold_pp, summary_fn=ou_signal_summary_text)
    # Total: только deviation-fallback (нет OU strength-curve в снимке).
    bounds = None
    if series.get("active"):
        bounds = deviation_range_bounds(timeline, series.get("matchIds") or [])
    ids = set(series["matchIds"])
    range_ids = set(bounds["matchIds"]) if bounds else set()
    tid = int(team_id)
    team_name = None
    for ev in timeline:
        if int(ev.get("homeTeamId") or 0) == tid:
            team_name = ev.get("homeTeam")
            break
        if int(ev.get("awayTeamId") or 0) == tid:
            team_name = ev.get("awayTeam")
            break
    team_name = str(team_name or tid)
    hist = history_explanation(
        timeline, team_name=team_name, signal=series, threshold_pp=threshold_pp
    )
    if hist and hist.get("kind") == HISTORY_BIAS:
        # Rewrite season-bias text for Over (history_explanation is 1X2-worded).
        market = _market_vs_us(int(hist.get("direction") or 0))
        text = (
            f"В {hist.get('count')} из {hist.get('withData')} матчах с данными рынок оценивал Over "
            f"{market} более чем на 1 п.п."
        )
        miss_notes = _missing_count_notes(timeline)
        if miss_notes:
            text = text + " " + " ".join(miss_notes)
        hist = dict(hist)
        hist["text"] = text
    elif hist and hist.get("kind") == HISTORY_INTERRUPT:
        br = hist.get("breaker") or {}
        opp = str(br.get("opponent") or "соперника")
        interrupted = (hist.get("series") or [{}])[0] or {}
        n = int(interrupted.get("length") or 0)
        try:
            dev_f = float(br.get("devPp"))
        except (TypeError, ValueError):
            dev_f = 0.0
        br_dir = -1 if dev_f < 0 else (1 if dev_f > 0 else 0)
        market = _market_vs_us(br_dir) if br_dir else "иначе"
        pp = _fmt_pp(dev_f)
        hist = dict(hist)
        hist["text"] = (
            f"{team_name} · Серия Total из {n} матчей прервалась против {opp}. "
            f"В этом матче рынок оценил Over {market} на {pp} п.п."
        )
    matches = []
    for ev in timeline:
        role = str(ev.get("role") or "")
        st = str(ev.get("status") or "")
        our_over = _ou_odds_value(ev.get("ourOdds"), "over")
        mkt_over = _ou_odds_value(ev.get("marketOdds"), "over")
        label = status_label(st)
        matches.append(
            {
                "matchId": ev.get("matchId"),
                "date": ev.get("date"),
                "role": role,
                "opponent": ev.get("opponent"),
                "homeTeam": ev.get("homeTeam"),
                "awayTeam": ev.get("awayTeam"),
                "status": st,
                "statusLabel": label,
                "ourOdds": ev.get("ourOdds"),
                "marketOdds": ev.get("marketOdds"),
                "ourOverOdds": our_over,
                "marketOverOdds": mkt_over,
                "ourTotalLine": ev.get("ourTotalLine"),
                "marketTotalLine": ev.get("marketTotalLine"),
                "devPp": ev.get("devPp"),
                "inSeries": int(ev.get("matchId") or 0) in ids,
                "replayOk": False,
                "inRangeSeries": int(ev.get("matchId") or 0) in range_ids,
                "hasOuOdds": (
                    our_over is not None
                    and mkt_over is not None
                    and ev.get("devPp") is not None
                ),
            }
        )
    conclusion = series.get("signalSummary") or "серии нет"
    method = (bounds or {}).get("method") if bounds else None
    method_label = (bounds or {}).get("label") if bounds else None
    return {
        "teamId": tid,
        "teamName": team_name,
        "signal": bool(series["active"]),
        "direction": series["direction"],
        "length": series["length"],
        "stoppedBy": series["stoppedBy"],
        "skipped": series.get("skipped") or [],
        "signalSummary": series.get("signalSummary") or "серии нет",
        "conclusion": conclusion,
        "adjustment": bounds,
        "rangeMethod": method,
        "rangeMethodLabel": method_label,
        "historyNote": hist,
        "matches": matches,
    }


def _merge_ou_deviation(
    home: Mapping[str, Any],
    away: Mapping[str, Any],
    home_tl: Sequence[Mapping[str, Any]],
    away_tl: Sequence[Mapping[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Объединить матчи активных серий home/away → один Over deviation band."""
    wanted: set = set()
    for side in (home, away):
        if not side.get("signal"):
            continue
        adj = side.get("adjustment")
        if isinstance(adj, Mapping) and adj.get("matchIds"):
            wanted.update(int(x) for x in adj["matchIds"])
            continue
        for m in side.get("matches") or []:
            if m.get("inSeries"):
                wanted.add(int(m.get("matchId") or 0))
    wanted.discard(0)
    if len(wanted) < 2:
        return None
    by_id: Dict[int, Mapping[str, Any]] = {}
    for ev in list(home_tl) + list(away_tl):
        mid = int(ev.get("matchId") or 0)
        if mid:
            by_id[mid] = ev
    timeline = list(by_id.values())
    return deviation_range_bounds(timeline, list(wanted))


def fresh_total_block(
    events: Sequence[Mapping[str, Any]],
    home_id: int,
    away_id: int,
) -> Dict[str, Any]:
    """БТ-5 свежая тенденция для Total (OU): календарные серии по Over, без роли/|Δr|.

    Δ = our P(Over) − closing P(Over) в п.п. (без маржи). Under — дополнение:
    клиент зеркалит Δ при отрисовке диапазона Under. Линия тотала у исторических
    матчей может отличаться от текущей — фильтр равенства линии не применяется
    (параллель календарному 1X2 без «линии»).
    """
    home_tl = team_timeline_ou(events, home_id)
    away_tl = team_timeline_ou(events, away_id)
    home = side_block_ou(events, home_id)
    away = side_block_ou(events, away_id)
    combined = _merge_ou_deviation(home, away, home_tl, away_tl)
    ready = combined is not None
    history_notes = []
    for side in (home, away):
        note = side.get("historyNote")
        if note:
            history_notes.append(note)
    return {
        "market": "TOTAL",
        "trackedSide": "over",
        "thresholdPp": THRESHOLD_PP,
        "rangeAvailable": False,
        "range": None,
        "rangeReady": ready,
        "rangeReason": RANGE_REASON_DEVIATION_OU if ready else RANGE_REASON_WAIT_OU,
        "canShiftStrengthInCalculator": False,
        "canReproduceHistory": False,
        "adjustment": combined,
        "adjustments": {
            "home": home.get("adjustment") if home.get("signal") else None,
            "away": away.get("adjustment") if away.get("signal") else None,
            "over": combined,
        },
        "historyNotes": history_notes,
        "home": home,
        "away": away,
    }
