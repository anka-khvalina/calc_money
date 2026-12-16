"""League advanced-stats table: seed parity and the browser averages."""
from __future__ import annotations

import csv
import importlib.util
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "web" / "FairOddsCalc_iOS.html"
CSV_PATH = ROOT / "data" / "match_advanced_stats_2026-27.csv"
SQL_PATH = ROOT / "docs" / "sql" / "match_advanced_stats.sql"

STAT_COLS = (
    "home_xg",
    "away_xg",
    "home_xgot",
    "away_xgot",
    "home_big_chances",
    "away_big_chances",
    "home_touches_box",
    "away_touches_box",
)
REQUIRED_COLS = (
    "home_xg",
    "away_xg",
    "home_xgot",
    "away_xgot",
    "home_touches_box",
    "away_touches_box",
)
ADV_COLS = (
    "xg",
    "xga",
    "xgot",
    "xgota",
    "big_chances",
    "big_chances_a",
    "touches_box",
    "tob_a",
)

_PURE_JS = None


def _pure_js() -> str:
    global _PURE_JS
    if _PURE_JS is None:
        text = HTML.read_text(encoding="utf-8")
        match = re.search(
            r"// ADV_STATS_PURE_BEGIN\n(.*?)// ADV_STATS_PURE_END",
            text,
            re.S,
        )
        if not match:
            raise AssertionError("ADV_STATS_PURE block missing from FairOddsCalc_iOS.html")
        _PURE_JS = match.group(1)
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


def _num(value: str):
    text = str(value).strip()
    if text == "":
        return None
    return float(text)


def _csv_rows():
    with CSV_PATH.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _sql_seed():
    text = SQL_PATH.read_text(encoding="utf-8")
    pattern = re.compile(
        r"\((\d+),\s*(\d+),\s*([^,]+),\s*([^,]+),\s*([^,]+),\s*([^,]+),\s*"
        r"([^,]+),\s*([^,]+),\s*([^,]+),\s*([^,]+),\s*'[^']+'\)"
    )
    rows = {}
    for match_id, event_id, *stats in pattern.findall(text):
        parsed = []
        for raw in stats:
            raw = raw.strip()
            parsed.append(None if raw == "NULL" else float(raw))
        rows[match_id] = (event_id, tuple(parsed))
    return rows


class LeagueAdvStatsTests(unittest.TestCase):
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

    def test_csv_matches_sql_seed(self):
        csv_rows = _csv_rows()
        sql_rows = _sql_seed()
        self.assertEqual(len(csv_rows), 705)
        self.assertEqual(len(sql_rows), len(csv_rows))
        self.assertEqual({row["season_label"] for row in csv_rows}, {"2026-27"})
        leagues = {row["league_name"] for row in csv_rows}
        self.assertEqual(
            leagues,
            {"Premier League", "La Liga", "Bundesliga", "Serie A", "Ligue 1"},
        )
        match_ids = [row["match_id"] for row in csv_rows]
        self.assertEqual(len(match_ids), len(set(match_ids)))
        event_ids = [row["sofascore_event_id"] for row in csv_rows]
        self.assertEqual(len(event_ids), len(set(event_ids)))
        for row in csv_rows:
            self.assertRegex(row["match_date"], r"^\d{4}-\d{2}-\d{2}$")
            for col in REQUIRED_COLS:
                self.assertNotEqual(str(row[col]).strip(), "", col)
                self.assertGreaterEqual(_num(row[col]), 0)
            for col in ("home_big_chances", "away_big_chances"):
                if str(row[col]).strip() != "":
                    self.assertGreaterEqual(_num(row[col]), 0)
            sql_event, sql_stats = sql_rows[row["match_id"]]
            self.assertEqual(sql_event, row["sofascore_event_id"])
            self.assertEqual(sql_stats, tuple(_num(row[col]) for col in STAT_COLS))

    def test_view_maps_opponent_stats_to_against(self):
        text = SQL_PATH.read_text(encoding="utf-8")
        view = text.split("CREATE OR REPLACE VIEW v_team_match_advanced_stats AS", 1)[1]
        view = view.split("COMMENT ON VIEW", 1)[0]
        home, away = view.split("UNION ALL", 1)
        self.assertIn("'home'::text   AS venue", home)
        self.assertIn("s.home_xg            AS xg", home)
        self.assertIn("s.away_xg            AS xga", home)
        self.assertIn("s.home_big_chances   AS big_chances", home)
        self.assertIn("s.away_big_chances   AS big_chances_a", home)
        self.assertIn("s.away_touches_box   AS tob_a", home)
        self.assertIn("'away'::text   AS venue", away)
        self.assertIn("s.away_xg            AS xg", away)
        self.assertIn("s.home_xg            AS xga", away)
        self.assertIn("s.away_big_chances   AS big_chances", away)
        self.assertIn("s.home_big_chances   AS big_chances_a", away)
        self.assertIn("s.home_touches_box   AS tob_a", away)
        self.assertIn("ON CONFLICT (match_id) DO UPDATE", text)

    def test_ui_columns_match_average_keys(self):
        html = HTML.read_text(encoding="utf-8")
        header = html.split('id="advStatsTable"', 1)[1].split("</thead>", 1)[0]
        cols = re.findall(r'data-adv-col="([^"]+)"', header)
        self.assertEqual(cols, ["team", *ADV_COLS])
        select = re.search(
            r"select=team_id,team_name,match_date,venue,[^']+",
            html,
        )
        self.assertIsNotNone(select)
        for col in ADV_COLS:
            self.assertIn(col, select.group(0))
        self.assertIn("advStatsInit();", html)

    def test_null_stat_is_not_treated_as_zero(self):
        rows = [
            _side(1, "Alpha", "home", "2026-08-01", big_chances=None, xg=2),
            _side(1, "Alpha", "away", "2026-08-08", big_chances=2, xg=4),
        ]
        got = _call("advStatsAverages", rows, {"from": "", "mode": "all"})
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["n"], 2)
        self.assertAlmostEqual(got[0]["xg"], 3.0)
        self.assertAlmostEqual(got[0]["big_chances"], 2.0)
        self.assertNotAlmostEqual(got[0]["big_chances"], 1.0)

    def test_zero_is_a_real_value(self):
        rows = [
            _side(1, "Alpha", "home", "2026-08-01", big_chances=0, xg=1),
            _side(1, "Alpha", "away", "2026-08-08", big_chances=2, xg=1),
        ]
        got = _call("advStatsAverages", rows, {"from": "", "mode": "all"})
        self.assertAlmostEqual(got[0]["big_chances"], 1.0)
        self.assertEqual(_call("advStatsFmt", 0), "0.00")
        self.assertEqual(_call("advStatsFmt", None), "—")

    def test_home_away_and_date_filters(self):
        rows = [
            _side(1, "Alpha", "home", "2026-08-01", xg=1, big_chances=5),
            _side(1, "Alpha", "away", "2026-08-08T18:00:00+00:00", xg=9, big_chances=1),
            _side(1, "Alpha", "home", "", xg=100, big_chances=100),
            _side(2, "Beta", "HOME", "2026-08-08", xg=3, big_chances=3),
            {"team_id": "", "team_name": "Skip", "venue": "home", "match_date": "2026-08-08", "xg": 50},
        ]
        home = _call("advStatsAverages", rows, {"from": "", "mode": "home"})
        by_id = {row["teamId"]: row for row in home}
        self.assertEqual(set(by_id), {"1", "2"})
        self.assertEqual(by_id["1"]["n"], 2)
        self.assertAlmostEqual(by_id["1"]["xg"], 50.5)
        self.assertEqual(by_id["2"]["n"], 1)

        dated = _call("advStatsAverages", rows, {"from": "2026-08-08", "mode": "all"})
        by_id = {row["teamId"]: row for row in dated}
        self.assertEqual(by_id["1"]["n"], 1)
        self.assertAlmostEqual(by_id["1"]["xg"], 9.0)
        self.assertNotIn("", by_id)

        early = _call("advStatsAverages", rows, {"from": "2026-08-09", "mode": "away"})
        self.assertEqual(early, [])

    def test_current_season_follows_label_not_numeric_id(self):
        seasons = [
            {"league_id": "L1", "season_id": 99, "season_label": "2025-26", "matches_count": 380},
            {"league_id": "L1", "season_id": 3, "season_label": "2026-27", "matches_count": 140},
            {"league_id": "L1", "season_id": 100, "season_label": "2027-28", "matches_count": 0},
            {"league_id": "L2", "season_id": 500, "season_label": "2026-27", "matches_count": 100},
        ]
        picked = _call("advStatsCurrentSeason", "L1", seasons)
        self.assertEqual(picked["season_id"], 3)
        self.assertEqual(picked["season_label"], "2026-27")
        self.assertIsNone(_call("advStatsCurrentSeason", "missing", seasons))

        tied = [
            {"league_id": "L1", "season_id": 4, "season_label": "2026-27", "matches_count": 1},
            {"league_id": "L1", "season_id": 9, "season_label": "2026-27", "matches_count": 1},
        ]
        self.assertEqual(_call("advStatsCurrentSeason", "L1", tied)["season_id"], 9)

    def test_sort_keeps_missing_values_last_and_can_sort_by_team(self):
        rows = [
            {"teamId": "1", "team": "Alpha", "xg": 1},
            {"teamId": "2", "team": "Beta", "xg": None},
            {"teamId": "3", "team": "Gamma", "xg": 3},
        ]
        desc = [row["team"] for row in _call("advStatsSortRows", rows, "xg", "desc")]
        asc = [row["team"] for row in _call("advStatsSortRows", rows, "xg", "asc")]
        self.assertEqual(desc, ["Gamma", "Alpha", "Beta"])
        self.assertEqual(asc, ["Alpha", "Gamma", "Beta"])
        by_team = [row["team"] for row in _call("advStatsSortRows", rows, "team", "desc")]
        self.assertEqual(by_team, ["Gamma", "Beta", "Alpha"])


def _loader():
    path = ROOT / "scripts" / "load_match_advanced_stats.py"
    spec = importlib.util.spec_from_file_location("load_match_advanced_stats", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LoadMatchAdvancedStatsTests(unittest.TestCase):
    def test_csv_rows_match_table_shape(self):
        loader = _loader()
        rows = loader.rows_from_csv(CSV_PATH)
        self.assertEqual(len(rows), 705)
        by_id = {row["match_id"]: row for row in rows}
        self.assertEqual(len(by_id), 705)
        null_big = [
            row for row in rows
            if row["home_big_chances"] is None or row["away_big_chances"] is None
        ]
        self.assertEqual(len(null_big), 8)
        sample = by_id[13759]
        self.assertEqual(sample["sofascore_event_id"], 16434087)
        self.assertEqual(sample["home_xg"], 4.06)
        self.assertEqual(sample["home_big_chances"], 6)
        self.assertEqual(
            sample["source_url"],
            "https://www.sofascore.com/api/v1/event/16434087/statistics",
        )
        self.assertNotIn("home_team", sample)
        self.assertTrue(all(row["home_xg"] is not None for row in rows))

    def test_blank_number_is_null_and_duplicates_fail(self):
        loader = _loader()
        self.assertIsNone(loader.parse_number(""))
        self.assertEqual(loader.parse_number("0"), 0)
        self.assertEqual(loader.parse_number("4.06"), 4.06)
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as handle:
            handle.write(
                "match_id,sofascore_event_id,home_xg,away_xg,home_xgot,away_xgot,"
                "home_big_chances,away_big_chances,home_touches_box,away_touches_box\n"
                "1,10,1,2,1,2,,0,3,4\n"
                "1,11,1,2,1,2,1,1,3,4\n"
            )
            path = Path(handle.name)
        try:
            with self.assertRaises(ValueError):
                loader.rows_from_csv(path)
        finally:
            path.unlink(missing_ok=True)


def _side(team_id, name, venue, match_date, **stats):
    row = {
        "team_id": team_id,
        "team_name": name,
        "venue": venue,
        "match_date": match_date,
        "xg": 0,
        "xga": 0,
        "xgot": 0,
        "xgota": 0,
        "big_chances": 0,
        "big_chances_a": 0,
        "touches_box": 0,
        "tob_a": 0,
    }
    row.update(stats)
    return row


if __name__ == "__main__":
    unittest.main()
