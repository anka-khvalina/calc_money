"""Unit tests for trends 1X2 analytics (no live Supabase)."""
from __future__ import annotations

import math
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import trends as tr  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import history_api  # noqa: E402

LEAGUE = "0e928134-ae08-48fd-8d2c-3539a994b054"


def test_proportional_probs_sum_one():
    p1, px, p2 = tr.proportional_probs(2.0, 3.5, 4.0)
    assert abs(p1 + px + p2 - 1.0) < 1e-12


def test_extract_our_prefers_probability_when_consistent_with_odds():
    p1, px, p2 = 0.5, 0.3, 0.2
    mg = 0.03
    k1, kx, k2 = 1 / (p1 * (1 + mg)), 1 / (px * (1 + mg)), 1 / (p2 * (1 + mg))
    data = {
        "markets": [
            {
                "market": "1X2",
                "outcomes": [
                    {"outcome": "HOME", "odds": k1, "probability": p1},
                    {"outcome": "DRAW", "odds": kx, "probability": px},
                    {"outcome": "AWAY", "odds": k2, "probability": p2},
                ],
            }
        ]
    }
    out = tr.extract_our_1x2(data)
    assert out is not None
    assert abs(out[0] - 0.5) < 1e-9
    assert abs(out[1] - 0.3) < 1e-9
    assert abs(out[2] - 0.2) < 1e-9


def test_extract_our_derives_from_odds_when_probs_stale():
    # Manual odds edit left old probability fields → fair probs from П1/X/П2.
    data = {
        "markets": [
            {
                "market": "1X2",
                "outcomes": [
                    {"outcome": "HOME", "odds": 2.0, "probability": 0.9},
                    {"outcome": "DRAW", "odds": 3.5, "probability": 0.05},
                    {"outcome": "AWAY", "odds": 4.0, "probability": 0.05},
                ],
            }
        ]
    }
    out = tr.extract_our_1x2(data)
    assert out is not None
    expect = tr.proportional_probs(2.0, 3.5, 4.0)
    assert abs(out[0] - expect[0]) < 1e-12
    assert abs(out[1] - expect[1]) < 1e-12
    assert abs(out[2] - expect[2]) < 1e-12


def test_proportional_probs_2_sum_one():
    po, pu = tr.proportional_probs_2(1.90, 2.05)
    assert abs(po + pu - 1.0) < 1e-12


def test_extract_our_total_from_odds_only():
    # Ideals usually store TOTAL odds without probability fields.
    data = {
        "markets": [
            {
                "market": "TOTAL",
                "line": 2.5,
                "outcomes": [
                    {"outcome": "OVER", "odds": 1.95},
                    {"outcome": "UNDER", "odds": 1.95},
                ],
            }
        ]
    }
    out = tr.extract_our_total(data)
    assert out is not None
    po, pu, ko, ku, line = out
    assert abs(po - 0.5) < 1e-12
    assert abs(pu - 0.5) < 1e-12
    assert abs(ko - 1.95) < 1e-12
    assert abs(line - 2.5) < 1e-12


def test_extract_market_total():
    m = {"closing_total_line": 2.5, "over_odds": 2.0, "under_odds": 1.9}
    out = tr.extract_market_total(m)
    assert out is not None
    expect = tr.proportional_probs_2(2.0, 1.9)
    assert abs(out[0] - expect[0]) < 1e-12
    assert abs(out[1] - expect[1]) < 1e-12
    assert abs(out[4] - 2.5) < 1e-12


def test_derby_flag_null_unknown():
    assert tr.derby_flag({"derby_weight": None}) is None
    assert tr.derby_flag({"derby_weight": 1}) == 1
    assert tr.derby_flag({"derby_weight": 0}) == 0
    assert tr.derby_flag({"derby_weight": 0.7}) == 1


def test_restore_e_sums_zero():
    e1, ex, e2 = tr.restore_e(0.12, 0.0)
    assert abs(e1 + ex + e2) < 1e-12
    assert abs(e1 - 0.06) < 1e-12
    assert abs(e2 + 0.06) < 1e-12


def test_helmert_orthogonal_to_ones():
    q = tr.helmert_contrasts(5)
    assert q.shape == (5, 4)
    assert np.allclose(q.T @ np.ones(5), 0, atol=1e-10)
    assert np.allclose(q.T @ q, np.eye(4), atol=1e-10)


def _synth_dataset(n_teams: int = 4, n_rounds: int = 3) -> tr.Dataset:
    teams = list(range(1, n_teams + 1))
    rows = []
    mid = 1
    # round-robin-ish
    for r in range(n_rounds):
        for i, h in enumerate(teams):
            a = teams[(i + 1 + r) % n_teams]
            if h == a:
                continue
            # systematic bias: home overrated by +0.04 on e1
            e1, ex, e2 = 0.04, 0.0, -0.04
            p_m = (0.45, 0.28, 0.27)
            p_o = (p_m[0] + e1, p_m[1] + ex, p_m[2] + e2)
            rows.append(
                tr.TrainRow(
                    match_id=mid,
                    match_date=f"2026-09-{mid:02d}",
                    home_team_id=h,
                    away_team_id=a,
                    home_team=f"T{h}",
                    away_team=f"T{a}",
                    derby=1 if {h, a} == {1, 2} else 0,
                    neutral=0,
                    p_o=p_o,
                    p_m=p_m,
                    k_o=(1 / p_o[0], 1 / p_o[1], 1 / p_o[2]),
                    k_m=(1 / p_m[0], 1 / p_m[1], 1 / p_m[2]),
                    e=(e1, ex, e2),
                    s=e1 - e2,
                    d=ex,
                )
            )
            mid += 1
    names = {t: f"T{t}" for t in teams}
    return tr.Dataset(
        season_id=22,
        season_label="2026-27",
        league_id=LEAGUE,
        league_name="Test",
        rows=rows,
        excluded=[],
        team_ids=teams,
        team_names=names,
    )


def test_ridge_recovers_home_bias_sign():
    ds = _synth_dataset()
    fit = tr.fit_ridge(ds)
    zs, zd = tr.context_features(
        home_id=1, away_id=3, team_ids=fit.team_ids, derby=False, neutral=False
    )
    # align
    if zs.size != fit.coef_s.size:
        zs = zs[: fit.coef_s.size]
        zd = zd[: fit.coef_d.size]
    s_hat, d_hat = tr._predict_mean(fit, zs, zd)
    e1, ex, e2 = tr.restore_e(s_hat, d_hat)
    assert e1 > 0
    assert e2 < 0
    assert abs(ex) < 0.05


def test_ridge_shows_eps_band():
    ds = _synth_dataset()
    fit = tr.fit_ridge(ds)
    eps = 0.02
    ev = tr.evaluate_match_context(
        fit,
        ds,
        home_id=1,
        away_id=3,
        home_name="T1",
        away_name="T3",
        derby=False,
        neutral=False,
        eps=eps,
        q=0.95,
        bayesian=False,
    )
    assert ev["outcomes"]
    for o in ev["outcomes"]:
        assert o["intervalKind"] == "eps"
        assert abs((o["interval"]["high"] - o["interval"]["low"]) - 2 * eps) < 1e-9
        assert abs(o["interval"]["low"] - (o["bias"] - eps)) < 1e-9
        assert abs(o["interval"]["high"] - (o["bias"] + eps)) < 1e-9


def test_bayes_returns_intervals():
    ds = _synth_dataset()
    fit = tr.fit_bayes_gaussian(ds)
    ev = tr.evaluate_match_context(
        fit,
        ds,
        home_id=1,
        away_id=3,
        home_name="T1",
        away_name="T3",
        derby=False,
        neutral=False,
        eps=0.02,
        q=0.95,
        bayesian=True,
    )
    assert ev["outcomes"]
    assert "interval" in ev["outcomes"][0]
    assert "intervalPred" in ev["outcomes"][0]
    # predictive interval should be at least as wide as mean posterior CI
    for o in ev["outcomes"]:
        mean_w = o["interval"]["high"] - o["interval"]["low"]
        pred_w = o["intervalPred"]["high"] - o["intervalPred"]["low"]
        assert pred_w + 1e-9 >= mean_w
    assert "diagnostics" in ev
    assert fit.cov_s is not None and fit.cov_d is not None
    assert np.all(np.isfinite(fit.cov_s)) and np.all(np.isfinite(fit.cov_d))
    assert fit.sigma_s >= 0 and fit.sigma_d >= 0
    assert math.isfinite(fit.sigma_s) and math.isfinite(fit.sigma_d)


def test_api_trends_endpoint_mocked():
    matches = []
    ideals = {}
    mid = 100
    for i in range(6):
        h = 1 + (i % 3)
        a = 1 + ((i + 1) % 3)
        if h == a:
            a = 1 + ((a) % 3)
        m = {
            "match_id": mid,
            "match_date": f"2026-09-{i+1:02d}",
            "league_id": LEAGUE,
            "league_name": "LaLiga",
            "season_id": 22,
            "season_label": "2026-27",
            "home_team_id": h,
            "away_team_id": a if a != h else (h % 3) + 1,
            "home_team": f"H{h}",
            "away_team": f"A{a}",
            "home_odds": 2.1,
            "draw_odds": 3.4,
            "away_odds": 3.5,
            "is_neutral": False,
            "derby_weight": 0,
        }
        matches.append(m)
        ideals[mid] = {
            "match_id": mid,
            "prediction_data": {
                "markets": [
                    {
                        "market": "1X2",
                        "outcomes": [
                            {"outcome": "HOME", "odds": 1.9, "probability": 0.48},
                            {"outcome": "DRAW", "odds": 3.5, "probability": 0.28},
                            {"outcome": "AWAY", "odds": 4.0, "probability": 0.24},
                        ],
                    }
                ]
            },
        }
        mid += 1

    def fake_matches(league_id, season_id):
        return list(matches)

    def fake_ideals(ids):
        return {i: ideals[i] for i in ids if i in ideals}

    with patch.object(tr, "fetch_season_matches", side_effect=fake_matches), patch.object(
        tr, "fetch_ideals_by_match_ids", side_effect=fake_ideals
    ):
        client = TestClient(history_api.app)
        r = client.post(
            "/api/trends/1x2",
            json={
                "leagueId": LEAGUE,
                "seasonId": 22,
                "seasonLabel": "2026-27",
                "homeTeamId": 1,
                "awayTeamId": 2,
                "homeTeam": "H1",
                "awayTeam": "A2",
                "matchDate": "2026-10-01",
                "derby": False,
                "neutral": False,
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert "ridge" in data and "bayesian" in data
        assert data["sample"]["leagueTrainRows"] >= 2
        # no writes — endpoint is pure compute; smoke that disclaimer present
        assert "не изменяют" in data["disclaimer"]


def test_api_trends_missing_date():
    client = TestClient(history_api.app)
    r = client.post(
        "/api/trends/1x2",
        json={
            "leagueId": LEAGUE,
            "seasonId": 22,
            "homeTeamId": 1,
            "awayTeamId": 2,
            "matchDate": "",
        },
    )
    assert r.status_code == 422
