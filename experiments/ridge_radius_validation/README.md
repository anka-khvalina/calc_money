# Ridge radius validation

Offline holdout check of Ridge odds-bracket radius (`EPS_DEFAULT = ±2 pp`) vs data-driven radii fitted on visible residuals (80% hit target).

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
| `fixed_sample.json` | Per-league match list frozen **before** scoring (visible / holdout ids) |
| `metrics.json` | Radius tables + holdout hit rates / mean widths |

Product report (recommendation): Project store `docs/ridge-radius-validation.md`.
