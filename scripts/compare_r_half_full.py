#!/usr/bin/env python3
"""Compare base vs half-R vs full-R probability shifts vs closing.

Honest chronology: Ridge history truncated at the target forecast's saved_at
(updated_at if present). Half shift applies 0.5·ê on probabilities, then odds=1/p.

Read-only. No product/UI changes.

Usage:
  python3 scripts/compare_r_half_full.py
"""

from __future__ import annotations

import argparse
import json
import sys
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
MIN_PRIOR = 6
FAV_THRESH = 0.55
CLOSE_THRESH = 0.08
HALF_ALPHA = 0.5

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
    forecast_ts: str  # ISO saved/updated time of ideal
    k_o: Tuple[float, float, float]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pp(x: float) -> float:
    return round(float(x) * 100.0, 2)


def _odds(p: float) -> Optional[float]:
    if p is None or p <= 0 or p >= 1:
        return None
    return round(1.0 / p, 3)


def _classify(p_o: Tuple[float, float, float]) -> str:
    fav = max(p_o[0], p_o[2])
    gap = abs(p_o[0] - p_o[2])
    if fav >= FAV_THRESH:
        return "favorite"
    if gap <= CLOSE_THRESH:
        return "close"
    return "other"


def _parse_ts(v: Any) -> Optional[str]:
    if v is None or v == "":
        return None
    s = str(v).strip()
    return s if s else None


def _ts_key(ts: str) -> str:
    """Comparable UTC-ish key (ISO strings sort correctly for our DB format)."""
    return ts.replace("Z", "+00:00")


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
    n_before_matchday = 0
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
        forecast_ts = _parse_ts(ideal.get("updated_at")) or _parse_ts(ideal.get("saved_at"))
        if not forecast_ts:
            continue
        p_o = (float(our[0]), float(our[1]), float(our[2]))
        p_m = (float(mkt[0]), float(mkt[1]), float(mkt[2]))
        e = (p_o[0] - p_m[0], p_o[1] - p_m[1], p_o[2] - p_m[2])
        md = tr._date_str(m.get("match_date"))
        if forecast_ts[:10] < md:
            n_before_matchday += 1
        rows.append(
            EligibleMatch(
                match_id=mid,
                match_date=md,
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
                forecast_ts=forecast_ts,
                k_o=(float(our[3]), float(our[4]), float(our[5])),
            )
        )
    rows.sort(key=lambda r: (r.match_date, r.match_id))
    meta.update(
        {
            "seasonMatches": len(matches),
            "closing1x2": len(with_close),
            "eligibleIdeal": len(rows),
            "forecastBeforeMatchDay": n_before_matchday,
        }
    )
    return rows, meta


def history_at_save(
    eligible: Sequence[EligibleMatch],
    target: EligibleMatch,
) -> List[EligibleMatch]:
    """Matches usable when target forecast was saved.

    Include r only if:
    - r is not target
    - r.match_date < target.forecast date (played before save calendar day)
    - r.forecast_ts < target.forecast_ts (ideal already existed at save time)
    """
    t_key = _ts_key(target.forecast_ts)
    t_day = target.forecast_ts[:10]
    out = []
    for r in eligible:
        if r.match_id == target.match_id:
            continue
        if r.match_date >= t_day:
            continue
        if _ts_key(r.forecast_ts) >= t_key:
            continue
        out.append(r)
    return out


def select_eval_matches(
    eligible: Sequence[EligibleMatch],
    *,
    max_n: int = MAX_EVAL,
    min_prior: int = MIN_PRIOR,
) -> List[EligibleMatch]:
    """Fix eval list before scoring. Prefer matches with enough save-time history."""
    candidates = []
    for r in eligible:
        hist = history_at_save(eligible, r)
        if len(hist) >= min_prior:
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
        for i in np.linspace(0, len(pool) - 1, n, dtype=int):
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


def predict_ridge_e(
    history: Sequence[EligibleMatch],
    target: EligibleMatch,
) -> Optional[Tuple[Tuple[float, float, float], int]]:
    if len(history) < 2:
        return None
    ds = _to_dataset(history, target)
    try:
        fit = tr.fit_ridge(ds)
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
    return tr.restore_e(s_hat, d_hat), fit.n_train


def analyze_match(
    target: EligibleMatch,
    e_hat: Tuple[float, float, float],
    n_train: int,
    n_hist: int,
) -> Dict[str, Any]:
    # p_alpha = p_O − alpha·ê ; sum preserved because ê sums to 0
    def adj(alpha: float) -> Tuple[float, float, float]:
        return tuple(target.p_o[i] - alpha * e_hat[i] for i in range(3))

    p_base = target.p_o
    p_half = adj(HALF_ALPHA)
    p_full = adj(1.0)

    abs_base = [abs(p_base[i] - target.p_m[i]) for i in range(3)]
    abs_half = [abs(p_half[i] - target.p_m[i]) for i in range(3)]
    abs_full = [abs(p_full[i] - target.p_m[i]) for i in range(3)]

    mae_base = float(np.mean(abs_base)) * 100.0
    mae_half = float(np.mean(abs_half)) * 100.0
    mae_full = float(np.mean(abs_full)) * 100.0

    # winner among three (strict)
    scores = {"base": mae_base, "half": mae_half, "full": mae_full}
    best = min(scores, key=scores.get)
    # pairwise
    half_vs_full = "tie"
    if mae_half + 1e-9 < mae_full:
        half_vs_full = "half"
    elif mae_full + 1e-9 < mae_half:
        half_vs_full = "full"

    outcomes = []
    for i, oc in enumerate(OUTCOMES):
        outcomes.append(
            {
                "outcome": oc,
                "outcomeRu": OUTCOME_RU[oc],
                "basePp": _pp(p_base[i]),
                "halfPp": _pp(p_half[i]),
                "fullPp": _pp(p_full[i]),
                "closingPp": _pp(target.p_m[i]),
                "baseOdds": _odds(p_base[i]),
                "halfOdds": _odds(p_half[i]),
                "fullOdds": _odds(p_full[i]),
                "closingOdds": _odds(target.p_m[i]),
                "eHatPp": _pp(e_hat[i]),
                "absErrBasePp": _pp(abs_base[i]),
                "absErrHalfPp": _pp(abs_half[i]),
                "absErrFullPp": _pp(abs_full[i]),
            }
        )

    return {
        "matchId": target.match_id,
        "date": target.match_date,
        "forecastTs": target.forecast_ts,
        "league": target.league_name,
        "home": target.home_team,
        "away": target.away_team,
        "kind": target.kind,
        "nHistAtSave": n_hist,
        "nTrain": n_train,
        "maeBasePp": round(mae_base, 3),
        "maeHalfPp": round(mae_half, 3),
        "maeFullPp": round(mae_full, 3),
        "best": best,
        "halfVsFull": half_vs_full,
        "halfBeatsBase": mae_half + 1e-9 < mae_base,
        "fullBeatsBase": mae_full + 1e-9 < mae_base,
        "outcomes": outcomes,
    }


def summarize(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"nMatches": 0}
    mb = [r["maeBasePp"] for r in rows]
    mh = [r["maeHalfPp"] for r in rows]
    mf = [r["maeFullPp"] for r in rows]
    return {
        "nMatches": len(rows),
        "meanMaeBasePp": round(float(np.mean(mb)), 3),
        "meanMaeHalfPp": round(float(np.mean(mh)), 3),
        "meanMaeFullPp": round(float(np.mean(mf)), 3),
        "medianMaeBasePp": round(float(np.median(mb)), 3),
        "medianMaeHalfPp": round(float(np.median(mh)), 3),
        "medianMaeFullPp": round(float(np.median(mf)), 3),
        "matchesBestBase": sum(1 for r in rows if r["best"] == "base"),
        "matchesBestHalf": sum(1 for r in rows if r["best"] == "half"),
        "matchesBestFull": sum(1 for r in rows if r["best"] == "full"),
        "matchesHalfCloserThanFull": sum(1 for r in rows if r["halfVsFull"] == "half"),
        "matchesFullCloserThanHalf": sum(1 for r in rows if r["halfVsFull"] == "full"),
        "matchesHalfTieFull": sum(1 for r in rows if r["halfVsFull"] == "tie"),
        "matchesHalfBeatsBase": sum(1 for r in rows if r["halfBeatsBase"]),
        "matchesFullBeatsBase": sum(1 for r in rows if r["fullBeatsBase"]),
    }


def pick_examples(rows: Sequence[Dict[str, Any]], n: int = 6) -> List[Dict[str, Any]]:
    # prefer clear half-vs-full gaps and odds-friendly favorites
    scored = sorted(
        rows,
        key=lambda r: abs(r["maeHalfPp"] - r["maeFullPp"]),
        reverse=True,
    )
    out = []
    for r in scored[:n]:
        out.append(
            {
                "match": f"{r['date']} {r['league']}: {r['home']}–{r['away']}",
                "forecastTs": r["forecastTs"],
                "maeBasePp": r["maeBasePp"],
                "maeHalfPp": r["maeHalfPp"],
                "maeFullPp": r["maeFullPp"],
                "best": r["best"],
                "lines": [
                    {
                        "outcome": o["outcomeRu"],
                        "base": o["basePp"],
                        "half": o["halfPp"],
                        "full": o["fullPp"],
                        "closing": o["closingPp"],
                        "oddsBase": o["baseOdds"],
                        "oddsHalf": o["halfOdds"],
                        "oddsFull": o["fullOdds"],
                        "oddsClosing": o["closingOdds"],
                    }
                    for o in r["outcomes"]
                ],
            }
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "experiments" / "r_half_vs_full")
    ap.add_argument("--max-eval", type=int, default=MAX_EVAL)
    ap.add_argument("--min-prior", type=int, default=MIN_PRIOR)
    args = ap.parse_args()
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    print("Half vs full R shift (save-time chronology, read-only)", flush=True)
    rules = {
        "maxPerLeague": args.max_eval,
        "minPriorAtSave": args.min_prior,
        "halfAlpha": HALF_ALPHA,
        "pointFormula": "p_alpha = p_O − alpha·ê_R; odds = 1/p",
        "chronology": (
            "history requires match_date < forecast_day AND history.forecast_ts < target.forecast_ts; "
            "forecast_ts = ideal updated_at or saved_at"
        ),
        "metric": "MAE = mean |p−p_M| over П1/X/П2 (pp), then mean over matches",
    }

    sample_doc: Dict[str, Any] = {"createdAt": _utc_now(), "rules": rules, "leagues": {}}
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
                    "forecastTs": r.forecast_ts,
                    "home": r.home_team,
                    "away": r.away_team,
                    "kind": r.kind,
                    "nHistAtSave": len(history_at_save(eligible, r)),
                }
                for r in eval_set
            ],
        }
        print(
            f"{lname}: eligible={meta.get('eligibleIdeal')} eval={len(eval_set)} "
            f"savedBeforeMatchDay={meta.get('forecastBeforeMatchDay')}",
            flush=True,
        )

    sample_path = out_dir / "fixed_sample.json"
    sample_path.write_text(json.dumps(sample_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Frozen sample: {sample_path}", flush=True)

    all_rows: List[Dict[str, Any]] = []
    by_league_rows: Dict[str, List[Dict[str, Any]]] = {}
    for lname, (eligible, eval_set, _meta) in frozen.items():
        print(f"\n=== scoring {lname} ===", flush=True)
        league_rows = []
        for t in eval_set:
            hist = history_at_save(eligible, t)
            pred = predict_ridge_e(hist, t)
            if pred is None:
                print(f"  skip {t.match_id} (fit failed, hist={len(hist)})", flush=True)
                continue
            e_hat, n_train = pred
            row = analyze_match(t, e_hat, n_train, len(hist))
            league_rows.append(row)
            all_rows.append(row)
            print(
                f"  {t.match_date} {t.home_team}-{t.away_team} "
                f"(saved {t.forecast_ts[:10]}, hist={len(hist)}): "
                f"MAE base={row['maeBasePp']:.2f} half={row['maeHalfPp']:.2f} "
                f"full={row['maeFullPp']:.2f} best={row['best']}",
                flush=True,
            )
        by_league_rows[lname] = league_rows

    overall = summarize(all_rows)
    by_league = {k: summarize(v) for k, v in by_league_rows.items()}

    ordered = sorted(all_rows, key=lambda r: (r["date"], r["matchId"]))
    mid = len(ordered) // 2
    early_sum = summarize(ordered[:mid])
    late_sum = summarize(ordered[mid:])

    def pref(s: Dict[str, Any]) -> str:
        if not s.get("nMatches"):
            return "none"
        vals = {
            "base": s["meanMaeBasePp"],
            "half": s["meanMaeHalfPp"],
            "full": s["meanMaeFullPp"],
        }
        return min(vals, key=vals.get)

    stability = {
        "earlyN": early_sum.get("nMatches"),
        "lateN": late_sum.get("nMatches"),
        "early": {
            "meanMaeBasePp": early_sum.get("meanMaeBasePp"),
            "meanMaeHalfPp": early_sum.get("meanMaeHalfPp"),
            "meanMaeFullPp": early_sum.get("meanMaeFullPp"),
            "pref": pref(early_sum),
        },
        "late": {
            "meanMaeBasePp": late_sum.get("meanMaeBasePp"),
            "meanMaeHalfPp": late_sum.get("meanMaeHalfPp"),
            "meanMaeFullPp": late_sum.get("meanMaeFullPp"),
            "pref": pref(late_sum),
        },
    }
    stability["flipHalfFull"] = (
        stability["early"]["pref"] in ("half", "full")
        and stability["late"]["pref"] in ("half", "full")
        and stability["early"]["pref"] != stability["late"]["pref"]
    )

    # thin edge: half vs full mean gap < 0.25 pp or best not dominant
    gap_hf = abs(overall.get("meanMaeHalfPp", 0) - overall.get("meanMaeFullPp", 0))
    gap_hb = abs(overall.get("meanMaeHalfPp", 0) - overall.get("meanMaeBasePp", 0))
    insufficient = (
        overall.get("nMatches", 0) < 30
        or gap_hf < 0.25
        or gap_hb < 0.15
        or stability.get("flipHalfFull")
    )

    examples = pick_examples(all_rows)
    report = {
        "createdAt": _utc_now(),
        "config": rules,
        "overall": overall,
        "byLeague": by_league,
        "stability": stability,
        "insufficientToPickPrimary": insufficient,
        "examples": examples,
        "matches": all_rows,
    }
    metrics_path = out_dir / "metrics.json"
    metrics_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nOverall: {overall}", flush=True)
    print(f"Stability: {stability}", flush=True)
    print(f"insufficientToPickPrimary={insufficient}", flush=True)
    print(f"Metrics: {metrics_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
