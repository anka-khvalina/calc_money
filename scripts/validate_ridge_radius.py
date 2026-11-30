#!/usr/bin/env python3
"""Validate Ridge odds-bracket radius (±2 pp) vs data-driven radii.

Read-only: loads v_matches_full + ideal_predictions via existing helpers.
Fixes a per-league match sample, splits visible/holdout by date, fits radii
on visible residuals only, evaluates holdout with chronological Ridge centers.

Usage:
  python3 scripts/validate_ridge_radius.py
  python3 scripts/validate_ridge_radius.py --out experiments/ridge_radius_validation
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import ideal_predictions as ip  # noqa: E402
import trends as tr  # noqa: E402

OUTCOMES = ("HOME", "DRAW", "AWAY")
OUTCOME_IDX = {"HOME": 0, "DRAW": 1, "AWAY": 2}
OUTCOME_RU = {"HOME": "П1", "DRAW": "X", "AWAY": "П2"}

HIT_TARGET = 0.80
FIXED_EPS = tr.EPS_DEFAULT  # 0.02 = ±2 pp
MAX_SAMPLE = 30
MIN_TEAM_VISIBLE_MATCHES = 4  # team-aware radius; else league/global
MIN_BUCKET_N = 5  # min residuals to trust a data-driven radius bucket

# Prefer mix: clear favorite if max(p1,p2) >= this; close if |p1-p2| <= this
FAV_THRESH = 0.55
CLOSE_THRESH = 0.08

LEAGUES = [
    ("0e928134-ae08-48fd-8d2c-3539a994b054", "Bundesliga"),
    ("8a33ea15-b5e2-4962-8196-a31c8b9fa8fe", "La Liga"),
    ("f89e6854-2836-4540-9d82-b3ff4019dc6a", "Ligue 1"),
    ("2613ee27-7e8d-4d18-bd5e-e3f525121848", "Premier League"),
    ("c95e9c68-5679-41ca-ac92-b5b3975bfb02", "Serie A"),
]


@dataclass
class EligibleMatch:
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
    derby: Optional[int]
    neutral: Optional[int]
    p_o: Tuple[float, float, float]
    p_m: Tuple[float, float, float]
    e: Tuple[float, float, float]
    fav_max: float
    close_gap: float
    kind: str  # favorite | close | other


@dataclass
class ResidualObs:
    match_id: int
    match_date: str
    league_id: str
    league_name: str
    outcome: str
    e_true: float
    e_hat: float
    resid: float
    abs_resid: float
    p_o: float
    p_level: str
    home_team_id: int
    away_team_id: int
    home_team: str
    away_team: str
    split: str  # visible | holdout
    n_train: int


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _p_level(p: float) -> str:
    if p < 0.25:
        return "low_<25%"
    if p < 0.45:
        return "mid_25-45%"
    return "high_>=45%"


def _classify(p_o: Tuple[float, float, float]) -> Tuple[float, float, str]:
    fav = max(p_o[0], p_o[2])
    gap = abs(p_o[0] - p_o[2])
    if fav >= FAV_THRESH:
        kind = "favorite"
    elif gap <= CLOSE_THRESH:
        kind = "close"
    else:
        kind = "other"
    return fav, gap, kind


def load_eligible(league_id: str, league_name: str) -> Tuple[List[EligibleMatch], Dict[str, Any]]:
    season_id, season_label = ip.current_season_for_league(league_id)
    meta: Dict[str, Any] = {
        "leagueId": league_id,
        "leagueName": league_name,
        "seasonId": season_id,
        "seasonLabel": season_label,
    }
    if season_id is None:
        return [], {**meta, "error": "no current season"}
    matches = tr.fetch_season_matches(league_id, int(season_id))
    with_close = [m for m in matches if tr.extract_market_1x2(m) is not None]
    ideals = tr.fetch_ideals_by_match_ids([int(m["match_id"]) for m in with_close])
    rows: List[EligibleMatch] = []
    for m in with_close:
        mid = int(m["match_id"])
        ideal = ideals.get(mid)
        if not ideal:
            continue
        our = tr.extract_our_1x2(ideal.get("prediction_data") or {})
        if our is None:
            continue
        mkt = tr.extract_market_1x2(m)
        if mkt is None:
            continue
        p_o = (float(our[0]), float(our[1]), float(our[2]))
        p_m = (float(mkt[0]), float(mkt[1]), float(mkt[2]))
        e = (p_o[0] - p_m[0], p_o[1] - p_m[1], p_o[2] - p_m[2])
        fav, gap, kind = _classify(p_o)
        rows.append(
            EligibleMatch(
                match_id=mid,
                match_date=tr._date_str(m.get("match_date")),
                league_id=league_id,
                league_name=str(m.get("league_name") or league_name),
                season_id=int(season_id),
                season_label=str(season_label or m.get("season_label") or ""),
                home_team_id=int(m["home_team_id"]),
                away_team_id=int(m["away_team_id"]),
                home_team=str(m.get("home_team") or ""),
                away_team=str(m.get("away_team") or ""),
                derby=tr.derby_flag(m),
                neutral=tr.neutral_flag(m),
                p_o=p_o,
                p_m=p_m,
                e=e,
                fav_max=fav,
                close_gap=gap,
                kind=kind,
            )
        )
    rows.sort(key=lambda r: (r.match_date, r.match_id))
    meta.update(
        {
            "seasonMatches": len(matches),
            "closing1x2": len(with_close),
            "eligibleIdeal": len(rows),
        }
    )
    return rows, meta


def select_sample(eligible: Sequence[EligibleMatch], max_n: int = MAX_SAMPLE) -> List[EligibleMatch]:
    """Fix sample before scoring: prefer mix of favorites and close games, then fill."""
    if len(eligible) <= max_n:
        return list(eligible)
    favs = [r for r in eligible if r.kind == "favorite"]
    close = [r for r in eligible if r.kind == "close"]
    other = [r for r in eligible if r.kind == "other"]
    # take evenly from ends+middle of date-ordered lists for diversity
    target_fav = max(1, max_n // 3)
    target_close = max(1, max_n // 3)
    picked: List[EligibleMatch] = []
    seen = set()

    def take(pool: List[EligibleMatch], n: int) -> None:
        if n <= 0 or not pool:
            return
        if len(pool) <= n:
            for r in pool:
                if r.match_id not in seen:
                    picked.append(r)
                    seen.add(r.match_id)
            return
        # stride through date-ordered pool
        idxs = np.linspace(0, len(pool) - 1, n, dtype=int)
        for i in idxs:
            r = pool[int(i)]
            if r.match_id not in seen:
                picked.append(r)
                seen.add(r.match_id)

    take(favs, target_fav)
    take(close, target_close)
    remain = max_n - len(picked)
    rest = [r for r in eligible if r.match_id not in seen]
    # prefer leftover favorites/close then others, still date-spread
    rest_pref = [r for r in rest if r.kind in ("favorite", "close")] + [
        r for r in rest if r.kind == "other"
    ]
    take(rest_pref, remain)
    # if still short (duplicates from linspace), fill chronologically
    if len(picked) < max_n:
        for r in eligible:
            if r.match_id not in seen:
                picked.append(r)
                seen.add(r.match_id)
            if len(picked) >= max_n:
                break
    picked.sort(key=lambda r: (r.match_date, r.match_id))
    return picked[:max_n]


def split_visible_holdout(sample: Sequence[EligibleMatch]) -> Tuple[List[EligibleMatch], List[EligibleMatch]]:
    """Earlier = visible (radius fit), later = holdout. Aim ~20/10 when n≈30."""
    n = len(sample)
    if n < 3:
        return list(sample), []
    # target holdout ≈ 1/3, at least 1, at most 10; visible the rest (cap visible intent 20 when large)
    hold_n = min(10, max(1, n // 3))
    vis_n = n - hold_n
    # if we have plenty, prefer classic 20/10
    if n >= 30:
        vis_n, hold_n = 20, 10
    visible = list(sample[:vis_n])
    holdout = list(sample[vis_n:])
    return visible, holdout


def _rows_to_dataset(
    league_id: str,
    season_id: int,
    season_label: str,
    league_name: str,
    history: Sequence[EligibleMatch],
) -> tr.Dataset:
    """Build Dataset from already-loaded eligible rows (no extra DB reads)."""
    train_rows: List[tr.TrainRow] = []
    names: Dict[int, str] = {}
    for r in history:
        names[r.home_team_id] = r.home_team
        names[r.away_team_id] = r.away_team
        train_rows.append(
            tr.TrainRow(
                match_id=r.match_id,
                match_date=r.match_date,
                home_team_id=r.home_team_id,
                away_team_id=r.away_team_id,
                home_team=r.home_team,
                away_team=r.away_team,
                derby=r.derby,
                neutral=r.neutral,
                p_o=r.p_o,
                p_m=r.p_m,
                k_o=(1.0 / r.p_o[0], 1.0 / r.p_o[1], 1.0 / r.p_o[2]),
                k_m=(1.0 / r.p_m[0], 1.0 / r.p_m[1], 1.0 / r.p_m[2]),
                e=r.e,
                s=r.e[0] - r.e[2],
                d=r.e[1],
            )
        )
    return tr.Dataset(
        season_id=int(season_id),
        season_label=season_label,
        league_id=league_id,
        league_name=league_name,
        rows=train_rows,
        excluded=[],
        team_ids=sorted(names.keys()),
        team_names=names,
    )


def predict_e_hat(
    history: Sequence[EligibleMatch],
    target: EligibleMatch,
) -> Optional[Tuple[Tuple[float, float, float], int]]:
    """Ridge ê for target using only chronological history before the match."""
    if len(history) < 2:
        return None
    ds = _rows_to_dataset(
        target.league_id,
        target.season_id,
        target.season_label,
        target.league_name,
        history,
    )
    try:
        fit = tr.fit_ridge(ds)
    except tr.TrendsError:
        return None
    except Exception:
        return None
    derby = bool(target.derby == 1)
    neutral = bool(target.neutral == 1)
    zs, zd = tr.context_features(
        home_id=target.home_team_id,
        away_id=target.away_team_id,
        team_ids=fit.team_ids,
        derby=derby,
        neutral=neutral,
    )
    if zs.size != fit.coef_s.size:
        if zs.size < fit.coef_s.size:
            zs = np.pad(zs, (0, fit.coef_s.size - zs.size))
            zd = np.pad(zd, (0, fit.coef_d.size - zd.size))
        else:
            zs = zs[: fit.coef_s.size]
            zd = zd[: fit.coef_d.size]
    s_hat, d_hat = tr._predict_mean(fit, zs, zd)
    e_hat = tr.restore_e(s_hat, d_hat)
    return e_hat, fit.n_train


def residuals_for_split(
    *,
    all_eligible_chrono: Sequence[EligibleMatch],
    targets: Sequence[EligibleMatch],
    holdout_ids: set,
    split: str,
) -> List[ResidualObs]:
    """For each target: train on eligible matches before it, excluding ALL holdout ids from history.

    Holdout never enters training (radius fit or holdout eval history), matching
    'holdout not yet in history' + 'holdout must not enter radius fitting'.
    Visible targets may use earlier visible (+ other non-sample eligible) only.
    """
    by_id = {r.match_id: r for r in all_eligible_chrono}
    out: List[ResidualObs] = []
    for t in targets:
        hist = [
            r
            for r in all_eligible_chrono
            if r.match_id not in holdout_ids
            and r.match_id != t.match_id
            and (
                r.match_date < t.match_date
                or (r.match_date == t.match_date and r.match_id < t.match_id)
            )
        ]
        pred = predict_e_hat(hist, t)
        if pred is None:
            continue
        e_hat, n_train = pred
        for oc in OUTCOMES:
            i = OUTCOME_IDX[oc]
            resid = t.e[i] - e_hat[i]
            out.append(
                ResidualObs(
                    match_id=t.match_id,
                    match_date=t.match_date,
                    league_id=t.league_id,
                    league_name=t.league_name,
                    outcome=oc,
                    e_true=t.e[i],
                    e_hat=e_hat[i],
                    resid=resid,
                    abs_resid=abs(resid),
                    p_o=t.p_o[i],
                    p_level=_p_level(t.p_o[i]),
                    home_team_id=t.home_team_id,
                    away_team_id=t.away_team_id,
                    home_team=t.home_team,
                    away_team=t.away_team,
                    split=split,
                    n_train=n_train,
                )
            )
    return out


def quantile_radius(abs_resids: Sequence[float], hit_target: float = HIT_TARGET) -> Optional[float]:
    if not abs_resids:
        return None
    # 80% hit ≈ 80th percentile of |resid| on the fitting split
    arr = np.asarray(sorted(abs_resids), dtype=float)
    try:
        q = float(np.quantile(arr, hit_target, method="higher"))
    except TypeError:
        q = float(np.quantile(arr, hit_target))
    return max(q, 1e-6)


def fit_radius_tables(visible_obs: Sequence[ResidualObs]) -> Dict[str, Any]:
    """Build global / league / outcome / p-level / team radius tables from visible only."""
    abs_all = [o.abs_resid for o in visible_obs]
    global_r = quantile_radius(abs_all)

    by_league: Dict[str, List[float]] = defaultdict(list)
    by_league_oc: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    by_league_oc_pl: Dict[Tuple[str, str, str], List[float]] = defaultdict(list)
    by_team_oc: Dict[Tuple[str, int, str], List[float]] = defaultdict(list)
    team_match_ids: Dict[Tuple[str, int], set] = defaultdict(set)

    for o in visible_obs:
        by_league[o.league_id].append(o.abs_resid)
        by_league_oc[(o.league_id, o.outcome)].append(o.abs_resid)
        by_league_oc_pl[(o.league_id, o.outcome, o.p_level)].append(o.abs_resid)
        for tid in (o.home_team_id, o.away_team_id):
            by_team_oc[(o.league_id, tid, o.outcome)].append(o.abs_resid)
            team_match_ids[(o.league_id, tid)].add(o.match_id)

    league_r = {
        lid: quantile_radius(vs)
        for lid, vs in by_league.items()
        if len(vs) >= MIN_BUCKET_N
    }
    league_oc_r = {
        f"{lid}|{oc}": quantile_radius(vs)
        for (lid, oc), vs in by_league_oc.items()
        if len(vs) >= MIN_BUCKET_N
    }
    league_oc_pl_r = {
        f"{lid}|{oc}|{pl}": quantile_radius(vs)
        for (lid, oc, pl), vs in by_league_oc_pl.items()
        if len(vs) >= MIN_BUCKET_N
    }
    team_r = {}
    team_meta = {}
    for (lid, tid, oc), vs in by_team_oc.items():
        n_matches = len(team_match_ids[(lid, tid)])
        team_meta[f"{lid}|{tid}"] = n_matches
        if n_matches >= MIN_TEAM_VISIBLE_MATCHES and len(vs) >= MIN_BUCKET_N:
            team_r[f"{lid}|{tid}|{oc}"] = quantile_radius(vs)

    return {
        "hitTarget": HIT_TARGET,
        "global": global_r,
        "league": league_r,
        "leagueOutcome": league_oc_r,
        "leagueOutcomePLevel": league_oc_pl_r,
        "teamOutcome": team_r,
        "teamVisibleMatches": team_meta,
        "visibleN": len(visible_obs),
        "visibleAbsResidSummary": _summ(abs_all),
    }


def resolve_eps(
    o: ResidualObs,
    *,
    variant: str,
    tables: Mapping[str, Any],
) -> Tuple[float, str]:
    """Return (eps, source_tag). Center is always ê; only width changes."""
    if variant == "fixed_2pp":
        return FIXED_EPS, "fixed_±2pp"

    # data-driven league/outcome (+ optional p-level)
    if variant == "data_league_outcome":
        key_pl = f"{o.league_id}|{o.outcome}|{o.p_level}"
        pl_map = tables.get("leagueOutcomePLevel") or {}
        if key_pl in pl_map and pl_map[key_pl] is not None:
            return float(pl_map[key_pl]), f"league+outcome+p_level:{o.p_level}"
        key = f"{o.league_id}|{o.outcome}"
        lo = tables.get("leagueOutcome") or {}
        if key in lo and lo[key] is not None:
            return float(lo[key]), "league+outcome"
        lg = tables.get("league") or {}
        if o.league_id in lg and lg[o.league_id] is not None:
            return float(lg[o.league_id]), "league"
        g = tables.get("global")
        if g is not None:
            return float(g), "global"
        return FIXED_EPS, "fallback_fixed"

    # team-aware with fallbacks
    if variant == "data_team_aware":
        team_map = tables.get("teamOutcome") or {}
        team_n = tables.get("teamVisibleMatches") or {}
        # use max of home/away team radii if both available (conservative = wider)
        candidates = []
        for tid in (o.home_team_id, o.away_team_id):
            k = f"{o.league_id}|{tid}|{o.outcome}"
            if k in team_map and team_map[k] is not None:
                candidates.append((float(team_map[k]), f"team:{tid}"))
        if candidates:
            # wider of the two (safer for hit-rate target)
            eps, tag = max(candidates, key=lambda x: x[0])
            return eps, tag
        # fall back to league/outcome then global
        key = f"{o.league_id}|{o.outcome}"
        lo = tables.get("leagueOutcome") or {}
        if key in lo and lo[key] is not None:
            return float(lo[key]), "fallback_league+outcome"
        lg = tables.get("league") or {}
        if o.league_id in lg and lg[o.league_id] is not None:
            return float(lg[o.league_id]), "fallback_league"
        g = tables.get("global")
        if g is not None:
            return float(g), "fallback_global"
        return FIXED_EPS, "fallback_fixed"

    raise ValueError(f"unknown variant {variant}")


def _summ(xs: Sequence[float]) -> Dict[str, Any]:
    if not xs:
        return {"n": 0}
    a = np.asarray(xs, dtype=float)
    return {
        "n": int(a.size),
        "mean": float(np.mean(a)),
        "median": float(np.median(a)),
        "p80": float(np.quantile(a, 0.8)),
        "p90": float(np.quantile(a, 0.9)),
        "max": float(np.max(a)),
    }


def evaluate_variant(
    holdout_obs: Sequence[ResidualObs],
    *,
    variant: str,
    tables: Mapping[str, Any],
) -> Dict[str, Any]:
    hits = []
    widths_pp = []
    details = []
    by_league: Dict[str, List[bool]] = defaultdict(list)
    by_league_w: Dict[str, List[float]] = defaultdict(list)
    by_oc: Dict[str, List[bool]] = defaultdict(list)
    by_oc_w: Dict[str, List[float]] = defaultdict(list)
    by_league_oc: Dict[str, List[bool]] = defaultdict(list)
    by_team: Dict[str, List[bool]] = defaultdict(list)
    by_team_w: Dict[str, List[float]] = defaultdict(list)
    source_counts: Dict[str, int] = defaultdict(int)

    for o in holdout_obs:
        eps, src = resolve_eps(o, variant=variant, tables=tables)
        source_counts[src] += 1
        hit = o.abs_resid <= eps + 1e-12
        width_pp = 2.0 * eps * 100.0  # full bracket width in pp
        hits.append(hit)
        widths_pp.append(width_pp)
        by_league[o.league_name].append(hit)
        by_league_w[o.league_name].append(width_pp)
        by_oc[o.outcome].append(hit)
        by_oc_w[o.outcome].append(width_pp)
        by_league_oc[f"{o.league_name}|{OUTCOME_RU[o.outcome]}"].append(hit)
        for tid, tname in (
            (o.home_team_id, o.home_team),
            (o.away_team_id, o.away_team),
        ):
            key = f"{o.league_name}|{tname}"
            by_team[key].append(hit)
            by_team_w[key].append(width_pp)
        details.append(
            {
                "matchId": o.match_id,
                "date": o.match_date,
                "league": o.league_name,
                "outcome": o.outcome,
                "absResidPp": round(o.abs_resid * 100, 3),
                "epsPp": round(eps * 100, 3),
                "widthPp": round(width_pp, 3),
                "hit": hit,
                "source": src,
                "pLevel": o.p_level,
                "nTrain": o.n_train,
            }
        )

    def rate(flags: Sequence[bool]) -> Optional[float]:
        return float(sum(flags) / len(flags)) if flags else None

    return {
        "variant": variant,
        "n": len(hits),
        "hitRate": rate(hits),
        "meanWidthPp": float(np.mean(widths_pp)) if widths_pp else None,
        "medianWidthPp": float(np.median(widths_pp)) if widths_pp else None,
        "sourceCounts": dict(source_counts),
        "byLeague": {
            k: {
                "n": len(v),
                "hitRate": rate(v),
                "meanWidthPp": float(np.mean(by_league_w[k])),
            }
            for k, v in sorted(by_league.items())
        },
        "byOutcome": {
            OUTCOME_RU[k]: {
                "n": len(v),
                "hitRate": rate(v),
                "meanWidthPp": float(np.mean(by_oc_w[k])),
            }
            for k, v in sorted(by_oc.items())
        },
        "byLeagueOutcome": {
            k: {"n": len(v), "hitRate": rate(v)} for k, v in sorted(by_league_oc.items())
        },
        "byTeam": {
            k: {
                "n": len(v),
                "hitRate": rate(v),
                "meanWidthPp": float(np.mean(by_team_w[k])),
            }
            for k, v in sorted(by_team.items())
            if len(v) >= 6  # 6 outcome-obs ≈ 2+ matches
        },
        "details": details,
    }


def visible_diagnostics(visible_obs: Sequence[ResidualObs]) -> Dict[str, Any]:
    """Where would fixed ±2pp already hit 80% on visible?"""
    by_league_oc: Dict[str, List[float]] = defaultdict(list)
    for o in visible_obs:
        by_league_oc[f"{o.league_name}|{OUTCOME_RU[o.outcome]}"].append(o.abs_resid)
    out = {}
    for k, xs in sorted(by_league_oc.items()):
        hit2 = sum(1 for x in xs if x <= FIXED_EPS) / len(xs)
        need = quantile_radius(xs)
        out[k] = {
            "n": len(xs),
            "hitRateAt2pp": hit2,
            "epsPpFor80": None if need is None else round(need * 100, 2),
            "fixedOkFor80": hit2 >= HIT_TARGET - 1e-9,
            "thin": len(xs) < MIN_BUCKET_N,
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--out",
        type=Path,
        default=ROOT / "experiments" / "ridge_radius_validation",
        help="Output directory for fixed sample + metrics JSON",
    )
    ap.add_argument("--max-sample", type=int, default=MAX_SAMPLE)
    args = ap.parse_args()
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    print("Ridge radius validation (read-only DB)", flush=True)
    print(f"fixed ε={FIXED_EPS} (±{FIXED_EPS*100:.0f} pp), hit target={HIT_TARGET:.0%}", flush=True)

    sample_doc: Dict[str, Any] = {
        "createdAt": _utc_now(),
        "rules": {
            "maxPerLeague": args.max_sample,
            "preferMix": {"favoriteMaxP": FAV_THRESH, "closeGap": CLOSE_THRESH},
            "split": "earlier≈2/3 visible (radius fit), later≈1/3 holdout (eval); classic 20/10 when n≥30",
            "holdoutExcludedFromAllTraining": True,
            "probabilities": "1X2 without margin (ideal probability; market proportional 1/K)",
        },
        "leagues": {},
    }

    all_visible_obs: List[ResidualObs] = []
    all_holdout_obs: List[ResidualObs] = []
    league_summaries = []

    for lid, lname in LEAGUES:
        print(f"\n=== {lname} ===", flush=True)
        eligible, meta = load_eligible(lid, lname)
        print(
            f"season={meta.get('seasonLabel')} eligible={meta.get('eligibleIdeal')} "
            f"(closing={meta.get('closing1x2')}/{meta.get('seasonMatches')})",
            flush=True,
        )
        sample = select_sample(eligible, max_n=args.max_sample)
        visible, holdout = split_visible_holdout(sample)
        holdout_ids = {r.match_id for r in holdout}
        # Freeze sample list BEFORE any scoring metrics beyond selection
        sample_doc["leagues"][lname] = {
            **meta,
            "sampleSize": len(sample),
            "visibleN": len(visible),
            "holdoutN": len(holdout),
            "kindCounts": {
                "favorite": sum(1 for r in sample if r.kind == "favorite"),
                "close": sum(1 for r in sample if r.kind == "close"),
                "other": sum(1 for r in sample if r.kind == "other"),
            },
            "visibleIds": [r.match_id for r in visible],
            "holdoutIds": [r.match_id for r in holdout],
            "sample": [
                {
                    "matchId": r.match_id,
                    "date": r.match_date,
                    "home": r.home_team,
                    "away": r.away_team,
                    "kind": r.kind,
                    "split": "visible" if r.match_id not in holdout_ids else "holdout",
                    "pO": [round(x, 4) for x in r.p_o],
                    "pM": [round(x, 4) for x in r.p_m],
                }
                for r in sample
            ],
        }
        print(
            f"sample={len(sample)} visible={len(visible)} holdout={len(holdout)} "
            f"kinds={sample_doc['leagues'][lname]['kindCounts']}",
            flush=True,
        )

        v_obs = residuals_for_split(
            all_eligible_chrono=eligible,
            targets=visible,
            holdout_ids=holdout_ids,
            split="visible",
        )
        h_obs = residuals_for_split(
            all_eligible_chrono=eligible,
            targets=holdout,
            holdout_ids=holdout_ids,
            split="holdout",
        )
        print(f"residual obs: visible={len(v_obs)} holdout={len(h_obs)}", flush=True)
        all_visible_obs.extend(v_obs)
        all_holdout_obs.extend(h_obs)
        league_summaries.append(
            {
                "league": lname,
                "eligible": meta.get("eligibleIdeal"),
                "sample": len(sample),
                "visible": len(visible),
                "holdout": len(holdout),
                "visibleObs": len(v_obs),
                "holdoutObs": len(h_obs),
            }
        )

    # Freeze sample file before aggregating results (already written structurally)
    sample_path = out_dir / "fixed_sample.json"
    sample_path.write_text(json.dumps(sample_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nFixed sample written: {sample_path}", flush=True)

    tables = fit_radius_tables(all_visible_obs)
    # also per-league tables already inside; attach readable eps pp
    tables_pp = {
        "hitTarget": tables["hitTarget"],
        "globalPp": None if tables["global"] is None else round(tables["global"] * 100, 2),
        "leaguePp": {k: round(v * 100, 2) for k, v in (tables["league"] or {}).items() if v is not None},
        "leagueOutcomePp": {
            k: round(v * 100, 2) for k, v in (tables["leagueOutcome"] or {}).items() if v is not None
        },
        "teamOutcomePp": {
            k: round(v * 100, 2) for k, v in (tables["teamOutcome"] or {}).items() if v is not None
        },
        "teamVisibleMatches": tables["teamVisibleMatches"],
        "visibleAbsResidSummaryPp": {
            **{kk: (round(vv * 100, 2) if isinstance(vv, float) else vv) for kk, vv in tables["visibleAbsResidSummary"].items()}
        },
    }

    vis_diag = visible_diagnostics(all_visible_obs)

    variants = ["fixed_2pp", "data_league_outcome", "data_team_aware"]
    results = {}
    for v in variants:
        results[v] = evaluate_variant(all_holdout_obs, variant=v, tables=tables)
        hr = results[v]["hitRate"]
        mw = results[v]["meanWidthPp"]
        print(
            f"{v}: n={results[v]['n']} hitRate={None if hr is None else f'{hr:.1%}'} "
            f"meanWidthPp={None if mw is None else f'{mw:.2f}'}",
            flush=True,
        )

    report = {
        "createdAt": _utc_now(),
        "config": {
            "fixedEps": FIXED_EPS,
            "hitTarget": HIT_TARGET,
            "minTeamVisibleMatches": MIN_TEAM_VISIBLE_MATCHES,
            "minBucketN": MIN_BUCKET_N,
            "maxSample": args.max_sample,
        },
        "leagueSummaries": league_summaries,
        "radiusTables": tables,
        "radiusTablesPp": tables_pp,
        "visibleDiagnosticsAt2pp": vis_diag,
        "holdoutResults": {
            k: {kk: vv for kk, vv in res.items() if kk != "details"} for k, res in results.items()
        },
        "holdoutDetails": {k: res["details"] for k, res in results.items()},
    }
    metrics_path = out_dir / "metrics.json"
    metrics_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Metrics written: {metrics_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
