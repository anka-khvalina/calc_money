#!/usr/bin/env python3
"""Compare Ridge (R) vs Bayesian (B) point adjustments vs closing.

Read-only. Same saved ideal forecast for base / R / B; chronological history only.
No product/UI changes.

Usage:
  python3 scripts/compare_r_b_point.py
  python3 scripts/compare_r_b_point.py --out experiments/r_vs_b_point
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import ideal_predictions as ip  # noqa: E402
import trends as tr  # noqa: E402

OUTCOMES = ("HOME", "DRAW", "AWAY")
OUTCOME_RU = {"HOME": "П1", "DRAW": "X", "AWAY": "П2"}
MAX_EVAL = 20
MIN_PRIOR = 6  # eligible matches before target required to score
STRONG_PP = 3.0  # |R−B| ≥ 3 pp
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
    kind: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _classify(p_o: Tuple[float, float, float]) -> str:
    fav = max(p_o[0], p_o[2])
    gap = abs(p_o[0] - p_o[2])
    if fav >= FAV_THRESH:
        return "favorite"
    if gap <= CLOSE_THRESH:
        return "close"
    return "other"


def _pp(x: float) -> float:
    return round(x * 100.0, 2)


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
                kind=_classify(p_o),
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


def select_eval_matches(
    eligible: Sequence[EligibleMatch],
    *,
    max_n: int = MAX_EVAL,
    min_prior: int = MIN_PRIOR,
) -> List[EligibleMatch]:
    """Fix eval list before scoring.

    Rules (frozen):
    1. Chronological eligible with ideal + closing.
    2. Only matches with ≥ min_prior earlier eligible (walk-forward feasible).
    3. Prefer mix favorite / close / other via stride sampling.
    4. Cap at max_n; if fewer candidates, take all.
    """
    candidates: List[EligibleMatch] = []
    for i, r in enumerate(eligible):
        prior = sum(
            1
            for j in range(i)
            if eligible[j].match_date < r.match_date
            or (eligible[j].match_date == r.match_date and eligible[j].match_id < r.match_id)
        )
        if prior >= min_prior:
            candidates.append(r)
    if len(candidates) <= max_n:
        return list(candidates)

    favs = [r for r in candidates if r.kind == "favorite"]
    close = [r for r in candidates if r.kind == "close"]
    other = [r for r in candidates if r.kind == "other"]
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
        idxs = np.linspace(0, len(pool) - 1, n, dtype=int)
        for i in idxs:
            r = pool[int(i)]
            if r.match_id not in seen:
                picked.append(r)
                seen.add(r.match_id)

    take(favs, max(1, max_n // 3))
    take(close, max(1, max_n // 3))
    take(other, max_n - len(picked))
    if len(picked) < max_n:
        for r in candidates:
            if r.match_id not in seen:
                picked.append(r)
                seen.add(r.match_id)
            if len(picked) >= max_n:
                break
    picked.sort(key=lambda r: (r.match_date, r.match_id))
    return picked[:max_n]


def _to_dataset(history: Sequence[EligibleMatch], target: EligibleMatch) -> tr.Dataset:
    names: Dict[int, str] = {}
    rows: List[tr.TrainRow] = []
    for r in history:
        names[r.home_team_id] = r.home_team
        names[r.away_team_id] = r.away_team
        rows.append(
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
        season_id=target.season_id,
        season_label=target.season_label,
        league_id=target.league_id,
        league_name=target.league_name,
        rows=rows,
        excluded=[],
        team_ids=sorted(names.keys()),
        team_names=names,
    )


def _align_features(fit: tr.FitBundle, target: EligibleMatch) -> Tuple[np.ndarray, np.ndarray]:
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
    return zs, zd


def predict_point_biases(
    history: Sequence[EligibleMatch],
    target: EligibleMatch,
) -> Optional[Dict[str, Any]]:
    """Return point ê for Ridge and Bayes using only prior history."""
    if len(history) < 2:
        return None
    ds = _to_dataset(history, target)
    try:
        fit_r = tr.fit_ridge(ds)
        fit_b = tr.fit_bayes_gaussian(ds)
    except tr.TrendsError:
        return None
    except Exception:
        return None

    zs_r, zd_r = _align_features(fit_r, target)
    s_r, d_r = tr._predict_mean(fit_r, zs_r, zd_r)
    e_r = tr.restore_e(s_r, d_r)

    zs_b, zd_b = _align_features(fit_b, target)
    # Bayes point = posterior mean of μ (not predictive residual)
    if fit_b.cov_s is None or fit_b.cov_d is None:
        return None
    rng = np.random.default_rng(42)
    e1s, exs, e2s = tr._bayes_samples(fit_b, zs_b, zd_b, predictive=False, rng=rng)
    e_b = (float(np.mean(e1s)), float(np.mean(exs)), float(np.mean(e2s)))

    return {
        "eR": e_r,
        "eB": e_b,
        "nTrain": fit_r.n_train,
        "nTrainB": fit_b.n_train,
    }


def _mae3(err: Sequence[float]) -> float:
    return float(np.mean(err))


def analyze_match(target: EligibleMatch, pred: Dict[str, Any]) -> Dict[str, Any]:
    e_r = pred["eR"]
    e_b = pred["eB"]
    # point recommendation = p_O − ê  (market-aligned probability)
    p_r = tuple(target.p_o[i] - e_r[i] for i in range(3))
    p_b = tuple(target.p_o[i] - e_b[i] for i in range(3))

    abs_base = [abs(target.p_o[i] - target.p_m[i]) for i in range(3)]
    abs_r = [abs(p_r[i] - target.p_m[i]) for i in range(3)]
    abs_b = [abs(p_b[i] - target.p_m[i]) for i in range(3)]

    outcomes = []
    for i, oc in enumerate(OUTCOMES):
        base_p, r_p, b_p, close_p = target.p_o[i], p_r[i], p_b[i], target.p_m[i]
        eb, er, eby = abs_base[i], abs_r[i], abs_b[i]
        rb_gap_pp = abs(r_p - b_p) * 100.0
        strong = rb_gap_pp >= STRONG_PP - 1e-9

        def move_stats(p_adj: float) -> Dict[str, bool]:
            # right way toward closing; overshoot past closing
            need = close_p - base_p
            moved = p_adj - base_p
            right = need * moved > 0
            # overshoot: started one side of close, ended other side, and moved toward it
            overshoot = right and (base_p - close_p) * (p_adj - close_p) < 0
            closer = abs(p_adj - close_p) + 1e-15 < abs(base_p - close_p)
            worse = abs(p_adj - close_p) > abs(base_p - close_p) + 1e-15
            return {"rightWay": right, "overshoot": overshoot, "closerThanBase": closer, "worseThanBase": worse}

        mr = move_stats(r_p)
        mb = move_stats(b_p)
        closer_model = "tie"
        if er + 1e-15 < eby:
            closer_model = "R"
        elif eby + 1e-15 < er:
            closer_model = "B"

        outcomes.append(
            {
                "outcome": oc,
                "outcomeRu": OUTCOME_RU[oc],
                "basePp": _pp(base_p),
                "rPp": _pp(r_p),
                "bPp": _pp(b_p),
                "closingPp": _pp(close_p),
                "absErrBasePp": _pp(eb),
                "absErrRPp": _pp(er),
                "absErrBPp": _pp(eby),
                "eHatRPp": _pp(e_r[i]),
                "eHatBPp": _pp(e_b[i]),
                "absRBPp": round(rb_gap_pp, 2),
                "strongDisagreement": strong,
                "closerModel": closer_model,
                "R": mr,
                "B": mb,
            }
        )

    mae_base = _mae3(abs_base) * 100.0
    mae_r = _mae3(abs_r) * 100.0
    mae_b = _mae3(abs_b) * 100.0
    match_winner = "tie"
    if mae_r + 1e-9 < mae_b and mae_r + 1e-9 < mae_base:
        match_winner = "R"
    elif mae_b + 1e-9 < mae_r and mae_b + 1e-9 < mae_base:
        match_winner = "B"
    elif mae_base + 1e-9 < mae_r and mae_base + 1e-9 < mae_b:
        match_winner = "base"
    elif mae_r + 1e-9 < mae_b:
        match_winner = "R_over_B"
    elif mae_b + 1e-9 < mae_r:
        match_winner = "B_over_R"

    r_vs_b = "tie"
    if mae_r + 1e-9 < mae_b:
        r_vs_b = "R"
    elif mae_b + 1e-9 < mae_r:
        r_vs_b = "B"

    return {
        "matchId": target.match_id,
        "date": target.match_date,
        "league": target.league_name,
        "home": target.home_team,
        "away": target.away_team,
        "kind": target.kind,
        "nTrain": pred["nTrain"],
        "maeBasePp": round(mae_base, 3),
        "maeRPp": round(mae_r, 3),
        "maeBPp": round(mae_b, 3),
        "rVsB": r_vs_b,
        "bestVsBase": match_winner,
        "improvesBaseR": mae_r + 1e-9 < mae_base,
        "improvesBaseB": mae_b + 1e-9 < mae_base,
        "outcomes": outcomes,
    }


def summarize(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"nMatches": 0}
    mae_base = [r["maeBasePp"] for r in rows]
    mae_r = [r["maeRPp"] for r in rows]
    mae_b = [r["maeBPp"] for r in rows]
    r_closer = sum(1 for r in rows if r["rVsB"] == "R")
    b_closer = sum(1 for r in rows if r["rVsB"] == "B")
    ties = sum(1 for r in rows if r["rVsB"] == "tie")

    strong = []
    r_closer_strong = b_closer_strong = 0
    r_overshoot = b_overshoot = 0
    r_right = b_right = 0
    r_closer_base = b_closer_base = 0
    for row in rows:
        for o in row["outcomes"]:
            if o["strongDisagreement"]:
                strong.append(o)
                if o["closerModel"] == "R":
                    r_closer_strong += 1
                elif o["closerModel"] == "B":
                    b_closer_strong += 1
            if o["R"]["rightWay"]:
                r_right += 1
            if o["B"]["rightWay"]:
                b_right += 1
            if o["R"]["overshoot"]:
                r_overshoot += 1
            if o["B"]["overshoot"]:
                b_overshoot += 1
            if o["R"]["closerThanBase"]:
                r_closer_base += 1
            if o["B"]["closerThanBase"]:
                b_closer_base += 1

    n_out = sum(len(r["outcomes"]) for r in rows)
    return {
        "nMatches": len(rows),
        "nOutcomes": n_out,
        "meanMaeBasePp": round(float(np.mean(mae_base)), 3),
        "meanMaeRPp": round(float(np.mean(mae_r)), 3),
        "meanMaeBPp": round(float(np.mean(mae_b)), 3),
        "medianMaeBasePp": round(float(np.median(mae_base)), 3),
        "medianMaeRPp": round(float(np.median(mae_r)), 3),
        "medianMaeBPp": round(float(np.median(mae_b)), 3),
        "matchesRCloserThanB": r_closer,
        "matchesBCloserThanR": b_closer,
        "matchesTieRvsB": ties,
        "matchesRBeatsBase": sum(1 for r in rows if r["improvesBaseR"]),
        "matchesBBeatsBase": sum(1 for r in rows if r["improvesBaseB"]),
        "strongDisagreement": {
            "nOutcomes": len(strong),
            "rCloser": r_closer_strong,
            "bCloser": b_closer_strong,
            "tie": len(strong) - r_closer_strong - b_closer_strong,
        },
        "movement": {
            "rRightWay": r_right,
            "bRightWay": b_right,
            "rOvershoot": r_overshoot,
            "bOvershoot": b_overshoot,
            "rCloserThanBaseOutcomes": r_closer_base,
            "bCloserThanBaseOutcomes": b_closer_base,
            "nOutcomes": n_out,
        },
    }


def pick_examples(rows: Sequence[Dict[str, Any]], n: int = 6) -> List[Dict[str, Any]]:
    """A few illustrative rows: strong disagreement + largest R/B gap in match MAE."""
    scored = []
    for r in rows:
        strong_n = sum(1 for o in r["outcomes"] if o["strongDisagreement"])
        gap = abs(r["maeRPp"] - r["maeBPp"])
        scored.append((strong_n, gap, r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = []
    for _, __, r in scored[:n]:
        out.append(
            {
                "match": f"{r['date']} {r['league']}: {r['home']}–{r['away']}",
                "maeBasePp": r["maeBasePp"],
                "maeRPp": r["maeRPp"],
                "maeBPp": r["maeBPp"],
                "rVsB": r["rVsB"],
                "lines": [
                    {
                        "outcome": o["outcomeRu"],
                        "base": o["basePp"],
                        "R": o["rPp"],
                        "B": o["bPp"],
                        "closing": o["closingPp"],
                        "absRBPp": o["absRBPp"],
                        "closer": o["closerModel"],
                    }
                    for o in r["outcomes"]
                ],
            }
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "experiments" / "r_vs_b_point")
    ap.add_argument("--max-eval", type=int, default=MAX_EVAL)
    ap.add_argument("--min-prior", type=int, default=MIN_PRIOR)
    args = ap.parse_args()
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    print("R vs B point comparison (read-only)", flush=True)
    print(
        f"max_eval={args.max_eval} min_prior={args.min_prior} strong=|{STRONG_PP} pp",
        flush=True,
    )

    selection_rules = {
        "maxPerLeague": args.max_eval,
        "minPriorEligible": args.min_prior,
        "preferMix": {"favoriteMaxP": FAV_THRESH, "closeGap": CLOSE_THRESH},
        "walkForward": "history = all eligible with date < target (earlier eval matches allowed once played)",
        "pointFormula": "p_adj = p_O − ê; error = |p_adj − p_M| in pp; MAE = mean over П1/X/П2 then over matches",
        "bayesPoint": "posterior mean of μ (not predictive residual)",
        "strongDisagreementPp": STRONG_PP,
    }

    sample_doc: Dict[str, Any] = {"createdAt": _utc_now(), "rules": selection_rules, "leagues": {}}
    all_rows: List[Dict[str, Any]] = []
    by_league_rows: Dict[str, List[Dict[str, Any]]] = {}

    # Phase 1: freeze selections
    frozen: Dict[str, Tuple[List[EligibleMatch], List[EligibleMatch], Dict[str, Any]]] = {}
    for lid, lname in LEAGUES:
        eligible, meta = load_eligible(lid, lname)
        eval_set = select_eval_matches(eligible, max_n=args.max_eval, min_prior=args.min_prior)
        frozen[lname] = (eligible, eval_set, meta)
        sample_doc["leagues"][lname] = {
            **meta,
            "evalN": len(eval_set),
            "kindCounts": {
                "favorite": sum(1 for r in eval_set if r.kind == "favorite"),
                "close": sum(1 for r in eval_set if r.kind == "close"),
                "other": sum(1 for r in eval_set if r.kind == "other"),
            },
            "evalIds": [r.match_id for r in eval_set],
            "eval": [
                {
                    "matchId": r.match_id,
                    "date": r.match_date,
                    "home": r.home_team,
                    "away": r.away_team,
                    "kind": r.kind,
                }
                for r in eval_set
            ],
        }
        print(
            f"{lname}: eligible={meta.get('eligibleIdeal')} eval={len(eval_set)} "
            f"kinds={sample_doc['leagues'][lname]['kindCounts']}",
            flush=True,
        )

    sample_path = out_dir / "fixed_sample.json"
    sample_path.write_text(json.dumps(sample_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Frozen sample: {sample_path}", flush=True)

    # Phase 2: score
    for lname, (eligible, eval_set, meta) in frozen.items():
        print(f"\n=== scoring {lname} ===", flush=True)
        league_rows: List[Dict[str, Any]] = []
        for t in eval_set:
            hist = [
                r
                for r in eligible
                if r.match_id != t.match_id
                and (
                    r.match_date < t.match_date
                    or (r.match_date == t.match_date and r.match_id < t.match_id)
                )
            ]
            pred = predict_point_biases(hist, t)
            if pred is None:
                print(f"  skip {t.match_id} (fit failed)", flush=True)
                continue
            row = analyze_match(t, pred)
            league_rows.append(row)
            all_rows.append(row)
            print(
                f"  {t.match_date} {t.home_team}-{t.away_team}: "
                f"MAE base={row['maeBasePp']:.2f} R={row['maeRPp']:.2f} B={row['maeBPp']:.2f} "
                f"({row['rVsB']})",
                flush=True,
            )
        by_league_rows[lname] = league_rows

    overall = summarize(all_rows)
    by_league = {k: summarize(v) for k, v in by_league_rows.items()}

    # Stability: early vs late half by date within pooled rows
    ordered = sorted(all_rows, key=lambda r: (r["date"], r["matchId"]))
    mid = len(ordered) // 2
    early_rows, late_rows = ordered[:mid], ordered[mid:]
    early_sum = summarize(early_rows)
    late_sum = summarize(late_rows)
    stability: Dict[str, Any] = {
        "early": early_sum,
        "late": late_sum,
        "flip": None,
    }
    if early_rows and late_rows:
        e_pref = (
            "R"
            if early_sum["meanMaeRPp"] < early_sum["meanMaeBPp"]
            else ("B" if early_sum["meanMaeBPp"] < early_sum["meanMaeRPp"] else "tie")
        )
        l_pref = (
            "R"
            if late_sum["meanMaeRPp"] < late_sum["meanMaeBPp"]
            else ("B" if late_sum["meanMaeBPp"] < late_sum["meanMaeRPp"] else "tie")
        )
        stability["earlyPref"] = e_pref
        stability["latePref"] = l_pref
        stability["flip"] = e_pref != l_pref and "tie" not in (e_pref, l_pref)

    examples = pick_examples(all_rows)
    insufficient = (
        overall.get("nMatches", 0) < 30
        or abs(overall.get("meanMaeRPp", 0) - overall.get("meanMaeBPp", 0)) < 0.25
        or stability.get("flip")
    )

    report = {
        "createdAt": _utc_now(),
        "config": selection_rules,
        "overall": overall,
        "byLeague": by_league,
        "stability": {
            "earlyN": stability["early"].get("nMatches"),
            "lateN": stability["late"].get("nMatches"),
            "earlyMeanMaeRPp": stability["early"].get("meanMaeRPp"),
            "earlyMeanMaeBPp": stability["early"].get("meanMaeBPp"),
            "lateMeanMaeRPp": stability["late"].get("meanMaeRPp"),
            "lateMeanMaeBPp": stability["late"].get("meanMaeBPp"),
            "earlyPref": stability.get("earlyPref"),
            "latePref": stability.get("latePref"),
            "flip": stability.get("flip"),
        },
        "insufficientToPickPrimary": insufficient,
        "examples": examples,
        "matches": all_rows,
    }
    metrics_path = out_dir / "metrics.json"
    metrics_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nOverall: {overall}", flush=True)
    print(f"Stability: {report['stability']}", flush=True)
    print(f"insufficientToPickPrimary={insufficient}", flush=True)
    print(f"Metrics: {metrics_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
