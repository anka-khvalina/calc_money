#!/usr/bin/env python3
"""Compare base / ¼ R / ½ R / full R shifts vs closing (save-time chronology).

Fresh eval set: prefer matches not used in experiments/r_half_vs_full.
Half/quarter applied on probability ê, then odds=1/p. Experiment only.

Usage:
  python3 scripts/compare_r_shift_fractions.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "scripts"))

# Reuse save-time loaders from half/full script
import compare_r_half_full as hf  # noqa: E402

ALPHAS = {
    "base": 0.0,
    "quarter": 0.25,
    "half": 0.5,
    "full": 1.0,
}
VARIANT_ORDER = ("base", "quarter", "half", "full")
MAX_EVAL = 20
MIN_PRIOR = 6
PREV_SAMPLE = ROOT / "experiments" / "r_half_vs_full" / "fixed_sample.json"


def prev_eval_ids() -> set:
    if not PREV_SAMPLE.is_file():
        return set()
    doc = json.loads(PREV_SAMPLE.read_text(encoding="utf-8"))
    ids = set()
    for lg in (doc.get("leagues") or {}).values():
        for mid in lg.get("evalIds") or []:
            ids.add(int(mid))
    return ids


def select_fresh_eval(
    eligible: Sequence[hf.EligibleMatch],
    *,
    used_ids: set,
    max_n: int = MAX_EVAL,
    min_prior: int = MIN_PRIOR,
) -> Tuple[List[hf.EligibleMatch], Dict[str, int]]:
    """Fresh = chronologically later candidates (save-time prior ≥ min_prior).

    With thin ideals, almost all later games overlap the prior half/full sample;
    we still freeze the **latest** up-to-max_n as the eval set (not early games).
    """
    cands: List[hf.EligibleMatch] = []
    for r in eligible:
        if len(hf.history_at_save(eligible, r)) >= min_prior:
            cands.append(r)
    cands.sort(key=lambda r: (r.match_date, r.match_id))
    # take the latest block as fresh holdout
    if len(cands) <= max_n:
        picked = list(cands)
    else:
        # keep a bit of mix inside the latest window
        window = cands[-(max_n + max(2, max_n // 3)) :]
        favs = [r for r in window if r.kind == "favorite"]
        close = [r for r in window if r.kind == "close"]
        other = [r for r in window if r.kind == "other"]
        picked = []
        seen = set()

        def take(pool: List[hf.EligibleMatch], k: int) -> None:
            for r in reversed(pool):
                if k <= 0:
                    break
                if r.match_id in seen:
                    continue
                picked.append(r)
                seen.add(r.match_id)
                k -= 1

        take(favs, max(1, max_n // 3))
        take(close, max(1, max_n // 3))
        take(other, max_n - len(picked))
        if len(picked) < max_n:
            take(list(reversed(window)), max_n - len(picked))
        picked.sort(key=lambda r: (r.match_date, r.match_id))
        picked = picked[:max_n]

    meta = {
        "candidatesWithPrior": len(cands),
        "picked": len(picked),
        "overlapPrevHalfFull": sum(1 for r in picked if r.match_id in used_ids),
        "dateFrom": picked[0].match_date if picked else None,
        "dateTo": picked[-1].match_date if picked else None,
    }
    return picked, meta


def analyze_match(
    target: hf.EligibleMatch,
    e_hat: Tuple[float, float, float],
    n_train: int,
    n_hist: int,
) -> Dict[str, Any]:
    def adj(alpha: float) -> Tuple[float, float, float]:
        return tuple(target.p_o[i] - alpha * e_hat[i] for i in range(3))

    probs = {name: adj(a) for name, a in ALPHAS.items()}
    maes = {}
    for name, p in probs.items():
        maes[name] = float(np.mean([abs(p[i] - target.p_m[i]) for i in range(3)])) * 100.0

    best = min(maes, key=maes.get)

    def closer(a: str, b: str) -> str:
        if maes[a] + 1e-9 < maes[b]:
            return a
        if maes[b] + 1e-9 < maes[a]:
            return b
        return "tie"

    outcomes = []
    for i, oc in enumerate(hf.OUTCOMES):
        line = {
            "outcome": oc,
            "outcomeRu": hf.OUTCOME_RU[oc],
            "closingPp": hf._pp(target.p_m[i]),
            "closingOdds": hf._odds(target.p_m[i]),
            "eHatPp": hf._pp(e_hat[i]),
        }
        for name in VARIANT_ORDER:
            p = probs[name][i]
            line[f"{name}Pp"] = hf._pp(p)
            line[f"{name}Odds"] = hf._odds(p)
            line[f"absErr{name.capitalize()}Pp"] = hf._pp(abs(p - target.p_m[i]))
        outcomes.append(line)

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
        "maeBasePp": round(maes["base"], 3),
        "maeQuarterPp": round(maes["quarter"], 3),
        "maeHalfPp": round(maes["half"], 3),
        "maeFullPp": round(maes["full"], 3),
        "best": best,
        "halfVsFull": closer("half", "full"),
        "quarterVsHalf": closer("quarter", "half"),
        "quarterVsBase": closer("quarter", "base"),
        "halfVsBase": closer("half", "base"),
        "outcomes": outcomes,
    }


def summarize(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"nMatches": 0}
    keys = {
        "base": "maeBasePp",
        "quarter": "maeQuarterPp",
        "half": "maeHalfPp",
        "full": "maeFullPp",
    }
    out: Dict[str, Any] = {"nMatches": len(rows)}
    for name, k in keys.items():
        xs = [r[k] for r in rows]
        out[f"meanMae{name.capitalize()}Pp"] = round(float(np.mean(xs)), 3)
        out[f"medianMae{name.capitalize()}Pp"] = round(float(np.median(xs)), 3)
        out[f"matchesBest{name.capitalize()}"] = sum(1 for r in rows if r["best"] == name)

    def count_pref(field: str, want: str) -> int:
        return sum(1 for r in rows if r[field] == want)

    out["matchesHalfCloserThanFull"] = count_pref("halfVsFull", "half")
    out["matchesFullCloserThanHalf"] = count_pref("halfVsFull", "full")
    out["matchesQuarterCloserThanHalf"] = count_pref("quarterVsHalf", "quarter")
    out["matchesHalfCloserThanQuarter"] = count_pref("quarterVsHalf", "half")
    out["matchesQuarterCloserThanBase"] = count_pref("quarterVsBase", "quarter")
    out["matchesBaseCloserThanQuarter"] = count_pref("quarterVsBase", "base")
    out["matchesHalfCloserThanBase"] = count_pref("halfVsBase", "half")
    out["matchesBaseCloserThanHalf"] = count_pref("halfVsBase", "base")
    return out


def pick_examples(rows: Sequence[Dict[str, Any]], n: int = 5) -> List[Dict[str, Any]]:
    scored = sorted(rows, key=lambda r: abs(r["maeHalfPp"] - r["maeFullPp"]), reverse=True)
    out = []
    for r in scored[:n]:
        out.append(
            {
                "match": f"{r['date']} {r['league']}: {r['home']}–{r['away']}",
                "forecastTs": r["forecastTs"],
                "maes": {
                    "base": r["maeBasePp"],
                    "quarter": r["maeQuarterPp"],
                    "half": r["maeHalfPp"],
                    "full": r["maeFullPp"],
                },
                "best": r["best"],
                "lines": [
                    {
                        "outcome": o["outcomeRu"],
                        "odds": {
                            "base": o["baseOdds"],
                            "quarter": o["quarterOdds"],
                            "half": o["halfOdds"],
                            "full": o["fullOdds"],
                            "closing": o["closingOdds"],
                        },
                        "pp": {
                            "base": o["basePp"],
                            "quarter": o["quarterPp"],
                            "half": o["halfPp"],
                            "full": o["fullPp"],
                            "closing": o["closingPp"],
                        },
                    }
                    for o in r["outcomes"]
                ],
            }
        )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "experiments" / "r_shift_fractions")
    ap.add_argument("--max-eval", type=int, default=MAX_EVAL)
    ap.add_argument("--min-prior", type=int, default=MIN_PRIOR)
    args = ap.parse_args()
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    used = prev_eval_ids()
    print(f"R shift fractions (¼/½/full); exclude prior half/full eval ids={len(used)}", flush=True)

    rules = {
        "alphas": ALPHAS,
        "maxPerLeague": args.max_eval,
        "minPriorAtSave": args.min_prior,
        "freshPolicy": (
            "latest up-to-max_n matches with save-time prior≥min_prior "
            "(overlap with prior half/full sample expected while ideals are thin)"
        ),
        "chronology": "match_date < forecast_day AND history.forecast_ts < target.forecast_ts",
        "metric": "MAE mean |p−p_M| over П1/X/П2 (pp), then mean over matches",
        "hintNote": "UI idea keep base…half as fork candidate; this run tests quarter too; not a default",
    }

    sample_doc: Dict[str, Any] = {"createdAt": hf._utc_now(), "rules": rules, "leagues": {}}
    frozen: Dict[str, Tuple[List[hf.EligibleMatch], List[hf.EligibleMatch], Dict[str, Any]]] = {}

    for lid, lname in hf.LEAGUES:
        eligible, meta = hf.load_eligible(lid, lname)
        eval_set, sel_meta = select_fresh_eval(
            eligible, used_ids=used, max_n=args.max_eval, min_prior=args.min_prior
        )
        frozen[lname] = (eligible, eval_set, meta)
        sample_doc["leagues"][lname] = {
            **meta,
            **sel_meta,
            "evalN": len(eval_set),
            "evalIds": [r.match_id for r in eval_set],
            **sel_meta,
            "eval": [
                {
                    "matchId": r.match_id,
                    "date": r.match_date,
                    "forecastTs": r.forecast_ts,
                    "home": r.home_team,
                    "away": r.away_team,
                    "kind": r.kind,
                    "inPrevHalfFull": r.match_id in used,
                    "nHistAtSave": len(hf.history_at_save(eligible, r)),
                }
                for r in eval_set
            ],
        }
        print(
            f"{lname}: eligible={meta.get('eligibleIdeal')} eval={len(eval_set)} "
            f"cands={sel_meta['candidatesWithPrior']} overlapPrev={sel_meta['overlapPrevHalfFull']} "
            f"{sel_meta.get('dateFrom')}..{sel_meta.get('dateTo')}",
            flush=True,
        )

    sample_path = out_dir / "fixed_sample.json"
    sample_path.write_text(json.dumps(sample_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Frozen: {sample_path}", flush=True)

    all_rows: List[Dict[str, Any]] = []
    by_league_rows: Dict[str, List[Dict[str, Any]]] = {}
    for lname, (eligible, eval_set, _) in frozen.items():
        print(f"\n=== {lname} ===", flush=True)
        league_rows = []
        for t in eval_set:
            hist = hf.history_at_save(eligible, t)
            pred = hf.predict_ridge_e(hist, t)
            if pred is None:
                print(f"  skip {t.match_id}", flush=True)
                continue
            e_hat, n_train = pred
            row = analyze_match(t, e_hat, n_train, len(hist))
            league_rows.append(row)
            all_rows.append(row)
            print(
                f"  {t.match_date} {t.home_team}-{t.away_team}: "
                f"base={row['maeBasePp']:.2f} q={row['maeQuarterPp']:.2f} "
                f"h={row['maeHalfPp']:.2f} f={row['maeFullPp']:.2f} best={row['best']}",
                flush=True,
            )
        by_league_rows[lname] = league_rows

    overall = summarize(all_rows)
    by_league = {k: summarize(v) for k, v in by_league_rows.items()}

    ordered = sorted(all_rows, key=lambda r: (r["date"], r["matchId"]))
    mid = len(ordered) // 2
    early, late = summarize(ordered[:mid]), summarize(ordered[mid:])

    def pref(s: Dict[str, Any]) -> str:
        if not s.get("nMatches"):
            return "none"
        vals = {
            "base": s["meanMaeBasePp"],
            "quarter": s["meanMaeQuarterPp"],
            "half": s["meanMaeHalfPp"],
            "full": s["meanMaeFullPp"],
        }
        return min(vals, key=vals.get)

    stability = {
        "early": {**{k: early.get(k) for k in early if k.startswith("meanMae")}, "pref": pref(early), "n": early.get("nMatches")},
        "late": {**{k: late.get(k) for k in late if k.startswith("meanMae")}, "pref": pref(late), "n": late.get("nMatches")},
    }

    means = [overall.get("meanMaeBasePp"), overall.get("meanMaeQuarterPp"), overall.get("meanMaeHalfPp"), overall.get("meanMaeFullPp")]
    gaps = [abs(means[i] - means[j]) for i in range(4) for j in range(i + 1, 4)]
    insufficient = (
        overall.get("nMatches", 0) < 25
        or (min(gaps) if gaps else 0) < 0.05 and abs(overall.get("meanMaeHalfPp", 0) - overall.get("meanMaeBasePp", 0)) < 0.15
        or pref(early) != pref(late)
    )

    # Override clearer rule: insufficient unless one non-base clearly dominates base by >=0.15 and wins most
    top = pref(overall)
    if top == "base" or overall.get("nMatches", 0) < 25:
        insufficient = True
    elif abs(overall[f"meanMae{top.capitalize()}Pp"] - overall["meanMaeBasePp"]) < 0.15:
        insufficient = True

    report = {
        "createdAt": hf._utc_now(),
        "config": rules,
        "overall": overall,
        "byLeague": by_league,
        "stability": stability,
        "insufficientToPickPrimary": insufficient,
        "freshOverlap": {
            "prevHalfFullEvalIds": len(used),
            "scored": len(all_rows),
            "overlapPrevHalfFull": sum(
                1
                for lg in sample_doc["leagues"].values()
                for e in lg.get("eval", [])
                if e.get("inPrevHalfFull")
            ),
        },
        "examples": pick_examples(all_rows),
        "matches": all_rows,
    }
    metrics_path = out_dir / "metrics.json"
    metrics_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nOverall: {overall}", flush=True)
    print(f"Stability prefs: early={stability['early']['pref']} late={stability['late']['pref']}", flush=True)
    print(f"insufficientToPickPrimary={insufficient}", flush=True)
    print(f"Metrics: {metrics_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
