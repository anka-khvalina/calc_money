"""Ideal predictions: store/list/detail with match validations against Supabase."""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from supabase_teams import SupabaseError, _request

CLOSING_1X2 = ("home_odds", "draw_odds", "away_odds")
CLOSING_AH = ("closing_ah_home", "ah_home_odds", "ah_away_odds")
CLOSING_OU = ("closing_total_line", "over_odds", "under_odds")


class IdealPredictionError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _num(v: Any) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        n = float(v)
        return n if n == n else None  # NaN check
    except (TypeError, ValueError):
        return None


def has_closing_odds(m: Mapping[str, Any]) -> bool:
    """Played marker for this feature: any market closing odds present."""
    if all(_num(m.get(k)) and _num(m.get(k)) > 1 for k in CLOSING_1X2):
        return True
    if (
        m.get("closing_ah_home") is not None
        and _num(m.get("ah_home_odds"))
        and _num(m.get("ah_home_odds")) > 1
        and _num(m.get("ah_away_odds"))
        and _num(m.get("ah_away_odds")) > 1
    ):
        return True
    if (
        m.get("closing_total_line") is not None
        and _num(m.get("over_odds"))
        and _num(m.get("over_odds")) > 1
        and _num(m.get("under_odds"))
        and _num(m.get("under_odds")) > 1
    ):
        return True
    return False


def fetch_match(match_id: int) -> Dict[str, Any]:
    q = urllib.parse.urlencode(
        {
            "select": "*",
            "match_id": f"eq.{int(match_id)}",
            "limit": "1",
        }
    )
    rows = _request("GET", f"/v_matches_full?{q}")
    if not isinstance(rows, list) or not rows:
        raise IdealPredictionError(
            "MATCH_NOT_FOUND",
            "Будущая встреча этих команд не найдена в календаре.",
            404,
        )
    return dict(rows[0])


def current_season_for_league(league_id: str) -> Tuple[Optional[int], Optional[str]]:
    """Newest non-empty season for league by season_label desc."""
    lid = str(league_id).strip()
    q = urllib.parse.urlencode(
        {
            "select": "season_id,season_label,matches_count",
            "league_id": f"eq.{lid}",
            "order": "season_label.desc",
        }
    )
    rows = _request("GET", f"/v_season_summary?{q}")
    if not isinstance(rows, list):
        return None, None
    for row in rows:
        if not isinstance(row, dict):
            continue
        lab = str(row.get("season_label") or "")
        if "TEST" in lab.upper():
            continue
        cnt = int(row.get("matches_count") or 0)
        if cnt <= 0:
            continue
        try:
            return int(row["season_id"]), lab
        except (KeyError, TypeError, ValueError):
            continue
    # fallback: first row even if empty/test
    for row in rows:
        if isinstance(row, dict) and row.get("season_id") is not None:
            try:
                return int(row["season_id"]), str(row.get("season_label") or "")
            except (TypeError, ValueError):
                continue
    return None, None


def assert_saveable(match: Mapping[str, Any]) -> None:
    if has_closing_odds(match):
        season = match.get("season_label") or match.get("season_id") or ""
        raise IdealPredictionError(
            "MATCH_ALREADY_PLAYED",
            f"Упс, кажется, этот матч уже был сыгран в сезоне {season}.",
            409,
        )
    lid = str(match.get("league_id") or "")
    cur_id, cur_lab = current_season_for_league(lid)
    mid_season = match.get("season_id")
    try:
        mid_season_i = int(mid_season) if mid_season is not None else None
    except (TypeError, ValueError):
        mid_season_i = None
    if cur_id is not None and mid_season_i is not None and mid_season_i != cur_id:
        raise IdealPredictionError(
            "INVALID_SEASON",
            "Сохранение доступно только для матчей текущего сезона.",
            422,
        )


def get_ideal_by_match(match_id: int) -> Optional[Dict[str, Any]]:
    q = urllib.parse.urlencode(
        {
            "select": "*",
            "match_id": f"eq.{int(match_id)}",
            "limit": "1",
        }
    )
    try:
        rows = _request("GET", f"/ideal_predictions?{q}")
    except SupabaseError as e:
        if e.status == 404:
            return None
        raise
    if isinstance(rows, list) and rows:
        return dict(rows[0])
    return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _snapshot_column_missing(exc: SupabaseError) -> bool:
    blob = f"{exc} {getattr(exc, 'body', '') or ''}".lower()
    return "calculation_snapshot" in blob


def create_ideal(
    match_id: int,
    prediction_data: Mapping[str, Any],
    calculation_settings: Mapping[str, Any],
    calculation_snapshot: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    match = fetch_match(match_id)
    assert_saveable(match)
    existing = get_ideal_by_match(match_id)
    if existing:
        raise IdealPredictionError(
            "IDEAL_PREDICTION_ALREADY_EXISTS",
            "Для этого матча уже сохранен идеальный прогноз.",
            409,
        )
    now = _now_iso()
    payload = {
        "match_id": int(match_id),
        "league_id": str(match.get("league_id")),
        "league_name": str(match.get("league_name") or ""),
        "season_id": int(match["season_id"]),
        "season_label": str(match.get("season_label") or ""),
        "home_team_id": int(match["home_team_id"]),
        "away_team_id": int(match["away_team_id"]),
        "home_team": str(match.get("home_team") or ""),
        "away_team": str(match.get("away_team") or ""),
        "match_date": str(match.get("match_date") or "")[:10],
        "prediction_data": dict(prediction_data),
        "calculation_settings": dict(calculation_settings),
        "saved_at": now,
        "updated_at": now,
    }
    snapshot_stored = False
    if calculation_snapshot is not None:
        payload["calculation_snapshot"] = dict(calculation_snapshot)
    try:
        rows = _request("POST", "/ideal_predictions", body=payload)
        snapshot_stored = calculation_snapshot is not None
    except SupabaseError as e:
        if calculation_snapshot is not None and _snapshot_column_missing(e):
            payload.pop("calculation_snapshot", None)
            rows = _request("POST", "/ideal_predictions", body=payload)
            snapshot_stored = False
        elif e.status == 409 or (e.body and "uq_ideal_predictions_match" in str(e.body)):
            raise IdealPredictionError(
                "IDEAL_PREDICTION_ALREADY_EXISTS",
                "Для этого матча уже сохранен идеальный прогноз.",
                409,
            ) from e
        raise
    row = rows[0] if isinstance(rows, list) and rows else (rows if isinstance(rows, dict) else payload)
    return {
        "id": row.get("id"),
        "matchId": int(match_id),
        "status": "CREATED",
        "savedAt": row.get("saved_at") or now,
        "snapshotStored": snapshot_stored,
    }


def update_ideal(
    match_id: int,
    prediction_data: Mapping[str, Any],
    calculation_settings: Mapping[str, Any],
    calculation_snapshot: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    match = fetch_match(match_id)
    assert_saveable(match)
    existing = get_ideal_by_match(match_id)
    if not existing:
        raise IdealPredictionError(
            "IDEAL_PREDICTION_NOT_FOUND",
            "Сохраненный идеальный прогноз не найден.",
            404,
        )
    now = _now_iso()
    payload = {
        "prediction_data": dict(prediction_data),
        "calculation_settings": dict(calculation_settings),
        "saved_at": now,
        "updated_at": now,
        # refresh snapshot labels from live match
        "league_name": str(match.get("league_name") or existing.get("league_name") or ""),
        "home_team": str(match.get("home_team") or existing.get("home_team") or ""),
        "away_team": str(match.get("away_team") or existing.get("away_team") or ""),
        "match_date": str(match.get("match_date") or existing.get("match_date") or "")[:10],
        "season_label": str(match.get("season_label") or existing.get("season_label") or ""),
    }
    snapshot_stored = False
    if calculation_snapshot is not None:
        payload["calculation_snapshot"] = dict(calculation_snapshot)
    q = urllib.parse.urlencode({"match_id": f"eq.{int(match_id)}"})
    try:
        rows = _request("PATCH", f"/ideal_predictions?{q}", body=payload)
        snapshot_stored = calculation_snapshot is not None
    except SupabaseError as e:
        if calculation_snapshot is not None and _snapshot_column_missing(e):
            payload.pop("calculation_snapshot", None)
            rows = _request("PATCH", f"/ideal_predictions?{q}", body=payload)
            snapshot_stored = False
        else:
            raise
    row = rows[0] if isinstance(rows, list) and rows else {**existing, **payload}
    return {
        "id": row.get("id") or existing.get("id"),
        "matchId": int(match_id),
        "status": "UPDATED",
        "savedAt": row.get("saved_at") or now,
        "snapshotStored": snapshot_stored,
    }


def closing_markets_from_match(m: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    if not has_closing_odds(m):
        return None
    markets: List[Dict[str, Any]] = []
    if all(_num(m.get(k)) and _num(m.get(k)) > 1 for k in CLOSING_1X2):
        markets.append(
            {
                "market": "1X2",
                "line": None,
                "outcomes": [
                    {"outcome": "HOME", "odds": float(m["home_odds"])},
                    {"outcome": "DRAW", "odds": float(m["draw_odds"])},
                    {"outcome": "AWAY", "odds": float(m["away_odds"])},
                ],
            }
        )
    if (
        m.get("closing_ah_home") is not None
        and _num(m.get("ah_home_odds"))
        and _num(m.get("ah_home_odds")) > 1
        and _num(m.get("ah_away_odds"))
        and _num(m.get("ah_away_odds")) > 1
    ):
        markets.append(
            {
                "market": "ASIAN_HANDICAP",
                "line": float(m["closing_ah_home"]),
                "outcomes": [
                    {"outcome": "HOME", "odds": float(m["ah_home_odds"])},
                    {"outcome": "AWAY", "odds": float(m["ah_away_odds"])},
                ],
            }
        )
    if (
        m.get("closing_total_line") is not None
        and _num(m.get("over_odds"))
        and _num(m.get("over_odds")) > 1
        and _num(m.get("under_odds"))
        and _num(m.get("under_odds")) > 1
    ):
        markets.append(
            {
                "market": "TOTAL",
                "line": float(m["closing_total_line"]),
                "outcomes": [
                    {"outcome": "OVER", "odds": float(m["over_odds"])},
                    {"outcome": "UNDER", "odds": float(m["under_odds"])},
                ],
            }
        )
    return {"markets": markets} if markets else None


MSG_MISSING = "Сохраненный прогноз для этого матча не найден"
MSG_CORRUPT = (
    "С сохраненным прогнозом для этого матча случилась какая-то беда. "
    "Необходима ручная проверка"
)
MSG_PLAYED = "Матч уже сыгран"
MSG_FILTERS = "Выберите лигу, сезон и период, чтобы показать матчи и идеальные прогнозы"
MSG_NO_MATCHES = "Для выбранной лиги, сезона и периода календарные матчи не найдены"

PRED_STATE_SAVED = "SAVED"
PRED_STATE_MISSING = "MISSING"
PRED_STATE_CORRUPT = "CORRUPT"
PRED_STATE_ORDER = (PRED_STATE_SAVED, PRED_STATE_CORRUPT, PRED_STATE_MISSING)


def _date10(v: Optional[str]) -> str:
    return str(v or "").strip()[:10]


def is_prediction_data_ok(prediction_data: Any) -> bool:
    """True when saved snapshot has usable market odds (FT-14 inverse)."""
    if not isinstance(prediction_data, Mapping):
        return False
    markets = prediction_data.get("markets")
    if not isinstance(markets, list) or not markets:
        return False
    ok_markets = 0
    for m in markets:
        if not isinstance(m, Mapping):
            continue
        outcomes = m.get("outcomes")
        if not isinstance(outcomes, list) or not outcomes:
            continue
        odds_ok = 0
        for o in outcomes:
            if not isinstance(o, Mapping):
                continue
            n = _num(o.get("odds"))
            if n is not None and n > 1:
                odds_ok += 1
        if odds_ok >= 1:
            ok_markets += 1
    return ok_markets >= 1


def classify_prediction_state(ideal_row: Optional[Mapping[str, Any]]) -> str:
    if not ideal_row:
        return PRED_STATE_MISSING
    if is_prediction_data_ok(ideal_row.get("prediction_data")):
        return PRED_STATE_SAVED
    return PRED_STATE_CORRUPT


def _fmt_brief_odds(v: Any) -> str:
    n = _num(v)
    if n is None:
        return "—"
    # compact: 2.05 / 1.90 / 3.5
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    s = f"{n:.2f}".rstrip("0").rstrip(".")
    return s or "—"


def _outcome_odds_map(market: Mapping[str, Any]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    outcomes = market.get("outcomes")
    if not isinstance(outcomes, list):
        return out
    for o in outcomes:
        if not isinstance(o, Mapping):
            continue
        key = str(o.get("outcome") or "").upper()
        n = _num(o.get("odds"))
        if key and n is not None and n > 1:
            out[key] = n
    return out


def _fmt_signed_line(v: Any) -> Optional[str]:
    ln = _num(v)
    if ln is None:
        return None
    if abs(ln) < 1e-12:
        return "0"
    s = _fmt_brief_odds(ln)
    if ln > 0 and not s.startswith("+"):
        return f"+{s}"
    return s


def prediction_odds_columns(prediction_data: Any) -> Dict[str, Optional[str]]:
    """Split saved odds into list columns: 1/X/2, AH line+sides, Total line+over/under."""
    cols: Dict[str, Optional[str]] = {
        "odds1": None,
        "oddsX": None,
        "odds2": None,
        "ahLine": None,
        "ahHome": None,
        "ahAway": None,
        "totalLine": None,
        "oddsOver": None,
        "oddsUnder": None,
    }
    if not isinstance(prediction_data, Mapping):
        return cols
    markets = prediction_data.get("markets")
    if not isinstance(markets, list):
        return cols
    for m in markets:
        if not isinstance(m, Mapping):
            continue
        name = str(m.get("market") or "").upper()
        odds = _outcome_odds_map(m)
        if name in ("1X2", "MATCH_ODDS", "MATCH"):
            if "HOME" in odds:
                cols["odds1"] = _fmt_brief_odds(odds["HOME"])
            if "DRAW" in odds:
                cols["oddsX"] = _fmt_brief_odds(odds["DRAW"])
            if "AWAY" in odds:
                cols["odds2"] = _fmt_brief_odds(odds["AWAY"])
        elif name in ("ASIAN_HANDICAP", "AH", "HANDICAP"):
            cols["ahLine"] = _fmt_signed_line(m.get("line"))
            if "HOME" in odds:
                cols["ahHome"] = _fmt_brief_odds(odds["HOME"])
            if "AWAY" in odds:
                cols["ahAway"] = _fmt_brief_odds(odds["AWAY"])
        elif name in ("TOTAL", "OU", "OVER_UNDER"):
            ln = _num(m.get("line"))
            cols["totalLine"] = _fmt_brief_odds(ln) if ln is not None else None
            if "OVER" in odds:
                cols["oddsOver"] = _fmt_brief_odds(odds["OVER"])
            if "UNDER" in odds:
                cols["oddsUnder"] = _fmt_brief_odds(odds["UNDER"])
    return cols


def brief_odds_summary(prediction_data: Any) -> Optional[str]:
    """Compact one-line summary (tests / optional); UI uses prediction_odds_columns."""
    cols = prediction_odds_columns(prediction_data)
    parts: List[str] = []
    bits = []
    if cols.get("odds1"):
        bits.append(f"1 {cols['odds1']}")
    if cols.get("oddsX"):
        bits.append(f"X {cols['oddsX']}")
    if cols.get("odds2"):
        bits.append(f"2 {cols['odds2']}")
    if bits:
        parts.append(" · ".join(bits))
    if cols.get("ahHome") and cols.get("ahAway"):
        line_s = cols.get("ahLine") or ""
        parts.append(f"AH{line_s} {cols['ahHome']}/{cols['ahAway']}")
    if cols.get("oddsOver") and cols.get("oddsUnder"):
        line_s = cols.get("totalLine") or ""
        parts.append(f"Т{line_s} {cols['oddsOver']}/{cols['oddsUnder']}")
    return " · ".join(parts) if parts else None


def _fetch_calendar_matches(
    *,
    league: str,
    season: str,
    date_from: str,
    date_to: str,
    team: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """All v_matches_full rows for league+season+inclusive date range (paginated)."""
    select = (
        "match_id,league_id,league_name,season_id,season_label,"
        "home_team_id,away_team_id,home_team,away_team,match_date,"
        "home_odds,draw_odds,away_odds,closing_ah_home,ah_home_odds,ah_away_odds,"
        "closing_total_line,over_odds,under_odds"
    )
    base: List[str] = [
        f"select={select}",
        "order=match_date.asc,match_id.asc",
        f"season_label=eq.{urllib.parse.quote(season)}",
        f"match_date=gte.{urllib.parse.quote(date_from)}",
        f"match_date=lte.{urllib.parse.quote(date_to)}",
    ]
    if len(str(league)) == 36 and "-" in str(league):
        base.append(f"league_id=eq.{urllib.parse.quote(str(league))}")
    else:
        base.append(f"league_name=eq.{urllib.parse.quote(str(league))}")
    if team:
        t = urllib.parse.quote(f"%{team}%")
        base.append(f"or=(home_team.ilike.{t},away_team.ilike.{t})")

    page_limit = 500
    offset = 0
    out: List[Dict[str, Any]] = []
    while True:
        path = "/v_matches_full?" + "&".join(
            base + [f"limit={page_limit}", f"offset={offset}"]
        )
        rows = _request("GET", path)
        if not isinstance(rows, list) or not rows:
            break
        for row in rows:
            if isinstance(row, dict) and row.get("match_id") is not None:
                out.append(dict(row))
        if len(rows) < page_limit:
            break
        offset += page_limit
        if offset > 20000:  # safety
            break
    return out


def _fetch_ideals_by_match_ids(match_ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """Map match_id -> ideal_predictions row. Chunks PostgREST in.(...) queries."""
    by_id: Dict[int, Dict[str, Any]] = {}
    uniq = sorted({int(x) for x in match_ids if x is not None})
    chunk = 80
    for i in range(0, len(uniq), chunk):
        part = uniq[i : i + chunk]
        if not part:
            continue
        ids = ",".join(str(x) for x in part)
        q = urllib.parse.urlencode({"select": "*", "match_id": f"in.({ids})"})
        # urlencode quotes parentheses; PostgREST wants literal in.(...)
        path = f"/ideal_predictions?select=*&match_id=in.({ids})"
        try:
            rows = _request("GET", path)
        except SupabaseError:
            # fallback encoded form
            rows = _request("GET", f"/ideal_predictions?{q}")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get("match_id") is None:
                continue
            by_id[int(row["match_id"])] = dict(row)
    return by_id


def list_ideals(
    *,
    league: Optional[str] = None,
    season: Optional[str] = None,
    team: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 500,
) -> Dict[str, Any]:
    """
    BT-03: calendar-first list = v_matches_full LEFT JOIN ideal_predictions.

    Mandatory: concrete league, season, date_from, date_to.
    status filter (optional): SAVED | MISSING | CORRUPT | ALL (also legacy UPCOMING/PLAYED).
    """
    page = max(1, int(page or 1))
    page_size = min(1000, max(1, int(page_size or 500)))

    league_s = str(league or "").strip()
    season_s = str(season or "").strip()
    df = _date10(date_from)
    dt = _date10(date_to)
    if not league_s or not season_s or not df or not dt:
        raise IdealPredictionError("FILTERS_REQUIRED", MSG_FILTERS, 400)
    if league_s.lower() in ("all", "все", "все лиги") or season_s.lower() in (
        "all",
        "все",
        "все сезоны",
    ):
        raise IdealPredictionError("FILTERS_REQUIRED", MSG_FILTERS, 400)
    if dt < df:
        raise IdealPredictionError(
            "DATE_RANGE_INVALID",
            "Дата окончания периода не может быть раньше даты начала.",
            400,
        )

    try:
        matches = _fetch_calendar_matches(
            league=league_s,
            season=season_s,
            date_from=df,
            date_to=dt,
            team=(str(team).strip() if team else None) or None,
        )
    except SupabaseError as e:
        raise IdealPredictionError(
            "DATA_FETCH_ERROR",
            "Не удалось получить календарные матчи. Повторите позже.",
            502,
        ) from e

    if not matches:
        return {
            "items": [],
            "page": page,
            "pageSize": page_size,
            "total": 0,
            "emptyReason": "NO_CALENDAR_MATCHES",
            "message": MSG_NO_MATCHES,
        }

    try:
        ideals = _fetch_ideals_by_match_ids([int(m["match_id"]) for m in matches])
    except SupabaseError as e:
        raise IdealPredictionError(
            "DATA_FETCH_ERROR",
            "Не удалось получить сохранённые идеальные прогнозы. Повторите позже.",
            502,
        ) from e

    status_u = (str(status or "").strip().upper() or "ALL")
    items: List[Dict[str, Any]] = []
    for m in matches:
        mid = int(m["match_id"])
        ideal = ideals.get(mid)
        pred_state = classify_prediction_state(ideal)
        played = has_closing_odds(m)
        match_status = "PLAYED" if played else "UPCOMING"

        # Optional filters
        if status_u not in ("", "ALL"):
            if status_u in (PRED_STATE_SAVED, PRED_STATE_MISSING, PRED_STATE_CORRUPT):
                if pred_state != status_u:
                    continue
            elif status_u in ("UPCOMING", "PLAYED"):
                # legacy match-played filter still accepted
                if match_status != status_u:
                    continue
            else:
                continue

        message = None
        if pred_state == PRED_STATE_MISSING:
            message = MSG_MISSING
        elif pred_state == PRED_STATE_CORRUPT:
            message = MSG_CORRUPT

        odds_summary = None
        odds_cols = prediction_odds_columns(None)
        if pred_state == PRED_STATE_SAVED and ideal:
            odds_cols = prediction_odds_columns(ideal.get("prediction_data"))
            odds_summary = brief_odds_summary(ideal.get("prediction_data"))

        items.append(
            {
                "id": ideal.get("id") if ideal else None,
                "matchId": mid,
                "league": m.get("league_name") or (ideal or {}).get("league_name"),
                "season": m.get("season_label") or (ideal or {}).get("season_label"),
                "homeTeam": m.get("home_team") or (ideal or {}).get("home_team"),
                "awayTeam": m.get("away_team") or (ideal or {}).get("away_team"),
                "matchDate": str(m.get("match_date") or "")[:10],
                "savedAt": (ideal or {}).get("saved_at"),
                "status": match_status,
                "hasClosingOdds": played,
                "matchPlayed": played,
                "playedLabel": MSG_PLAYED if played else None,
                "predictionState": pred_state,
                "message": message,
                "oddsSummary": odds_summary,
                "odds1": odds_cols.get("odds1"),
                "oddsX": odds_cols.get("oddsX"),
                "odds2": odds_cols.get("odds2"),
                "ahLine": odds_cols.get("ahLine"),
                "ahHome": odds_cols.get("ahHome"),
                "ahAway": odds_cols.get("ahAway"),
                "totalLine": odds_cols.get("totalLine"),
                "oddsOver": odds_cols.get("oddsOver"),
                "oddsUnder": odds_cols.get("oddsUnder"),
                "canOpen": pred_state == PRED_STATE_SAVED,
            }
        )

    # FT-16: group by prediction state, then chronological by match date
    rank = {s: i for i, s in enumerate(PRED_STATE_ORDER)}
    items.sort(
        key=lambda it: (
            rank.get(str(it.get("predictionState")), 99),
            str(it.get("matchDate") or ""),
            int(it.get("matchId") or 0),
        )
    )

    total = len(items)
    start = (page - 1) * page_size
    page_items = items[start : start + page_size]
    return {
        "items": page_items,
        "page": page,
        "pageSize": page_size,
        "total": total,
        "emptyReason": None,
        "message": None,
    }


def get_ideal_detail(match_id: int) -> Dict[str, Any]:
    row = get_ideal_by_match(match_id)
    if not row:
        raise IdealPredictionError(
            "IDEAL_PREDICTION_NOT_FOUND",
            "Сохраненный идеальный прогноз не найден.",
            404,
        )
    match = fetch_match(match_id)
    played = has_closing_odds(match)
    return {
        "id": row.get("id"),
        "match": {
            "matchId": int(match_id),
            "league": row.get("league_name") or match.get("league_name"),
            "season": row.get("season_label") or match.get("season_label"),
            "homeTeam": row.get("home_team") or match.get("home_team"),
            "awayTeam": row.get("away_team") or match.get("away_team"),
            "matchDate": row.get("match_date") or match.get("match_date"),
        },
        "savedAt": row.get("saved_at"),
        "status": "PLAYED" if played else "UPCOMING",
        "predictionData": row.get("prediction_data") or {},
        "calculationSettings": row.get("calculation_settings") or {},
        "closingOdds": closing_markets_from_match(match),
    }


def find_upcoming_match(
    *,
    league_id: str,
    season_id: int,
    home_team_id: int,
    away_team_id: int,
) -> Dict[str, Any]:
    """Resolve unique upcoming match for Line save flow."""
    q = urllib.parse.urlencode(
        {
            "select": "*",
            "league_id": f"eq.{league_id}",
            "season_id": f"eq.{int(season_id)}",
            "home_team_id": f"eq.{int(home_team_id)}",
            "away_team_id": f"eq.{int(away_team_id)}",
            "order": "match_date.asc",
        }
    )
    rows = _request("GET", f"/v_matches_full?{q}")
    if not isinstance(rows, list) or not rows:
        raise IdealPredictionError(
            "MATCH_NOT_FOUND",
            "Будущая встреча этих команд не найдена в календаре. Необходима ручная проверка раздела \"История\".",
            404,
        )
    if len(rows) > 1:
        # Prefer first without closing; if still multiple — ambiguous
        upcoming = [r for r in rows if isinstance(r, dict) and not has_closing_odds(r)]
        if len(upcoming) == 1:
            return dict(upcoming[0])
        raise IdealPredictionError(
            "AMBIGUOUS_MATCH",
            "Найдено несколько подходящих матчей. Сохранение запрещено до ручной проверки.",
            409,
        )
    return dict(rows[0])
