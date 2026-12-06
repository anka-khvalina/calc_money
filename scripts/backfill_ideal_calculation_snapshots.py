#!/usr/bin/env python3
"""CLI: reconstruct ideal_predictions.calculation_snapshot with causal history.

Examples:
  PYTHONPATH=app python3 scripts/backfill_ideal_calculation_snapshots.py --dry-run
  PYTHONPATH=app python3 scripts/backfill_ideal_calculation_snapshots.py --write
  PYTHONPATH=app python3 scripts/backfill_ideal_calculation_snapshots.py --dry-run --limit 5
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from ideal_snapshot_backfill import run_backfill  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--write",
        action="store_true",
        help="PATCH calculation_snapshot only (default is dry-run)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Fit and report only (default when --write is omitted)",
    )
    p.add_argument("--limit", type=int, default=None, help="Max ideals to process")
    p.add_argument(
        "--refit-failed",
        action="store_true",
        help="Also include existing snapshots with replayOk=false",
    )
    p.add_argument(
        "--no-previous-season",
        action="store_true",
        help="Train only on the ideal's season (still cutoff-exclusive)",
    )
    p.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Write full summary JSON to this path",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    # Quiet noisy train diagnostics unless -v
    if not args.verbose:
        logging.getLogger("goal_model_train").setLevel(logging.ERROR)

    dry_run = not args.write
    print(
        f"starting {'WRITE' if args.write else 'DRY-RUN'} "
        f"limit={args.limit} refit_failed={args.refit_failed}",
        flush=True,
    )
    summary = run_backfill(
        dry_run=dry_run,
        missing_only=True,
        refit_failed=args.refit_failed,
        limit=args.limit,
        include_previous_season=not args.no_previous_season,
    )

    fit = summary.get("fitError") or {}
    print(
        f"{'DRY-RUN' if dry_run else 'WRITE'} "
        f"candidates={summary['candidates']} processed={summary['processed']} "
        f"okReplay={summary['okReplay']} fitWeak={summary['fitWeak']} "
        f"skipped={summary['skipped']} errors={summary['errors']} trains={summary['trains']}"
    )
    print(
        f"fitError mean={fit.get('mean')} max={fit.get('max')} "
        f"p50={fit.get('p50')} underTol={fit.get('underTol')}/{fit.get('n')}"
    )
    if not summary.get("columnOk"):
        print(summary.get("columnMessage") or "calculation_snapshot column missing")

    weak = [r for r in summary["rows"] if r["status"] != "ok"]
    if weak:
        print(f"non-ok rows ({len(weak)}):")
        for r in weak[:30]:
            print(
                f"  {r['matchId']} {r['matchDate']} {r['home']}–{r['away']}: "
                f"{r['status']} fitError={r['fitError']} {r.get('detail') or ''}"
            )
        if len(weak) > 30:
            print(f"  … +{len(weak) - 30} more")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"wrote {args.json_out}")

    return 0 if summary.get("errors", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
