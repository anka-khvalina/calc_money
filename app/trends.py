"""
Тенденции 1X2: расхождение наших ideal-прогнозов с рынком (текущий сезон).

Только чтение matches / ideal_predictions. Не пишет в БД и не трогает расчёт линии.
"""

from __future__ import annotations

import logging
import math
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from fresh_tendency import fresh_block, fresh_total_block, snapshot_replays
from supabase_teams import SupabaseError, _request

log = logging.getLogger("trends")

MODEL_RIDGE = "ridge_v1"
MODEL_BAYES = "bayesian_gaussian_v1"  # conjugate Gaussian posterior (MVP без PyMC)

# Экспериментальные настройки (конфиг MVP)
EPS_DEFAULT = 0.02
Q_DEFAULT = 0.95
LAMBDA_CANDIDATES = (0.1, 0.3, 1.0, 3.0, 10.0)
MIN_TEAM_MATCHES = 2
MIN_PAIRS = 2
PRIOR_VAR_BETA = 0.05**2
PRIOR_VAR_TEAM = 0.05**2


class TrendsError(Exception):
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
        return n if n == n and math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def _date_str(v: Any) -> str:
    return str(v or "")[:10]


def proportional_probs(k1: float, kx: float, k2: float) -> Tuple[float, float, float]:
    if min(k1, kx, k2) <= 1:
        raise ValueError("odds must be > 1")
    i1, ix, i2 = 1.0 / k1, 1.0 / kx, 1.0 / k2
    s = i1 + ix + i2
    return i1 / s, ix / s, i2 / s


def proportional_probs_2(ko: float, ku: float) -> Tuple[float, float]:
    """Fair Over/Under probs from two-way odds (no margin)."""
    if min(ko, ku) <= 1:
        raise ValueError("odds must be > 1")
    io, iu = 1.0 / ko, 1.0 / ku
    s = io + iu
    return io / s, iu / s


# Absolute gap between stored fair probs and proportional(odds) → treat probs as stale
# (manual odds edit left old probability fields). ~0.5 п.п.
_STALE_PROB_TOL = 0.005


def extract_our_1x2(prediction_data: Mapping[str, Any]) -> Optional[Tuple[float, float, float, float, float, float]]:
    """Return (p1,px,p2,k1,kx,k2) or None.

    Prefers saved fair probability when it matches П1/X/П2. After a manual odds edit
    the probability fields can lag — then derive fair probs from saved odds (no margin).
    """
    markets = prediction_data.get("markets") if isinstance(prediction_data, Mapping) else None
    if not isinstance(markets, list):
        return None
    for m in markets:
        if not isinstance(m, Mapping):
            continue
        if str(m.get("market") or "").upper() != "1X2":
            continue
        outs = m.get("outcomes")
        if not isinstance(outs, list):
            return None
        by: Dict[str, Mapping[str, Any]] = {}
        for o in outs:
            if isinstance(o, Mapping) and o.get("outcome") is not None:
                by[str(o["outcome"]).upper()] = o
        if not all(k in by for k in ("HOME", "DRAW", "AWAY")):
            return None
        probs = []
        odds = []
        for key in ("HOME", "DRAW", "AWAY"):
            o = by[key]
            p = _num(o.get("probability"))
            k = _num(o.get("odds"))
            probs.append(p)
            odds.append(k)
        have_odds = all(k is not None and k > 1 for k in odds)
        have_probs = all(p is not None and 0 < p < 1 for p in probs)
        derived = None
        if have_odds:
            derived = proportional_probs(float(odds[0]), float(odds[1]), float(odds[2]))
        if have_probs:
            p1, px, p2 = float(probs[0]), float(probs[1]), float(probs[2])
            s = p1 + px + p2
            if s <= 0:
                return None
            p1, px, p2 = p1 / s, px / s, p2 / s
            if derived is not None:
                gap = max(abs(a - b) for a, b in zip((p1, px, p2), derived))
                if gap > _STALE_PROB_TOL:
                    # Manual П1/X/П2 edit: odds are source of truth for the signal.
                    p1, px, p2 = derived
            k1 = float(odds[0]) if have_odds else (1.0 / p1 if p1 > 0 else None)
            kx = float(odds[1]) if have_odds else (1.0 / px if px > 0 else None)
            k2 = float(odds[2]) if have_odds else (1.0 / p2 if p2 > 0 else None)
            if k1 is None or kx is None or k2 is None:
                return None
            return p1, px, p2, k1, kx, k2
        if derived is not None:
            return derived[0], derived[1], derived[2], float(odds[0]), float(odds[1]), float(odds[2])
        return None
    return None


def extract_market_1x2(match: Mapping[str, Any]) -> Optional[Tuple[float, float, float, float, float, float]]:
    k1 = _num(match.get("home_odds"))
    kx = _num(match.get("draw_odds"))
    k2 = _num(match.get("away_odds"))
    if k1 is None or kx is None or k2 is None or min(k1, kx, k2) <= 1:
        return None
    p1, px, p2 = proportional_probs(k1, kx, k2)
    return p1, px, p2, k1, kx, k2


def extract_our_total(
    prediction_data: Mapping[str, Any],
) -> Optional[Tuple[float, float, float, float, Optional[float]]]:
    """Return (p_over, p_under, k_over, k_under, line) or None.

    Saved TOTAL ideals usually store odds only (no probability). Prefer fair probs
    from odds; if stored probs exist and match odds within tolerance, keep them.
    """
    markets = prediction_data.get("markets") if isinstance(prediction_data, Mapping) else None
    if not isinstance(markets, list):
        return None
    for m in markets:
        if not isinstance(m, Mapping):
            continue
        if str(m.get("market") or "").upper() not in ("TOTAL", "OU", "OVER_UNDER"):
            continue
        outs = m.get("outcomes")
        if not isinstance(outs, list):
            return None
        by: Dict[str, Mapping[str, Any]] = {}
        for o in outs:
            if isinstance(o, Mapping) and o.get("outcome") is not None:
                by[str(o["outcome"]).upper()] = o
        if "OVER" not in by or "UNDER" not in by:
            return None
        ko = _num(by["OVER"].get("odds"))
        ku = _num(by["UNDER"].get("odds"))
        po = _num(by["OVER"].get("probability"))
        pu = _num(by["UNDER"].get("probability"))
        line = _num(m.get("line"))
        have_odds = ko is not None and ku is not None and ko > 1 and ku > 1
        have_probs = (
            po is not None and pu is not None and 0 < po < 1 and 0 < pu < 1
        )
        derived = None
        if have_odds:
            derived = proportional_probs_2(float(ko), float(ku))
        if have_probs:
            p_o, p_u = float(po), float(pu)
            s = p_o + p_u
            if s <= 0:
                return None
            p_o, p_u = p_o / s, p_u / s
            if derived is not None:
                gap = max(abs(p_o - derived[0]), abs(p_u - derived[1]))
                if gap > _STALE_PROB_TOL:
                    p_o, p_u = derived
            k_o = float(ko) if have_odds else (1.0 / p_o if p_o > 0 else None)
            k_u = float(ku) if have_odds else (1.0 / p_u if p_u > 0 else None)
            if k_o is None or k_u is None:
                return None
            return p_o, p_u, k_o, k_u, line
        if derived is not None and have_odds:
            return derived[0], derived[1], float(ko), float(ku), line
        return None
    return None


def extract_market_total(
    match: Mapping[str, Any],
) -> Optional[Tuple[float, float, float, float, Optional[float]]]:
    """Closing Total → (p_over, p_under, k_over, k_under, line)."""
    ko = _num(match.get("over_odds"))
    ku = _num(match.get("under_odds"))
    line = _num(match.get("closing_total_line"))
    if ko is None or ku is None or min(ko, ku) <= 1:
        return None
    po, pu = proportional_probs_2(ko, ku)
    return po, pu, ko, ku, line


def derby_flag(match: Mapping[str, Any]) -> Optional[int]:
    """1 = derby, 0 = not, None = unknown (do not coerce missing to 0 for derby contrast)."""
    w = match.get("derby_weight")
    if w is None or w == "":
        return None
    try:
        n = float(w)
    except (TypeError, ValueError):
        return None
    if abs(n - 1.0) < 1e-9:
        return 1
    if abs(n - 0.0) < 1e-9:
        return 0
    # legacy weight multipliers (e.g. 0.7): treat as derby present
    if 0 < n < 1:
        return 1
    return None


def neutral_flag(match: Mapping[str, Any]) -> Optional[int]:
    v = match.get("is_neutral")
    if v is None:
        return None
    if isinstance(v, bool):
        return 1 if v else 0
    s = str(v).strip().lower()
    if s in ("1", "true", "t", "yes", "y", "да"):
        return 1
    if s in ("0", "false", "f", "no", "n", "нет"):
        return 0
    return None


def helmert_contrasts(j: int) -> np.ndarray:
    """Orthonormal Q (J × J-1) with Q'1 = 0."""
    if j < 2:
        return np.zeros((j, 0), dtype=float)
    # successive differences: columns of eye differences, then QR
    raw = np.zeros((j, j - 1), dtype=float)
    for c in range(j - 1):
        raw[: c + 1, c] = 1.0
        raw[c + 1, c] = -(c + 1)
        raw[:, c] /= np.linalg.norm(raw[:, c])
    q, _ = np.linalg.qr(raw, mode="reduced")
    # ensure orthogonal to ones
    ones = np.ones(j)
    q = q - np.outer(ones, ones @ q) / j
    q, _ = np.linalg.qr(q, mode="reduced")
    return q


@dataclass
class TrainRow:
    match_id: int
    match_date: str
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    derby: Optional[int]
    neutral: Optional[int]
    p_o: Tuple[float, float, float]
    p_m: Tuple[float, float, float]
    k_o: Tuple[float, float, float]
    k_m: Tuple[float, float, float]
    e: Tuple[float, float, float]
    s: float
    d: float
    exclude_reason: Optional[str] = None


@dataclass
class Dataset:
    season_id: int
    season_label: str
    league_id: str
    league_name: str
    rows: List[TrainRow] = field(default_factory=list)
    excluded: List[Dict[str, Any]] = field(default_factory=list)
    team_ids: List[int] = field(default_factory=list)
    team_names: Dict[int, str] = field(default_factory=dict)
    timeline: List[Dict[str, Any]] = field(default_factory=list)


def fetch_season_matches(league_id: str, season_id: int) -> List[Dict[str, Any]]:
    q = urllib.parse.urlencode(
        {
            "select": (
                "match_id,match_date,league_id,league_name,season_id,season_label,"
                "home_team_id,away_team_id,home_team,away_team,"
                "home_odds,draw_odds,away_odds,"
                "closing_ah_home,ah_home_odds,ah_away_odds,"
                "closing_total_line,over_odds,under_odds,"
                "is_neutral,derby_weight"
            ),
            "league_id": f"eq.{league_id}",
            "season_id": f"eq.{int(season_id)}",
            "order": "match_date.asc",
            "limit": "2000",
        }
    )
    rows = _request("GET", f"/v_matches_full?{q}", timeout=60.0)
    if not isinstance(rows, list):
        raise TrendsError("DATA_ERROR", "Некорректный ответ v_matches_full", 502)
    return [dict(r) for r in rows if isinstance(r, dict)]


def fetch_ideals_by_match_ids(match_ids: Sequence[int]) -> Dict[int, Dict[str, Any]]:
    out: Dict[int, Dict[str, Any]] = {}
    ids = [int(x) for x in match_ids]
    # PostgREST in.() chunks
    chunk = 80
    for i in range(0, len(ids), chunk):
        part = ids[i : i + chunk]
        if not part:
            continue
        id_list = ",".join(str(x) for x in part)
        selects = (
            "match_id,prediction_data,calculation_settings,calculation_snapshot,saved_at,updated_at",
            "match_id,prediction_data,calculation_settings,saved_at,updated_at",
        )
        rows = None
        last_exc: Optional[SupabaseError] = None
        for select in selects:
            q = f"select={select}&match_id=in.({id_list})&limit={len(part)}"
            try:
                rows = _request("GET", f"/ideal_predictions?{q}", timeout=60.0)
                last_exc = None
                break
            except SupabaseError as exc:
                last_exc = exc
                blob = f"{exc} {exc.body or ''}".lower()
                if "calculation_snapshot" in blob and select != selects[-1]:
                    continue
                break
        if last_exc is not None:
            exc = last_exc
            if exc.status == 404 or "42P01" in (exc.body or "") or "ideal_predictions" in str(exc):
                raise TrendsError(
                    "TABLE_MISSING",
                    "Таблица ideal_predictions ещё не создана.",
                    503,
                ) from exc
            raise TrendsError("DATA_ERROR", f"Ошибка чтения ideal_predictions: {exc}", 502) from exc
        if not isinstance(rows, list):
            continue
        for r in rows:
            if isinstance(r, dict) and r.get("match_id") is not None:
                out[int(r["match_id"])] = dict(r)
    return out


def build_dataset(
    *,
    league_id: str,
    season_id: int,
    cutoff_date: str,
    exclude_match_id: Optional[int] = None,
) -> Dataset:
    matches = fetch_season_matches(league_id, season_id)
    if not matches:
        raise TrendsError("NO_MATCHES", "В выбранном сезоне нет матчей.", 404)
    league_name = str(matches[0].get("league_name") or "")
    season_label = str(matches[0].get("season_label") or "")
    cut = _date_str(cutoff_date)
    candidates: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    for m in matches:
        mid = int(m["match_id"])
        md = _date_str(m.get("match_date"))
        if exclude_match_id is not None and mid == int(exclude_match_id):
            excluded.append({"matchId": mid, "reason": "рассчитываемый матч"})
            continue
        if cut and md and md >= cut:
            excluded.append({"matchId": mid, "reason": "дата ≥ даты расчёта / будущий"})
            continue
        candidates.append(m)

    ideals = fetch_ideals_by_match_ids([int(m["match_id"]) for m in candidates])
    rows: List[TrainRow] = []
    names: Dict[int, str] = {}
    timeline: List[Dict[str, Any]] = []
    for m in candidates:
        mid = int(m["match_id"])
        hid = int(m["home_team_id"])
        aid = int(m["away_team_id"])
        names[hid] = str(m.get("home_team") or hid)
        names[aid] = str(m.get("away_team") or aid)
        ideal = ideals.get(mid)
        pred = (ideal.get("prediction_data") or {}) if ideal else {}
        our = extract_our_1x2(pred) if ideal else None
        mkt = extract_market_1x2(m)
        our_ou = extract_our_total(pred) if ideal else None
        mkt_ou = extract_market_total(m)
        if not ideal:
            status = "missing_ideal"
        elif our is None:
            status = "missing_our"
        elif mkt is None:
            status = "missing_closing"
        else:
            status = "ok"
        if not ideal:
            ou_status = "missing_ideal"
        elif our_ou is None:
            ou_status = "missing_our"
        elif mkt_ou is None:
            ou_status = "missing_closing"
        else:
            ou_status = "ok"
        ev: Dict[str, Any] = {
            "matchId": mid,
            "date": _date_str(m.get("match_date")),
            "homeTeamId": hid,
            "awayTeamId": aid,
            "homeTeam": str(m.get("home_team") or ""),
            "awayTeam": str(m.get("away_team") or ""),
            "status": status,
            "ouStatus": ou_status,
        }
        if status == "ok" and our is not None and mkt is not None:
            ev["pO"] = [our[0], our[1], our[2]]
            ev["pM"] = [mkt[0], mkt[1], mkt[2]]
            ev["ourOdds"] = {"home": our[3], "draw": our[4], "away": our[5]}
            ev["marketOdds"] = {"home": mkt[3], "draw": mkt[4], "away": mkt[5]}
            snap = (ideal or {}).get("calculation_snapshot")
            if snapshot_replays(snap, ev["pO"]):
                ev["replayOk"] = True
                ev["snapshot"] = snap
            else:
                ev["replayOk"] = False
        if ou_status == "ok" and our_ou is not None and mkt_ou is not None:
            ev["ouPO"] = [our_ou[0], our_ou[1]]
            ev["ouPM"] = [mkt_ou[0], mkt_ou[1]]
            ev["ourOuOdds"] = {"over": our_ou[2], "under": our_ou[3]}
            ev["marketOuOdds"] = {"over": mkt_ou[2], "under": mkt_ou[3]}
            ev["ourTotalLine"] = our_ou[4]
            ev["marketTotalLine"] = mkt_ou[4]
        timeline.append(ev)
        if not ideal:
            excluded.append({"matchId": mid, "reason": "нет ideal_predictions"})
            continue
        if our is None:
            excluded.append({"matchId": mid, "reason": "нет пригодного нашего 1X2"})
            continue
        if mkt is None:
            excluded.append({"matchId": mid, "reason": "нет полной closing 1X2"})
            continue
        p_o = our[:3]
        p_m = mkt[:3]
        e = (p_o[0] - p_m[0], p_o[1] - p_m[1], p_o[2] - p_m[2])
        s_val = e[0] - e[2]
        d_val = e[1]
        rows.append(
            TrainRow(
                match_id=mid,
                match_date=_date_str(m.get("match_date")),
                home_team_id=hid,
                away_team_id=aid,
                home_team=str(m.get("home_team") or ""),
                away_team=str(m.get("away_team") or ""),
                derby=derby_flag(m),
                neutral=neutral_flag(m),
                p_o=p_o,
                p_m=p_m,
                k_o=our[3:],
                k_m=mkt[3:],
                e=e,
                s=s_val,
                d=d_val,
            )
        )
    team_ids = sorted(names.keys())
    return Dataset(
        season_id=int(season_id),
        season_label=season_label,
        league_id=str(league_id),
        league_name=league_name,
        rows=rows,
        excluded=excluded,
        team_ids=team_ids,
        team_names=names,
        timeline=timeline,
    )


def _team_index(team_ids: Sequence[int]) -> Dict[int, int]:
    return {tid: i for i, tid in enumerate(team_ids)}


def design_matrices(
    rows: Sequence[TrainRow],
    team_ids: Sequence[int],
    *,
    fill_unknown_derby: Optional[int] = None,
    fill_unknown_neutral: Optional[int] = 0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, List[int]]:
    """Return Zs, Zd, s, d and kept row indices. Unknown derby rows dropped from HD term only via fill."""
    idx = _team_index(team_ids)
    q = helmert_contrasts(len(team_ids))
    zs_list = []
    zd_list = []
    s_list = []
    d_list = []
    kept = []
    for i, r in enumerate(rows):
        if r.home_team_id not in idx or r.away_team_id not in idx:
            continue
        n = r.neutral if r.neutral is not None else fill_unknown_neutral
        if n is None:
            continue
        dby = r.derby if r.derby is not None else fill_unknown_derby
        # if derby unknown, treat as 0 for mean structure but flag later; for MVP use 0 with note
        if dby is None:
            dby = 0
        h = 1.0 - float(n)
        ih, ia = idx[r.home_team_id], idx[r.away_team_id]
        qh, qa = q[ih], q[ia]
        zs = np.concatenate(
            [
                np.array([h, h * float(dby)], dtype=float),
                qh - qa,
                h * (qh + qa),
            ]
        )
        zd = np.concatenate(
            [
                np.array([float(dby), float(n)], dtype=float),
                qh + qa,
            ]
        )
        zs_list.append(zs)
        zd_list.append(zd)
        s_list.append(r.s)
        d_list.append(r.d)
        kept.append(i)
    if not zs_list:
        return (
            np.zeros((0, 2 + 2 * max(q.shape[1], 0))),
            np.zeros((0, 2 + max(q.shape[1], 0))),
            np.zeros(0),
            np.zeros(0),
            [],
        )
    return (
        np.asarray(zs_list, dtype=float),
        np.asarray(zd_list, dtype=float),
        np.asarray(s_list, dtype=float),
        np.asarray(d_list, dtype=float),
        kept,
    )


def _ridge_path(z: np.ndarray, y: np.ndarray, alphas: Sequence[float], fit_intercept: bool) -> Tuple[np.ndarray, float, float]:
    """Return coef (without intercept in vector if fit_intercept), intercept, chosen alpha via time-ordered CV."""
    n = z.shape[0]
    if n < 4:
        alpha = float(alphas[len(alphas) // 2])
        coef, intercept = _ridge_fit(z, y, alpha, fit_intercept)
        return coef, intercept, alpha

    # sequential folds by time order (rows already ordered)
    best_a = float(alphas[0])
    best_mae = float("inf")
    n_folds = min(4, n // 2)
    fold = max(1, n // (n_folds + 1))
    for a in alphas:
        maes = []
        for f in range(1, n_folds + 1):
            split = fold * f
            if split >= n - 1:
                break
            c, b = _ridge_fit(z[:split], y[:split], float(a), fit_intercept)
            pred = z[split:] @ c + b
            maes.append(float(np.mean(np.abs(pred - y[split:]))))
        if not maes:
            continue
        m = float(np.mean(maes))
        if m < best_mae:
            best_mae = m
            best_a = float(a)
    coef, intercept = _ridge_fit(z, y, best_a, fit_intercept)
    return coef, intercept, best_a


def _ridge_fit(z: np.ndarray, y: np.ndarray, alpha: float, fit_intercept: bool) -> Tuple[np.ndarray, float]:
    if z.size == 0:
        return np.zeros(0), 0.0
    if fit_intercept:
        y_mean = float(np.mean(y))
        yc = y - y_mean
        # center columns
        z_mean = z.mean(axis=0)
        zc = z - z_mean
        xtx = zc.T @ zc + alpha * np.eye(zc.shape[1])
        xty = zc.T @ yc
        coef = np.linalg.solve(xtx, xty)
        intercept = y_mean - float(z_mean @ coef)
        return coef, intercept
    xtx = z.T @ z + alpha * np.eye(z.shape[1])
    xty = z.T @ y
    coef = np.linalg.solve(xtx, xty)
    return coef, 0.0


def restore_e(s_hat: float, d_hat: float) -> Tuple[float, float, float]:
    e1 = 0.5 * (s_hat - d_hat)
    ex = d_hat
    e2 = 0.5 * (-s_hat - d_hat)
    return e1, ex, e2


def context_features(
    *,
    home_id: int,
    away_id: int,
    team_ids: Sequence[int],
    derby: bool,
    neutral: bool,
) -> Tuple[np.ndarray, np.ndarray]:
    idx = _team_index(team_ids)
    if home_id not in idx or away_id not in idx:
        # expand team list with missing ids as zero effects via temporary append
        tids = list(team_ids) + [t for t in (home_id, away_id) if t not in idx]
        idx = _team_index(tids)
        q = helmert_contrasts(len(tids))
    else:
        tids = list(team_ids)
        q = helmert_contrasts(len(tids))
    n = 1.0 if neutral else 0.0
    h = 1.0 - n
    dby = 1.0 if derby else 0.0
    qh, qa = q[idx[home_id]], q[idx[away_id]]
    zs = np.concatenate([np.array([h, h * dby]), qh - qa, h * (qh + qa)])
    zd = np.concatenate([np.array([dby, n]), qh + qa])
    return zs, zd


@dataclass
class FitBundle:
    team_ids: List[int]
    coef_s: np.ndarray
    intercept_s: float
    lambda_s: float
    coef_d: np.ndarray
    intercept_d: float
    lambda_d: float
    sigma_s: float
    sigma_d: float
    cov_s: Optional[np.ndarray] = None  # posterior cov for coef_s (bayes)
    cov_d: Optional[np.ndarray] = None
    n_train: int = 0


def fit_ridge(ds: Dataset) -> FitBundle:
    zs, zd, s, d, kept = design_matrices(ds.rows, ds.team_ids)
    if len(kept) < 2:
        raise TrendsError("INSUFFICIENT_DATA", "Недостаточно пригодных пар для обучения.", 422)
    coef_s, b_s, lam_s = _ridge_path(zs, s, LAMBDA_CANDIDATES, fit_intercept=False)
    coef_d, b_d, lam_d = _ridge_path(zd, d, LAMBDA_CANDIDATES, fit_intercept=True)
    resid_s = s - (zs @ coef_s + b_s)
    resid_d = d - (zd @ coef_d + b_d)
    dof_s = max(1, len(s) - max(1, coef_s.size))
    dof_d = max(1, len(d) - max(1, coef_d.size + 1))
    return FitBundle(
        team_ids=list(ds.team_ids),
        coef_s=coef_s,
        intercept_s=b_s,
        lambda_s=lam_s,
        coef_d=coef_d,
        intercept_d=b_d,
        lambda_d=lam_d,
        sigma_s=float(np.sqrt(np.sum(resid_s**2) / dof_s)),
        sigma_d=float(np.sqrt(np.sum(resid_d**2) / dof_d)),
        n_train=len(kept),
    )


def fit_bayes_gaussian(ds: Dataset) -> FitBundle:
    """Gaussian posterior with ridge-like priors on the same design (MVP)."""
    zs, zd, s, d, kept = design_matrices(ds.rows, ds.team_ids)
    if len(kept) < 2:
        raise TrendsError("INSUFFICIENT_DATA", "Недостаточно пригодных пар для обучения.", 422)

    def _post(z: np.ndarray, y: np.ndarray, prior_var: np.ndarray, fit_intercept: bool):
        """Gaussian posterior of coef + residual σ.

        cov = (Z'Z/σ² + diag(1/prior_var))⁻¹
        σ²  = ||y − Zβ||² / (n−1)  (итеративно с β)
        """
        n, p = z.shape
        if fit_intercept:
            z_aug = np.column_stack([np.ones(n), z])
            prior = np.concatenate([[1e6], prior_var])  # flat-ish intercept variance
        else:
            z_aug = z
            prior = prior_var
        # iterate sigma
        sigma2 = float(np.var(y)) + 1e-6
        coef = np.zeros(z_aug.shape[1])
        cov = np.eye(z_aug.shape[1])
        for _ in range(8):
            prec = z_aug.T @ z_aug / sigma2 + np.diag(1.0 / prior)
            cov = np.linalg.inv(prec)
            coef = cov @ (z_aug.T @ y / sigma2)
            resid = y - z_aug @ coef
            sigma2 = float((resid @ resid + 1e-6) / max(1, n - 1))
        sigma = math.sqrt(sigma2)
        if not math.isfinite(sigma) or sigma < 0:
            raise TrendsError("MODEL_ERROR", "Некорректное остаточное σ байесовской модели.", 500)
        if not np.all(np.isfinite(cov)):
            raise TrendsError("MODEL_ERROR", "Некорректная апостериорная cov байесовской модели.", 500)
        return coef, cov, sigma

    # prior vars: first 2 cols global β, rest team contrasts
    p_s = zs.shape[1]
    prior_s = np.full(p_s, PRIOR_VAR_TEAM)
    prior_s[:2] = PRIOR_VAR_BETA
    coef_s_aug, cov_s, sig_s = _post(zs, s, prior_s, fit_intercept=False)

    p_d = zd.shape[1]
    prior_d = np.full(p_d, PRIOR_VAR_TEAM)
    prior_d[:2] = PRIOR_VAR_BETA
    coef_d_aug, cov_d, sig_d = _post(zd, d, prior_d, fit_intercept=True)

    sigmas = np.array([sig_s, sig_d], dtype=float)
    if not np.all(np.isfinite(sigmas)) or np.any(sigmas < 0):
        raise TrendsError("MODEL_ERROR", "Invalid residual standard deviations", 500)

    return FitBundle(
        team_ids=list(ds.team_ids),
        coef_s=coef_s_aug,
        intercept_s=0.0,
        lambda_s=float(1.0 / PRIOR_VAR_TEAM),
        coef_d=coef_d_aug[1:],
        intercept_d=float(coef_d_aug[0]),
        lambda_d=float(1.0 / PRIOR_VAR_TEAM),
        sigma_s=float(sig_s),
        sigma_d=float(sig_d),
        cov_s=cov_s,
        cov_d=cov_d,
        n_train=len(kept),
    )


def _predict_mean(fit: FitBundle, zs: np.ndarray, zd: np.ndarray) -> Tuple[float, float]:
    s_hat = float(zs @ fit.coef_s + fit.intercept_s)
    d_hat = float(zd @ fit.coef_d + fit.intercept_d)
    return s_hat, d_hat


def _bayes_samples(
    fit: FitBundle,
    zs: np.ndarray,
    zd: np.ndarray,
    n_samples: int = 2000,
    *,
    predictive: bool = False,
    rng: Optional[np.random.Generator] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Posterior samples of e1, ex, e2.

    predictive=False — апостериор **среднего** смещения μ (без остатка матча).
    predictive=True  — прогнозный интервал: μ + ε, ε~N(0, σ²) по s и d отдельно.

    В каждой выборке e1+eX+e2=0. s и d сейчас независимы (две раздельные
    регрессии MVP); корреляция остатков Σ пока не оценивается.
    """
    if rng is None:
        rng = np.random.default_rng(42)
    assert fit.cov_s is not None and fit.cov_d is not None
    # s: coef_s is full; d: intercept + coef
    cs = rng.multivariate_normal(fit.coef_s, fit.cov_s, size=n_samples)
    cd_full_mean = np.concatenate([[fit.intercept_d], fit.coef_d])
    cd = rng.multivariate_normal(cd_full_mean, fit.cov_d, size=n_samples)
    s = cs @ zs
    d = cd[:, 0] + cd[:, 1:] @ zd
    if predictive:
        # остаточный разброс матча (не SE среднего); σ без искусственного пола
        sigmas = np.array([fit.sigma_s, fit.sigma_d], dtype=float)
        if not np.all(np.isfinite(sigmas)) or np.any(sigmas < 0):
            raise TrendsError("MODEL_ERROR", "Invalid residual standard deviations", 500)
        if sigmas[0] > 0:
            s = s + rng.normal(0.0, float(sigmas[0]), size=n_samples)
        if sigmas[1] > 0:
            d = d + rng.normal(0.0, float(sigmas[1]), size=n_samples)
    e1 = 0.5 * (s - d)
    ex = d
    e2 = 0.5 * (-s - d)
    return e1, ex, e2


def verdict_from_point(e: float, eps: float) -> str:
    if e > eps:
        return "above_market"
    if e < -eps:
        return "below_market"
    return "within_tolerance"


def verdict_from_probs(p_plus: float, p_minus: float, p0: float, q: float) -> str:
    if p_plus >= q:
        return "above_market"
    if p_minus >= q:
        return "below_market"
    if p0 >= q:
        return "within_tolerance"
    return "uncertain"


def verdict_label(code: str, *, ridge: bool = False) -> str:
    prefix = "По точечной оценке Ridge: " if ridge else ""
    mapping = {
        "above_market": "шансы оцениваем выше рынка",
        "below_market": "шансы оцениваем ниже рынка",
        "within_tolerance": "среднее смещение в пределах допуска",
        "uncertain": "недостаточно определенности для вывода",
        "insufficient_data": "недостаточно данных",
    }
    return prefix + mapping.get(code, code)


def team_pair_counts(ds: Dataset, team_id: int) -> Dict[str, int]:
    played = 0
    home = 0
    away = 0
    derby_n = 0
    for r in ds.rows:
        if r.home_team_id == team_id or r.away_team_id == team_id:
            played += 1
            if r.home_team_id == team_id:
                home += 1
            else:
                away += 1
            if r.derby == 1:
                derby_n += 1
    return {"pairs": played, "home": home, "away": away, "derby": derby_n}


def season_team_played_counts(matches: Sequence[Mapping[str, Any]], team_id: int, cutoff: str, exclude_id: Optional[int]) -> int:
    n = 0
    cut = _date_str(cutoff)
    for m in matches:
        mid = int(m["match_id"])
        if exclude_id is not None and mid == int(exclude_id):
            continue
        md = _date_str(m.get("match_date"))
        if cut and md and md >= cut:
            continue
        # played proxy: has any closing 1x2
        if extract_market_1x2(m) is None and _num(m.get("home_odds")) is None:
            # still count if date passed? use closing presence
            if not (
                _num(m.get("home_odds"))
                or _num(m.get("ah_home_odds"))
                or _num(m.get("over_odds"))
            ):
                continue
        hid = int(m["home_team_id"])
        aid = int(m["away_team_id"])
        if hid == team_id or aid == team_id:
            # require some closing marker
            if extract_market_1x2(m) is not None or any(
                _num(m.get(k)) and _num(m.get(k)) > 1
                for k in ("home_odds", "ah_home_odds", "over_odds")
            ):
                n += 1
    return n


def _interval_dict(lo: float, hi: float) -> Dict[str, float]:
    return {
        "low": lo,
        "high": hi,
        "lowPp": round(lo * 100, 2),
        "highPp": round(hi * 100, 2),
        "widthPp": round((hi - lo) * 100, 2),
    }


def outcome_payload(
    *,
    outcome: str,
    context: str,
    e: float,
    verdict: str,
    ridge: bool,
    interval: Optional[Tuple[float, float]] = None,
    interval_pred: Optional[Tuple[float, float]] = None,
    probs: Optional[Tuple[float, float, float]] = None,
    sample: Mapping[str, int],
    notes: Optional[List[str]] = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "outcome": outcome,
        "context": context,
        "bias": e,
        "biasPp": round(e * 100, 2),
        "verdict": verdict,
        "verdictText": verdict_label(verdict, ridge=ridge),
        "sample": dict(sample),
    }
    if interval is not None:
        # апостериор среднего смещения μ
        out["interval"] = _interval_dict(interval[0], interval[1])
        out["intervalKind"] = "mean"
    if interval_pred is not None:
        # прогнозный интервал μ+ε (для рекомендованных кэфов матча)
        out["intervalPred"] = _interval_dict(interval_pred[0], interval_pred[1])
        out["intervalPredKind"] = "predictive"
    if probs is not None:
        out["pAbove"] = probs[0]
        out["pBelow"] = probs[1]
        out["pWithin"] = probs[2]
    if notes:
        out["notes"] = list(notes)
    return out


def evaluate_match_context(
    fit: FitBundle,
    ds: Dataset,
    *,
    home_id: int,
    away_id: int,
    home_name: str,
    away_name: str,
    derby: bool,
    neutral: bool,
    eps: float,
    q: float,
    bayesian: bool,
) -> Dict[str, Any]:
    # Ensure team ids present in fit design; if new team, effects ~0 via extended Q mismatch — require both in season
    missing = [t for t in (home_id, away_id) if t not in fit.team_ids]
    notes = []
    if missing:
        notes.append("одна или обе команды мало представлены в пригодной выборке; индивидуальные эффекты ослаблены")

    # rebuild features on fit.team_ids; if missing, append
    tids = list(fit.team_ids)
    for t in (home_id, away_id):
        if t not in tids:
            tids.append(t)
    # refit design size mismatch: use zeros for unknown team contrasts by projecting onto original Q size
    zs, zd = context_features(home_id=home_id, away_id=away_id, team_ids=fit.team_ids if home_id in fit.team_ids and away_id in fit.team_ids else tids, derby=derby, neutral=neutral)
    # align feature length to coef
    if zs.size != fit.coef_s.size:
        # pad/truncate
        if zs.size < fit.coef_s.size:
            zs = np.pad(zs, (0, fit.coef_s.size - zs.size))
            zd = np.pad(zd, (0, fit.coef_d.size - zd.size))
        else:
            zs = zs[: fit.coef_s.size]
            zd = zd[: fit.coef_d.size]

    ctx = []
    if neutral:
        ctx.append("нейтральное поле")
    else:
        ctx.append(f"{home_name} дома")
    if derby:
        ctx.append("дерби")
    context = ", ".join(ctx)

    c_home = team_pair_counts(ds, home_id)
    c_away = team_pair_counts(ds, away_id)
    sample_pair = {
        "leagueTrain": fit.n_train,
        "homePairs": c_home["pairs"],
        "awayPairs": c_away["pairs"],
        "homeHome": c_home["home"],
        "awayAway": c_away["away"],
        "derbyPairs": sum(1 for r in ds.rows if r.derby == 1),
    }

    outcomes = []
    notes_diag: List[str] = []
    if bayesian and fit.cov_s is not None and fit.cov_d is not None:
        rng = np.random.default_rng(42)
        e1s, exs, e2s = _bayes_samples(fit, zs, zd, predictive=False, rng=rng)
        e1p, exp, e2p = _bayes_samples(fit, zs, zd, predictive=True, rng=rng)
        pred_by = {"HOME": e1p, "DRAW": exp, "AWAY": e2p}
        for key, samples, label in (
            ("HOME", e1s, f"Победа {home_name}"),
            ("DRAW", exs, "Ничья"),
            ("AWAY", e2s, f"Победа {away_name}"),
        ):
            mean = float(np.mean(samples))
            lo, hi = float(np.quantile(samples, 0.025)), float(np.quantile(samples, 0.975))
            ps = pred_by[key]
            plo, phi = float(np.quantile(ps, 0.025)), float(np.quantile(ps, 0.975))
            p_plus = float(np.mean(samples > eps))
            p_minus = float(np.mean(samples < -eps))
            p0 = float(np.mean(np.abs(samples) <= eps))
            verd = verdict_from_probs(p_plus, p_minus, p0, q)
            outcomes.append(
                outcome_payload(
                    outcome=key,
                    context=context,
                    e=mean,
                    verdict=verd,
                    ridge=False,
                    interval=(lo, hi),
                    interval_pred=(plo, phi),
                    probs=(p_plus, p_minus, p0),
                    sample=sample_pair,
                    notes=notes or None,
                )
            )
            outcomes[-1]["label"] = label
        # диагностика для проверки узких интервалов
        notes_diag = [
            f"σ_s={fit.sigma_s:.4f}, σ_d={fit.sigma_d:.4f} (остатки s/d)",
            "interval = апостериор среднего μ; intervalPred = μ+остаток (для кэфов)",
            "e_X=d, e1=(s-d)/2, e2=(-s-d)/2 — узкий CI ничьей возможен, если неопределённость в s",
        ]
    else:
        s_hat, d_hat = _predict_mean(fit, zs, zd)
        e1, ex, e2 = restore_e(s_hat, d_hat)
        for key, e, label in (
            ("HOME", e1, f"Победа {home_name}"),
            ("DRAW", ex, "Ничья"),
            ("AWAY", e2, f"Победа {away_name}"),
        ):
            verd = verdict_from_point(e, eps)
            outcomes.append(
                outcome_payload(
                    outcome=key,
                    context=context,
                    e=e,
                    verdict=verd,
                    ridge=True,
                    interval=(e - eps, e + eps),
                    sample=sample_pair,
                    notes=notes or None,
                )
            )
            outcomes[-1]["label"] = label
            outcomes[-1]["intervalKind"] = "eps"

    # derby sufficiency
    limitations = []
    if derby and sample_pair["derbyPairs"] < 2:
        limitations.append("Недостаточно наблюдений дерби для отдельного уверенного вывода")
    unknown_derby = sum(1 for r in ds.rows if r.derby is None)
    if unknown_derby:
        limitations.append(f"У {unknown_derby} матчей признак дерби неизвестен — в контрасте дерби не использовались как отдельные")

    out: Dict[str, Any] = {
        "outcomes": outcomes,
        "limitations": limitations,
        "context": {"derby": derby, "neutral": neutral, "text": context},
    }
    if notes_diag:
        out["diagnostics"] = notes_diag
        if bayesian:
            out["sigmaS"] = fit.sigma_s
            out["sigmaD"] = fit.sigma_d
    return out


def match_detail_rows(ds: Dataset, team_id: Optional[int] = None) -> List[Dict[str, Any]]:
    out = []
    for r in ds.rows:
        if team_id is not None and r.home_team_id != team_id and r.away_team_id != team_id:
            continue
        role = "home" if (team_id is None or r.home_team_id == team_id) else "away"
        out.append(
            {
                "matchId": r.match_id,
                "date": r.match_date,
                "homeTeam": r.home_team,
                "awayTeam": r.away_team,
                "role": role,
                "ourOdds": {"home": r.k_o[0], "draw": r.k_o[1], "away": r.k_o[2]},
                "marketOdds": {"home": r.k_m[0], "draw": r.k_m[1], "away": r.k_m[2]},
                "deltaOdds": {
                    "home": r.k_m[0] - r.k_o[0],
                    "draw": r.k_m[1] - r.k_o[1],
                    "away": r.k_m[2] - r.k_o[2],
                },
                "biasPp": {
                    "home": round(r.e[0] * 100, 2),
                    "draw": round(r.e[1] * 100, 2),
                    "away": round(r.e[2] * 100, 2),
                },
                "derby": r.derby,
                "neutral": r.neutral,
            }
        )
    return out


def compute_trends(req: Mapping[str, Any]) -> Dict[str, Any]:
    op_id = str(uuid.uuid4())
    t0 = time.time()
    league_id = str(req.get("leagueId") or "").strip()
    season_id = int(req["seasonId"])
    home_id = int(req["homeTeamId"])
    away_id = int(req["awayTeamId"])
    home_name = str(req.get("homeTeam") or home_id)
    away_name = str(req.get("awayTeam") or away_id)
    cutoff = _date_str(req.get("matchDate") or req.get("cutoffDate"))
    if not cutoff:
        raise TrendsError("MISSING_DATE", "Укажите matchDate (дату рассчитываемого матча).", 422)
    exclude_id = int(req["matchId"]) if req.get("matchId") is not None else None
    derby = bool(req.get("derby") or False)
    neutral = bool(req.get("neutral") or False)
    eps = float(req.get("epsilon") if req.get("epsilon") is not None else EPS_DEFAULT)
    q = float(req.get("q") if req.get("q") is not None else Q_DEFAULT)
    if not league_id:
        raise TrendsError("MISSING_LEAGUE", "Укажите leagueId.", 422)

    log.info(
        "trends start op=%s league=%s season=%s home=%s away=%s cut=%s",
        op_id,
        league_id,
        season_id,
        home_id,
        away_id,
        cutoff,
    )

    # played counts from full season list
    all_matches = fetch_season_matches(league_id, season_id)
    league_name = str(all_matches[0].get("league_name") or "") if all_matches else ""
    season_label = str(req.get("seasonLabel") or (all_matches[0].get("season_label") if all_matches else "") or "")

    def played_n(tid: int) -> int:
        n = 0
        for m in all_matches:
            mid = int(m["match_id"])
            if exclude_id is not None and mid == exclude_id:
                continue
            md = _date_str(m.get("match_date"))
            if md and md >= cutoff:
                continue
            if int(m["home_team_id"]) != tid and int(m["away_team_id"]) != tid:
                continue
            # closing present?
            if extract_market_1x2(m) is not None or any(
                _num(m.get(k)) and _num(m.get(k)) > 1 for k in ("ah_home_odds", "over_odds", "home_odds")
            ):
                n += 1
        return n

    home_played = played_n(home_id)
    away_played = played_n(away_id)

    warnings: List[str] = []
    if home_played < MIN_TEAM_MATCHES:
        warnings.append(
            f"Расчет тенденции невозможен для {home_name}: в текущем сезоне команда сыграла менее двух матчей"
        )
    if away_played < MIN_TEAM_MATCHES:
        warnings.append(
            f"Расчет тенденции невозможен для {away_name}: в текущем сезоне команда сыграла менее двух матчей"
        )

    ds = build_dataset(
        league_id=league_id,
        season_id=season_id,
        cutoff_date=cutoff,
        exclude_match_id=exclude_id,
    )
    if not season_label:
        season_label = ds.season_label
    if not league_name:
        league_name = ds.league_name

    home_pairs = team_pair_counts(ds, home_id)["pairs"]
    away_pairs = team_pair_counts(ds, away_id)["pairs"]
    if home_played >= MIN_TEAM_MATCHES and home_pairs < MIN_PAIRS:
        warnings.append(
            f"Недостаточно данных по {home_name}: нужны минимум два матча с нашими и рыночными коэффициентами"
        )
    if away_played >= MIN_TEAM_MATCHES and away_pairs < MIN_PAIRS:
        warnings.append(
            f"Недостаточно данных по {away_name}: нужны минимум два матча с нашими и рыночными коэффициентами"
        )

    can_train = len(ds.rows) >= 2 and (home_pairs >= MIN_PAIRS or away_pairs >= MIN_PAIRS)

    ridge_result: Dict[str, Any]
    bayes_result: Dict[str, Any]
    details = match_detail_rows(ds)

    if not can_train:
        err = {
            "ok": False,
            "error": "Недостаточно данных для обучения моделей на текущем сезоне",
            "warnings": warnings,
        }
        ridge_result = dict(err)
        bayes_result = dict(err)
    else:
        try:
            t_r = time.time()
            fit_r = fit_ridge(ds)
            ev_r = evaluate_match_context(
                fit_r,
                ds,
                home_id=home_id,
                away_id=away_id,
                home_name=home_name,
                away_name=away_name,
                derby=derby,
                neutral=neutral,
                eps=eps,
                q=q,
                bayesian=False,
            )
            ridge_result = {
                "ok": True,
                "model": MODEL_RIDGE,
                "lambdaS": fit_r.lambda_s,
                "lambdaD": fit_r.lambda_d,
                "nTrain": fit_r.n_train,
                "durationMs": int((time.time() - t_r) * 1000),
                **ev_r,
                "warnings": warnings,
            }
        except Exception as exc:
            log.exception("ridge failed op=%s", op_id)
            ridge_result = {
                "ok": False,
                "model": MODEL_RIDGE,
                "error": f"Не удалось рассчитать тенденции по модели Ridge: {exc}",
                "warnings": warnings,
            }

        try:
            t_b = time.time()
            fit_b = fit_bayes_gaussian(ds)
            ev_b = evaluate_match_context(
                fit_b,
                ds,
                home_id=home_id,
                away_id=away_id,
                home_name=home_name,
                away_name=away_name,
                derby=derby,
                neutral=neutral,
                eps=eps,
                q=q,
                bayesian=True,
            )
            bayes_result = {
                "ok": True,
                "model": MODEL_BAYES,
                "nTrain": fit_b.n_train,
                "durationMs": int((time.time() - t_b) * 1000),
                "note": "Gaussian posterior MVP (без MCMC/PyMC); интервалы — апостериор среднего смещения",
                **ev_b,
                "warnings": warnings,
            }
        except Exception as exc:
            log.exception("bayes failed op=%s", op_id)
            bayes_result = {
                "ok": False,
                "model": MODEL_BAYES,
                "error": f"Не удалось рассчитать тенденции по модели Байесовская: {exc}",
                "warnings": warnings,
            }

    duration_ms = int((time.time() - t0) * 1000)
    log.info(
        "trends done op=%s rows=%d excluded=%d ridge_ok=%s bayes_ok=%s ms=%d",
        op_id,
        len(ds.rows),
        len(ds.excluded),
        ridge_result.get("ok"),
        bayes_result.get("ok"),
        duration_ms,
    )

    return {
        "operationId": op_id,
        "leagueId": league_id,
        "leagueName": league_name,
        "seasonId": season_id,
        "seasonLabel": season_label,
        "homeTeamId": home_id,
        "awayTeamId": away_id,
        "homeTeam": home_name,
        "awayTeam": away_name,
        "matchDate": cutoff,
        "matchId": exclude_id,
        "config": {"epsilon": eps, "q": q, "minTeamMatches": MIN_TEAM_MATCHES, "minPairs": MIN_PAIRS},
        "sample": {
            "leagueTrainRows": len(ds.rows),
            "excluded": len(ds.excluded),
            "homePlayed": home_played,
            "awayPlayed": away_played,
            "homePairs": home_pairs,
            "awayPairs": away_pairs,
        },
        "excluded": ds.excluded[:200],
        "ridge": ridge_result,
        "bayesian": bayes_result,
        "freshTendency": fresh_block(ds.timeline, home_id, away_id),
        "freshTendencyTotal": fresh_total_block(ds.timeline, home_id, away_id),
        "matches": details,
        "durationMs": duration_ms,
        "disclaimer": "Сравнение наших сохраненных прогнозов с рынком за текущий сезон. Результаты не изменяют расчет коэффициентов.",
    }
