# Ridge radius validation

Offline holdout check of Ridge odds-bracket radius (`EPS_DEFAULT = ±2 pp`) vs:
- UI candidate **X ±2 / П1±5.5 / П2±5.5**
- data-driven league×outcome (+ p-level) at 80% visible residual quantile
- team-aware (falls back to the **same** L×O chain including p-level)

Chronological 3-way split: **fit → compare holdout → fresh holdout**. No product/UI defaults are changed.

## Run

```bash
python3 scripts/validate_ridge_radius.py
# optional:
python3 scripts/validate_ridge_radius.py --out experiments/ridge_radius_validation
```

Read-only Supabase access via `config/supabase.json` / env. Does not write to `v_matches_full` or `ideal_predictions`.

## Outputs

| File | Content |
|------|---------|
| `fixed_sample.json` | Per-league match list frozen **before** scoring (fit / compare / fresh ids) |
| `metrics.json` | Radius tables + compare/fresh hit rates, pairwise UI vs L×O, team parity check |

Product report: Project store `docs/ridge-radius-validation.md`.
