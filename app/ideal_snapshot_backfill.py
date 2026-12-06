"""Best-effort reconstruction of ideal_predictions.calculation_snapshot.

Causal rule: for each target match, train only on matches with date strictly
before the target (same walk-forward cutoff as live Line calc). Then fit home /
away strength knobs so the current Legacy-equivalent model reproduces the saved
1X2 probabilities as closely as possible, and store BT-5 curves.
"""

from __future__ import annotations

import json
import logging
import math
import urllib.parse
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import goal_model_train as gmt
from fresh_tendency import REPLAY_TOL, snapshot_replays
from supabase_history import MatchFull, fetch_matches, matches_to_goal_csv
from supabase_teams import SupabaseError, _request

logger = logging.getLogger(__name__)

STRENGTH_KNOB = "rating += δ, attack += δ, defense -= δ"
ENGINE = "fair-odds-legacy"
BACKFILL_METHOD = "causal_fit_v1"
STEPS = [-0.6, -0.4, -0.2, 0.0, 0.2, 0.4, 0.6]
ROOT = Path(__file__).resolve().parent.parent


@dataclass
class FitResult:
    home_delta: float
    away_delta: float
    probs: List[float]
    error: float
    base_error: float
    base_probs: List[float]


@dataclass
class BackfillRow:
    match_id: int
    match_date: str
    league_id: str
    league_name: str
    season_id: int
    season_label: str
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    saved_probs: List[float]
    settings: Dict[str, Any]
    snapshot: Optional[Dict[str, Any]]
    fit: Optional[FitResult]
    status: str
    detail: str = ""


def _date10(value: Any) -> str:
    return str(value or "").strip()[:10]


def _num(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n else None


def saved_1x2_probs(prediction_data: Any) -> Optional[List[float]]:
    """No-margin 1X2 probabilities from ideal prediction_data."""
    if not isinstance(prediction_data, Mapping):
        return None
    markets = prediction_data.get("markets")
    if not isinstance(markets, list):
        return None
    for market in markets:
        if not isinstance(market, Mapping):
            continue
        if str(market.get("market") or "").upper() not in ("1X2", "MATCH_ODDS", "MATCH"):
            continue
        outcomes = market.get("outcomes")
        if not isinstance(outcomes, list):
            return None
        got: Dict[str, float] = {}
        for row in outcomes:
            if not isinstance(row, Mapping):
                continue
            key = str(row.get("outcome") or "").upper()
            p = _num(row.get("probability"))
            if key and p is not None and p > 0:
                got[key] = p
        if all(k in got for k in ("HOME", "DRAW", "AWAY")):
            return [got["HOME"], got["DRAW"], got["AWAY"]]
    return None


def prob_error(a: Sequence[float], b: Sequence[float]) -> float:
    return max(abs(float(x) - float(y)) for x, y in zip(a, b))


def load_train_config(path: Optional[Path] = None) -> gmt.ModelConfig:
    """Apply repo model_config.json overlays onto ModelConfig defaults."""
    cfg_path = path or (ROOT / "config" / "model_config.json")
    cfg = gmt.ModelConfig()
    if not cfg_path.is_file():
        return cfg
    doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg = gmt.apply_d_correction_config_from_mapping(cfg, doc)
    cfg = gmt.apply_s_momentum_config_from_mapping(cfg, doc)
    cfg = gmt.apply_sfa_config_from_mapping(cfg, doc)
    cfg = gmt.apply_sftc_config_from_mapping(cfg, doc)
    cfg = gmt.apply_rating_config_from_mapping(cfg, doc)
    cfg = gmt.apply_line_weight_config_from_mapping(cfg, doc)
    # Legacy Line defaults used by the web calc for 1X2.
    dyn = doc.get("dynamic_dc_gamma") or {}
    if isinstance(dyn, Mapping):
        cfg = replace(
            cfg,
            dynamic_dc_gamma_enabled=bool(dyn.get("enabled", cfg.dynamic_dc_gamma_enabled)),
            dynamic_dc_default_gamma=float(
                dyn.get("default_gamma", dyn.get("defaultGamma", cfg.dynamic_dc_default_gamma))
            ),
        )
    legacy = doc.get("legacy") if isinstance(doc.get("legacy"), Mapping) else {}
    train = legacy.get("train") if isinstance(legacy.get("train"), Mapping) else {}
    if train:
        if "useDixonColes" in train or "use_dixon_coles" in train:
            cfg = replace(
                cfg,
                use_dixon_coles=bool(train.get("useDixonColes", train.get("use_dixon_coles"))),
            )
        if "useDrawModel" in train or "use_draw_model" in train:
            cfg = replace(
                cfg,
                use_draw_model=bool(train.get("useDrawModel", train.get("use_draw_model"))),
            )
    return cfg


def previous_season_id(
    seasons: Sequence[Mapping[str, Any]], current_label: str
) -> Optional[int]:
    labs = [
        str(s.get("season_label") or "")
        for s in seasons
        if str(s.get("season_label") or "") and "TEST" not in str(s.get("season_label") or "").upper()
    ]
    # unique preserve order as given (caller should pass desc)
    seen = []
    for lab in labs:
        if lab not in seen:
            seen.append(lab)
    if current_label not in seen:
        return None
    i = seen.index(current_label)
    if i + 1 >= len(seen):
        return None
    prev_lab = seen[i + 1]
    for s in seasons:
        if str(s.get("season_label") or "") == prev_lab:
            try:
                return int(s["season_id"])
            except (KeyError, TypeError, ValueError):
                return None
    return None


def fetch_league_seasons(league_id: str) -> List[Dict[str, Any]]:
    q = urllib.parse.urlencode(
        {
            "select": "season_id,season_label,matches_count",
            "league_id": f"eq.{league_id}",
            "order": "season_label.desc",
        }
    )
    rows = _request("GET", f"/v_season_summary?{q}")
    return [dict(r) for r in rows] if isinstance(rows, list) else []


def load_causal_raw(
    *,
    league_id: str,
    league_name: str,
    season_id: int,
    season_label: str,
    cutoff: str,
    include_previous_season: bool = True,
) -> Tuple[List[gmt.RawMatch], int, List[int]]:
    """Matches with full line and date < cutoff from current (+ previous) season."""
    season_ids = [int(season_id)]
    if include_previous_season:
        seasons = fetch_league_seasons(league_id)
        prev = previous_season_id(seasons, str(season_label or ""))
        if prev is not None and prev not in season_ids:
            season_ids.append(prev)
    all_matches: List[MatchFull] = []
    for sid in reversed(season_ids):
        all_matches.extend(fetch_matches(league_id, sid))
    cut = _date10(cutoff)
    causal = [m for m in all_matches if _date10(m.match_date) and _date10(m.match_date) < cut]
    csv_text = matches_to_goal_csv(causal, league_name=league_name or "")
    raw = gmt.parse_raw_matches(csv_text)
    return raw, len(causal), season_ids


def apply_strength_shift(
    model: gmt.TrainedModel, team_id: str, delta: float
) -> gmt.TrainedModel:
    """Clone model strengths: rating += δ, attack += δ, defense -= δ."""
    d = float(delta)
    if abs(d) < 1e-15:
        return model
    tid = str(team_id)
    ratings = dict(model.strength.ratings)
    attack = dict(model.goals.attack)
    defense = dict(model.goals.defense)
    if tid in ratings:
        ratings[tid] = float(ratings[tid]) + d
    if tid in attack:
        attack[tid] = float(attack[tid]) + d
    if tid in defense:
        defense[tid] = float(defense[tid]) - d
    return replace(
        model,
        strength=replace(model.strength, ratings=ratings),
        goals=replace(model.goals, attack=attack, defense=defense),
    )


def predict_probs(
    model: gmt.TrainedModel,
    home_id: str,
    away_id: str,
    *,
    neutral: bool,
    derby: bool,
    match_date: date,
    home_delta: float = 0.0,
    away_delta: float = 0.0,
) -> List[float]:
    shifted = apply_strength_shift(apply_strength_shift(model, home_id, home_delta), away_id, away_delta)
    pred = gmt.predict_match(
        shifted,
        home_id,
        away_id,
        neutral=neutral,
        derby=derby,
        match_date=match_date,
    )
    return [float(pred.markets.p1), float(pred.markets.px), float(pred.markets.p2)]


def fit_strength_deltas(
    predict: Callable[[float, float], List[float]],
    target: Sequence[float],
    *,
    coarse_step: float = 0.1,
    coarse_span: float = 0.4,
    refine_rounds: int = 14,
) -> FitResult:
    """Best-effort 2D fit of (home_δ, away_δ) minimizing max |Δp| vs target.

    Pattern search from (0,0): causal base is usually already close, so a dense
    grid is wasteful. Optional coarse ring seeds a better basin when needed.
    """
    cache: Dict[Tuple[float, float], List[float]] = {}

    def cached(dh: float, da: float) -> List[float]:
        key = (round(dh, 6), round(da, 6))
        if key not in cache:
            cache[key] = list(predict(dh, da))
        return cache[key]

    base = cached(0.0, 0.0)
    base_err = prob_error(base, target)
    best_dh = 0.0
    best_da = 0.0
    best_err = base_err
    best_probs = list(base)

    # Light coarse ring (not a full grid): axis + diagonals.
    ring = int(round(coarse_span / coarse_step))
    for i in range(-ring, ring + 1):
        for dh, da in (
            (i * coarse_step, 0.0),
            (0.0, i * coarse_step),
            (i * coarse_step, i * coarse_step),
            (i * coarse_step, -i * coarse_step),
        ):
            probs = cached(dh, da)
            err = prob_error(probs, target)
            if err < best_err:
                best_err, best_dh, best_da, best_probs = err, dh, da, list(probs)

    step = coarse_step
    for _ in range(refine_rounds):
        improved = False
        for ndh in (best_dh - step, best_dh, best_dh + step):
            for nda in (best_da - step, best_da, best_da + step):
                probs = cached(ndh, nda)
                err = prob_error(probs, target)
                if err + 1e-15 < best_err:
                    best_err, best_dh, best_da, best_probs = err, ndh, nda, list(probs)
                    improved = True
        if not improved:
            step *= 0.5
            if step < 5e-5:
                break
        if best_err < REPLAY_TOL * 0.5:
            # Good enough for replayOk; keep refining briefly at finer step.
            if step < 1e-3:
                break

    return FitResult(
        home_delta=float(best_dh),
        away_delta=float(best_da),
        probs=best_probs,
        error=float(best_err),
        base_error=float(base_err),
        base_probs=list(base),
    )


def read_club(model: gmt.TrainedModel, team_id: str) -> Dict[str, Any]:
    tid = str(team_id)
    return {
        "teamId": int(tid) if tid.isdigit() else tid,
        "rating": float(model.strength.ratings[tid]) if tid in model.strength.ratings else None,
        "attack": float(model.goals.attack[tid]) if tid in model.goals.attack else None,
        "defense": float(model.goals.defense[tid]) if tid in model.goals.defense else None,
    }


def build_calculation_snapshot(
    model: gmt.TrainedModel,
    *,
    home_id: str,
    away_id: str,
    saved_probs: Sequence[float],
    neutral: bool,
    derby: bool,
    match_date: date,
    home_rot: str = "none",
    away_rot: str = "none",
    rotation_adjusted: bool = False,
    fit: Optional[FitResult] = None,
    train_n: int = 0,
    season_ids: Optional[Sequence[int]] = None,
) -> Tuple[Dict[str, Any], FitResult]:
    """Build BT-5 snapshot around fitted strengths; replayOk if zero curve matches saved."""
    if fit is None:
        def _pred(dh: float, da: float) -> List[float]:
            return predict_probs(
                model, home_id, away_id,
                neutral=neutral, derby=derby, match_date=match_date,
                home_delta=dh, away_delta=da,
            )
        fit = fit_strength_deltas(_pred, saved_probs)

    fitted = apply_strength_shift(
        apply_strength_shift(model, home_id, fit.home_delta),
        away_id,
        fit.away_delta,
    )
    ha = float(fitted.strength.home_advantage)
    h_eff = float(
        gmt.effective_home_advantage(fitted.strength, fitted.config, neutral=neutral, derby=derby)
    )

    def pack(dh: float, da: float) -> List[float]:
        return predict_probs(
            fitted, home_id, away_id,
            neutral=neutral, derby=derby, match_date=match_date,
            home_delta=dh, away_delta=da,
        )

    home_curve = [pack(d, 0.0) for d in STEPS]
    away_curve = [pack(0.0, d) for d in STEPS]
    zero = home_curve[STEPS.index(0.0)]
    replay_err = max(prob_error(zero, saved_probs), prob_error(zero, fit.probs))

    base_pred = gmt.predict_match(
        fitted, home_id, away_id, neutral=neutral, derby=derby, match_date=match_date
    )
    snap: Dict[str, Any] = {
        "version": 1,
        "savedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "engine": ENGINE,
        "strengthKnob": STRENGTH_KNOB,
        "probs": {
            "home": float(saved_probs[0]),
            "draw": float(saved_probs[1]),
            "away": float(saved_probs[2]),
        },
        "settings": {
            "neutral": bool(neutral),
            "derby": bool(derby),
            "ha": ha,
            "hEff": h_eff,
            "homeRotation": home_rot or "none",
            "awayRotation": away_rot or "none",
            "rotationAdjusted": bool(rotation_adjusted),
        },
        "home": read_club(fitted, home_id),
        "away": read_club(fitted, away_id),
        "steps": list(STEPS),
        "homeCurve": home_curve,
        "awayCurve": away_curve,
        "replay": {
            "lh": float(base_pred.lambda_home),
            "la": float(base_pred.lambda_away),
            "alpha": 0,
            "rho": 0,
            "maxGoals": int(fitted.config.max_goals),
            "matrixProbs": {
                "home": float(base_pred.markets.p1),
                "draw": float(base_pred.markets.px),
                "away": float(base_pred.markets.p2),
            },
        },
        "replayError": float(replay_err),
        "backfill": {
            "method": BACKFILL_METHOD,
            "cutoffExclusive": match_date.isoformat(),
            "trainN": int(train_n),
            "seasonIds": [int(x) for x in (season_ids or [])],
            "homeDelta": float(fit.home_delta),
            "awayDelta": float(fit.away_delta),
            "baseError": float(fit.base_error),
            "fitError": float(fit.error),
        },
    }

    club_ok = all(
        snap[side].get(k) is not None and math.isfinite(float(snap[side][k]))
        for side in ("home", "away")
        for k in ("rating", "attack", "defense")
    )
    settings_ok = math.isfinite(ha) and math.isfinite(h_eff)
    if rotation_adjusted:
        snap["replayOk"] = False
        snap["reason"] = "ротация заменила сохранённые вероятности, снимок сил их не повторяет"
    else:
        snap["replayOk"] = bool(replay_err < REPLAY_TOL and club_ok and settings_ok)
        if snap["replayOk"] and snapshot_replays(snap, saved_probs):
            snap.pop("reason", None)
        else:
            snap["replayOk"] = False
            snap["reason"] = "повтор снимка не совпал с сохранёнными П1/X/П2"
    return snap, fit


def fetch_ideals_for_backfill(
    *,
    missing_only: bool = True,
    refit_failed: bool = False,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    page: List[Dict[str, Any]] = []
    offset = 0
    while True:
        path = (
            "/ideal_predictions?select=match_id,match_date,league_id,league_name,"
            "season_id,season_label,home_team_id,away_team_id,home_team,away_team,"
            "prediction_data,calculation_settings,calculation_snapshot"
            f"&order=match_date.asc,match_id.asc&limit=200&offset={offset}"
        )
        rows = _request("GET", path)
        if not isinstance(rows, list) or not rows:
            break
        page.extend(dict(r) for r in rows if isinstance(r, dict))
        if len(rows) < 200:
            break
        offset += 200
        if offset > 50000:
            break

    out: List[Dict[str, Any]] = []
    for row in page:
        snap = row.get("calculation_snapshot")
        if missing_only and snap:
            if not (refit_failed and isinstance(snap, Mapping) and snap.get("replayOk") is False):
                continue
        elif refit_failed and not missing_only:
            if not (isinstance(snap, Mapping) and snap.get("replayOk") is False):
                continue
        out.append(row)
        if limit is not None and len(out) >= limit:
            break
    return out


def patch_calculation_snapshot(match_id: int, snapshot: Mapping[str, Any]) -> Dict[str, Any]:
    """Safe upsert: write only calculation_snapshot (no other ideal fields)."""
    q = urllib.parse.urlencode({"match_id": f"eq.{int(match_id)}"})
    rows = _request(
        "PATCH",
        f"/ideal_predictions?{q}",
        body={"calculation_snapshot": dict(snapshot)},
    )
    if isinstance(rows, list) and rows:
        return dict(rows[0])
    if isinstance(rows, dict):
        return rows
    return {"match_id": int(match_id)}


def ensure_snapshot_column() -> Tuple[bool, str]:
    """Probe whether calculation_snapshot exists (anon cannot DDL)."""
    try:
        _request("GET", "/ideal_predictions?select=calculation_snapshot&limit=1")
        return True, "calculation_snapshot column is readable"
    except SupabaseError as e:
        blob = f"{e} {getattr(e, 'body', '') or ''}".lower()
        if "calculation_snapshot" in blob:
            return False, (
                "Column missing. Run in Supabase SQL Editor:\n"
                "ALTER TABLE ideal_predictions ADD COLUMN IF NOT EXISTS calculation_snapshot jsonb;"
            )
        raise


def reconstruct_one(
    ideal: Mapping[str, Any],
    *,
    model: gmt.TrainedModel,
    train_n: int,
    season_ids: Sequence[int],
    cfg_unused: Optional[gmt.ModelConfig] = None,
) -> BackfillRow:
    mid = int(ideal["match_id"])
    md = _date10(ideal.get("match_date"))
    settings = ideal.get("calculation_settings") if isinstance(ideal.get("calculation_settings"), Mapping) else {}
    saved = saved_1x2_probs(ideal.get("prediction_data"))
    base = BackfillRow(
        match_id=mid,
        match_date=md,
        league_id=str(ideal.get("league_id") or ""),
        league_name=str(ideal.get("league_name") or ""),
        season_id=int(ideal["season_id"]),
        season_label=str(ideal.get("season_label") or ""),
        home_team_id=int(ideal["home_team_id"]),
        away_team_id=int(ideal["away_team_id"]),
        home_team=str(ideal.get("home_team") or ""),
        away_team=str(ideal.get("away_team") or ""),
        saved_probs=list(saved or []),
        settings=dict(settings),
        snapshot=None,
        fit=None,
        status="error",
    )
    if not saved:
        base.status = "skip_no_probs"
        base.detail = "prediction_data has no 1X2 probabilities"
        return base
    if not md:
        base.status = "skip_no_date"
        base.detail = "match_date missing"
        return base

    neutral = bool(settings.get("neutralField") or settings.get("neutral"))
    derby = bool(settings.get("derby"))
    rot_adj = bool(settings.get("rotationAdjusted"))
    home_rot = str(settings.get("homeRotation") or "none")
    away_rot = str(settings.get("awayRotation") or "none")
    hid = str(base.home_team_id)
    aid = str(base.away_team_id)

    try:
        snap, fit = build_calculation_snapshot(
            model,
            home_id=hid,
            away_id=aid,
            saved_probs=saved,
            neutral=neutral,
            derby=derby,
            match_date=date.fromisoformat(md),
            home_rot=home_rot,
            away_rot=away_rot,
            rotation_adjusted=rot_adj,
            train_n=train_n,
            season_ids=season_ids,
        )
    except Exception as e:
        base.status = "error"
        base.detail = str(e)
        return base

    base.snapshot = snap
    base.fit = fit
    base.saved_probs = list(saved)
    if snap.get("replayOk"):
        base.status = "ok"
    else:
        base.status = "fit_weak"
        base.detail = str(snap.get("reason") or f"replayError={snap.get('replayError')}")
    return base


def run_backfill(
    *,
    dry_run: bool = True,
    missing_only: bool = True,
    refit_failed: bool = False,
    limit: Optional[int] = None,
    include_previous_season: bool = True,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Train causally per (league, cutoff), fit, optionally PATCH snapshot-only."""
    col_ok, col_msg = ensure_snapshot_column()
    ideals = fetch_ideals_for_backfill(
        missing_only=missing_only, refit_failed=refit_failed, limit=limit
    )
    cfg = load_train_config(config_path)
    results: List[BackfillRow] = []
    model_cache: Dict[Tuple[str, str], Tuple[Optional[gmt.TrainedModel], int, List[int]]] = {}

    # Group by league then cutoff for fewer trains.
    by_league: Dict[str, List[Dict[str, Any]]] = {}
    for row in ideals:
        by_league.setdefault(str(row.get("league_id") or ""), []).append(row)

    for league_id, rows in by_league.items():
        rows.sort(key=lambda r: (_date10(r.get("match_date")), int(r["match_id"])))
        for row in rows:
            cutoff = _date10(row.get("match_date"))
            cache_key = (league_id, cutoff)
            if cache_key not in model_cache:
                raw, causal_n, season_ids = load_causal_raw(
                    league_id=league_id,
                    league_name=str(row.get("league_name") or ""),
                    season_id=int(row["season_id"]),
                    season_label=str(row.get("season_label") or ""),
                    cutoff=cutoff,
                    include_previous_season=include_previous_season,
                )
                if len(raw) < 2:
                    model_cache[cache_key] = (None, causal_n, season_ids)
                else:
                    logger.info(
                        "train league=%s cutoff=%s raw=%s causal_rows=%s seasons=%s",
                        league_id,
                        cutoff,
                        len(raw),
                        causal_n,
                        season_ids,
                    )
                    prev_disable = logging.root.manager.disable
                    logging.disable(logging.WARNING)
                    try:
                        model, _prep = gmt.train_full_model(raw, cfg)
                    finally:
                        logging.disable(prev_disable)
                    model_cache[cache_key] = (model, len(raw), season_ids)

            model, train_n, season_ids = model_cache[cache_key]
            if model is None:
                results.append(
                    BackfillRow(
                        match_id=int(row["match_id"]),
                        match_date=cutoff,
                        league_id=league_id,
                        league_name=str(row.get("league_name") or ""),
                        season_id=int(row["season_id"]),
                        season_label=str(row.get("season_label") or ""),
                        home_team_id=int(row["home_team_id"]),
                        away_team_id=int(row["away_team_id"]),
                        home_team=str(row.get("home_team") or ""),
                        away_team=str(row.get("away_team") or ""),
                        saved_probs=saved_1x2_probs(row.get("prediction_data")) or [],
                        settings=dict(row.get("calculation_settings") or {}),
                        snapshot=None,
                        fit=None,
                        status="skip_insufficient_history",
                        detail=f"trainable matches before {cutoff}: {train_n}",
                    )
                )
                continue

            result = reconstruct_one(
                row, model=model, train_n=train_n, season_ids=season_ids
            )
            if (
                not dry_run
                and result.snapshot is not None
                and result.status in ("ok", "fit_weak")
            ):
                # Still write fit_weak snapshots: BT-5 ignores replayOk=false,
                # but storing the attempt documents fit quality.
                try:
                    patch_calculation_snapshot(result.match_id, result.snapshot)
                    result.detail = (result.detail + "; written").strip("; ")
                except Exception as e:
                    result.status = "write_error"
                    result.detail = str(e)
            results.append(result)
            if len(results) % 10 == 0 or result.status not in ("ok", "fit_weak"):
                logger.warning(
                    "progress %s/%s last=%s status=%s fitError=%s",
                    len(results),
                    len(ideals),
                    result.match_id,
                    result.status,
                    result.fit.error if result.fit else None,
                )

    def _errs(rows: Iterable[BackfillRow]) -> List[float]:
        return [r.fit.error for r in rows if r.fit is not None]

    ok = [r for r in results if r.status == "ok"]
    weak = [r for r in results if r.status == "fit_weak"]
    errors = _errs(results)
    summary = {
        "columnOk": col_ok,
        "columnMessage": col_msg,
        "dryRun": dry_run,
        "candidates": len(ideals),
        "processed": len(results),
        "okReplay": len(ok),
        "fitWeak": len(weak),
        "skipped": sum(1 for r in results if r.status.startswith("skip_")),
        "errors": sum(1 for r in results if r.status in ("error", "write_error")),
        "trains": len(model_cache),
        "fitError": {
            "n": len(errors),
            "mean": (sum(errors) / len(errors)) if errors else None,
            "max": max(errors) if errors else None,
            "p50": sorted(errors)[len(errors) // 2] if errors else None,
            "underTol": sum(1 for e in errors if e < REPLAY_TOL),
        },
        "rows": [
            {
                "matchId": r.match_id,
                "matchDate": r.match_date,
                "league": r.league_name,
                "home": r.home_team,
                "away": r.away_team,
                "status": r.status,
                "baseError": r.fit.base_error if r.fit else None,
                "fitError": r.fit.error if r.fit else None,
                "homeDelta": r.fit.home_delta if r.fit else None,
                "awayDelta": r.fit.away_delta if r.fit else None,
                "replayOk": (r.snapshot or {}).get("replayOk") if r.snapshot else None,
                "detail": r.detail,
            }
            for r in results
        ],
    }
    return summary
