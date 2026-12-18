"""Last-4 match context: ordering, score polarity, venue, averages, paging."""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "web" / "FairOddsCalc_iOS.html"
SCORES_JSON = ROOT / "web" / "match_scores_2026-27.json"

_PURE_JS = None


def _pure_js() -> str:
    global _PURE_JS
    if _PURE_JS is None:
        text = HTML.read_text(encoding="utf-8")
        adv = re.search(r"// ADV_STATS_PURE_BEGIN\n(.*?)// ADV_STATS_PURE_END", text, re.S)
        last4 = re.search(r"// LAST4_PURE_BEGIN\n(.*?)// LAST4_PURE_END", text, re.S)
        if not adv:
            raise AssertionError("ADV_STATS_PURE block missing")
        if not last4:
            raise AssertionError("LAST4_PURE block missing")
        _PURE_JS = adv.group(1) + "\n" + last4.group(1)
    return _PURE_JS


def _run_js(body: str):
    script = _pure_js() + "\n" + body
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(script)
        path = handle.name
    try:
        out = subprocess.check_output(["node", path], text=True)
    finally:
        Path(path).unlink(missing_ok=True)
    return json.loads(out)


def _call(fn: str, *args):
    payload = ", ".join(json.dumps(arg) for arg in args)
    return _run_js(f"process.stdout.write(JSON.stringify({fn}({payload})));\n")


def _side(team_id, team_name, venue, match_date, match_id, **stats):
    row = {
        "team_id": team_id,
        "team_name": team_name,
        "venue": venue,
        "match_date": match_date,
        "match_id": match_id,
        "xg": None,
        "xga": None,
        "xgot": None,
        "xgota": None,
        "big_chances": None,
        "big_chances_a": None,
        "touches_box": None,
        "tob_a": None,
    }
    row.update(stats)
    return row


def _fixture_rows():
    # Newest first when filtered for Levante (31): 101, 102, 103, 104, 105...
    return [
        _side(31, "Levante", "home", "2026-12-12", 101, xg=1.08, xga=1.42, xgot=3.5, xgota=4.66, big_chances=2, big_chances_a=3, touches_box=15, tob_a=21),
        _side(10, "Valencia", "away", "2026-12-12", 101, xg=1.42, xga=1.08),
        _side(31, "Levante", "away", "2026-12-05", 102, xg=0.9, xga=2.1, xgot=0.8, xgota=2.0, big_chances=1, big_chances_a=4, touches_box=10, tob_a=30),
        _side(11, "Barcelona", "home", "2026-12-05", 102, xg=2.1, xga=0.9),
        _side(31, "Levante", "home", "2026-11-28", 103, xg=1.5, xga=0.7, xgot=1.2, xgota=0.5, big_chances=3, big_chances_a=1, touches_box=20, tob_a=12),
        _side(12, "Osasuna", "away", "2026-11-28", 103, xg=0.7, xga=1.5),
        _side(31, "Levante", "away", "2026-11-21", 104, xg=1.0, xga=1.0, xgot=1.1, xgota=1.1, big_chances=2, big_chances_a=2, touches_box=14, tob_a=14),
        _side(13, "Getafe", "home", "2026-11-21", 104, xg=1.0, xga=1.0),
        _side(31, "Levante", "home", "2026-11-14", 105, xg=2.0, xga=0.5, xgot=2.2, xgota=0.4, big_chances=4, big_chances_a=0, touches_box=22, tob_a=8),
        _side(14, "Celta", "away", "2026-11-14", 105, xg=0.5, xga=2.0),
    ]


def _scores():
    return {
        "101": {"home_goals": 1, "away_goals": 1},
        "102": {"home_goals": 2, "away_goals": 0},  # Barcelona 2-0 Levante → Levante 0:2
        "103": {"home_goals": 2, "away_goals": 1},
        "104": {"home_goals": 0, "away_goals": 0},
        "105": {"home_goals": 2, "away_goals": 0},
    }


class Last4ContextTests(unittest.TestCase):
    def test_pure_block_parses(self):
        script = _pure_js() + "\nprocess.stdout.write('ok');\n"
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
            handle.write(script)
            path = handle.name
        try:
            check = subprocess.run(["node", "--check", path], capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stderr)
        finally:
            Path(path).unlink(missing_ok=True)

    def test_ui_placement_above_league_adv_stats(self):
        html = HTML.read_text(encoding="utf-8")
        self.assertIn('id="last4Block"', html)
        self.assertIn("Контекст последних 4 матчей", html)
        self.assertLess(html.index('id="last4Block"'), html.index('id="advStatsBlock"'))
        self.assertIn("last4Init();", html)
        self.assertIn("match_scores_2026-27.json", html)
        self.assertIn("Дальше", html)
        self.assertIn("last4-div-after", html)

    def test_ordering_newest_first_relative_to_as_of(self):
        matches = _call(
            "last4BuildTeamMatches",
            31,
            _fixture_rows(),
            _scores(),
            "2026-12-18",
        )
        self.assertEqual([m["matchId"] for m in matches], ["101", "102", "103", "104", "105"])
        self.assertEqual([m["opponent"] for m in matches[:4]], ["Valencia", "Barcelona", "Osasuna", "Getafe"])
        future_cut = _call(
            "last4BuildTeamMatches",
            31,
            _fixture_rows(),
            _scores(),
            "2026-11-25",
        )
        self.assertEqual([m["matchId"] for m in future_cut], ["104", "105"])

    def test_score_polarity_and_venue(self):
        self.assertEqual(_call("last4ScorePolarity", 2, 1), "win")
        self.assertEqual(_call("last4ScorePolarity", 0, 2), "loss")
        self.assertEqual(_call("last4ScorePolarity", 1, 1), "draw")
        self.assertIsNone(_call("last4ScorePolarity", None, 1))
        home = _call("last4GoalsForTeam", "home", 2, 1)
        self.assertEqual(home, {"goalsFor": 2, "goalsAgainst": 1})
        away = _call("last4GoalsForTeam", "away", 2, 0)
        self.assertEqual(away, {"goalsFor": 0, "goalsAgainst": 2})
        matches = _call("last4BuildTeamMatches", 31, _fixture_rows(), _scores(), "2026-12-18")
        by_id = {m["matchId"]: m for m in matches}
        self.assertEqual(by_id["101"]["venueLabel"], "H")
        self.assertEqual(by_id["101"]["scoreText"], "1:1")
        self.assertEqual(by_id["101"]["result"], "draw")
        self.assertEqual(by_id["102"]["venueLabel"], "A")
        self.assertEqual(by_id["102"]["scoreText"], "0:2")
        self.assertEqual(by_id["102"]["result"], "loss")
        self.assertEqual(by_id["103"]["scoreText"], "2:1")
        self.assertEqual(by_id["103"]["result"], "win")

    def test_pair_orientation_ignores_home_away_for_stats(self):
        matches = _call("last4BuildTeamMatches", 31, _fixture_rows(), _scores(), "2026-12-18")
        away_match = next(m for m in matches if m["matchId"] == "102")
        # Levante away: for-stats come from Levante's own row, against from opponent
        self.assertAlmostEqual(away_match["xg"], 0.9)
        self.assertAlmostEqual(away_match["xga"], 2.1)
        self.assertEqual(away_match["opponent"], "Barcelona")

    def test_averages_over_last_four_skip_nulls(self):
        rows = _fixture_rows()
        # Null big chances on newest match should not count as zero
        for row in rows:
            if row["match_id"] == 101 and row["team_id"] == 31:
                row["big_chances"] = None
        matches = _call("last4BuildTeamMatches", 31, rows, _scores(), "2026-12-18")
        avg = _call("last4Averages", matches)
        self.assertEqual(avg["n"], 4)
        self.assertAlmostEqual(avg["xg"], (1.08 + 0.9 + 1.5 + 1.0) / 4)
        self.assertAlmostEqual(avg["big_chances"], (1 + 3 + 2) / 3)
        short = _call("last4Averages", matches[:2])
        self.assertEqual(short["n"], 2)

    def test_divider_page_and_more_helpers(self):
        self.assertEqual(_call("last4DividerAfterIndex"), 3)
        many = [{"matchId": str(i)} for i in range(18)]
        visible = _call("last4VisibleMatches", many, False)
        self.assertEqual(len(visible), 15)
        self.assertTrue(_call("last4NeedsMoreButton", many, False))
        self.assertFalse(_call("last4NeedsMoreButton", many, True))
        self.assertEqual(len(_call("last4VisibleMatches", many, True)), 18)
        self.assertFalse(_call("last4NeedsMoreButton", many[:10], False))

    def test_form_parts_chronological_left_to_right(self):
        matches = _call("last4BuildTeamMatches", 31, _fixture_rows(), _scores(), "2026-12-18")
        parts = _call("last4FormParts", matches)
        self.assertEqual(len(parts), 4)
        self.assertEqual(
            [(p["opponent"], p["venueLabel"], p["scoreText"]) for p in parts],
            [
                ("Valencia", "H", "1:1"),
                ("Barcelona", "A", "0:2"),
                ("Osasuna", "H", "2:1"),
                ("Getafe", "A", "0:0"),
            ],
        )

    def test_scores_json_present(self):
        self.assertTrue(SCORES_JSON.is_file())
        data = json.loads(SCORES_JSON.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(data), 500)
        sample = data.get("14065") or data.get(14065)
        self.assertIsNotNone(sample)
        self.assertEqual(sample["home_goals"], 3)
        self.assertEqual(sample["away_goals"], 0)


if __name__ == "__main__":
    unittest.main()
