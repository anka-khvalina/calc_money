"""Unit tests for causal ideal snapshot backfill helpers."""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import ideal_snapshot_backfill as bf  # noqa: E402
from fresh_tendency import snapshot_replays  # noqa: E402


def test_saved_1x2_probs_reads_prediction_data():
    pd = {
        "markets": [
            {
                "market": "1X2",
                "outcomes": [
                    {"outcome": "HOME", "probability": 0.4, "odds": 2.5},
                    {"outcome": "DRAW", "probability": 0.3, "odds": 3.33},
                    {"outcome": "AWAY", "probability": 0.3, "odds": 3.33},
                ],
            }
        ]
    }
    assert bf.saved_1x2_probs(pd) == [0.4, 0.3, 0.3]
    assert bf.saved_1x2_probs({}) is None


def test_previous_season_id_picks_next_older_label():
    seasons = [
        {"season_id": 22, "season_label": "2026-27"},
        {"season_id": 2, "season_label": "2025-26"},
        {"season_id": 1, "season_label": "2024-25"},
    ]
    assert bf.previous_season_id(seasons, "2026-27") == 2
    assert bf.previous_season_id(seasons, "2024-25") is None


def test_fit_strength_deltas_recovers_target():
    # Synthetic model: home win rises with home_δ, falls with away_δ.
    def predict(dh, da):
        p1 = 0.40 + 0.25 * dh - 0.20 * da
        p2 = 0.35 - 0.20 * dh + 0.25 * da
        px = 1.0 - p1 - p2
        return [p1, px, p2]

    target = predict(0.12, -0.08)
    fit = bf.fit_strength_deltas(predict, target, coarse_step=0.05, coarse_span=0.4)
    assert fit.error < 1e-3
    assert abs(fit.home_delta - 0.12) < 0.02
    assert abs(fit.away_delta - (-0.08)) < 0.02


def test_prob_error_is_max_abs():
    assert abs(bf.prob_error([0.4, 0.3, 0.3], [0.42, 0.29, 0.30]) - 0.02) < 1e-12


def test_snapshot_replays_accepts_backfill_shape():
    saved = [0.42, 0.28, 0.30]
    steps = [-0.4, 0.0, 0.4]
    snap = {
        "version": 1,
        "replayOk": True,
        "savedAt": "2026-12-06T12:00:00Z",
        "probs": {"home": saved[0], "draw": saved[1], "away": saved[2]},
        "settings": {"neutral": False, "derby": False, "ha": 0.25, "hEff": 0.25},
        "home": {"teamId": 1, "rating": 0.1, "attack": 0.05, "defense": -0.02},
        "away": {"teamId": 2, "rating": -0.1, "attack": 0.0, "defense": 0.01},
        "steps": steps,
        "homeCurve": [saved, saved, saved],
        "awayCurve": [saved, saved, saved],
        "backfill": {"method": "causal_fit_v1"},
    }
    assert snapshot_replays(snap, saved) is True
    assert math.isfinite(snap["settings"]["ha"])
