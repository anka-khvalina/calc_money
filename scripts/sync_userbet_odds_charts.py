#!/usr/bin/env python3
"""Scrape userbet TM archive → match Supabase IDs → fix dates → load odds charts."""

from __future__ import annotations

import csv
import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import ssl
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from supabase_teams import _request  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0", "Accept": "text/html"}
CTX = ssl.create_default_context()
BOOKMAKER = "PS3838"
BOOKMAKER_ID = 70
TODAY = date(2026, 11, 23)

LEAGUES = [
    {
        "key": "premier_league",
        "name": "Premier League",
        "league_id": "2613ee27-7e8d-4d18-bd5e-e3f525121848",
        "season_id": 21,
        "cpid": 5,
        "slug_prefixes": ("premier_league-",),
        "start": date(2026, 8, 21),
    },
    {
        "key": "bundesliga",
        "name": "Bundesliga",
        "league_id": "0e928134-ae08-48fd-8d2c-3539a994b054",
        "season_id": 22,
        "cpid": 2,
        "slug_prefixes": ("bundesliga-",),
        "start": date(2026, 8, 28),
    },
    {
        "key": "ligue_1",
        "name": "Ligue 1",
        "league_id": "f89e6854-2836-4540-9d82-b3ff4019dc6a",
        "season_id": 24,
        "cpid": 3,
        "slug_prefixes": ("ligue_1-",),
        "start": date(2026, 8, 21),
    },
    {
        "key": "serie_a",
        "name": "Serie A",
        "league_id": "c95e9c68-5679-41ca-ac92-b5b3975bfb02",
        "season_id": 25,
        "cpid": 4,
        "slug_prefixes": ("serie_a-",),
        "start": date(2026, 8, 22),
    },
]

# Canonical tokens shared by DB + userbet names
ALIAS = {
    # PL
    "arsenal": "arsenal",
    "aston villa": "aston_villa",
    "villa": "aston_villa",
    "bournemouth": "bournemouth",
    "brentford": "brentford",
    "brighton": "brighton",
    "brighton hove albion": "brighton",
    "chelsea": "chelsea",
    "coventry": "coventry",
    "coventry city": "coventry",
    "crystal palace": "crystal_palace",
    "palace": "crystal_palace",
    "everton": "everton",
    "fulham": "fulham",
    "hull": "hull",
    "hull city": "hull",
    "ipswich": "ipswich",
    "ipswich town": "ipswich",
    "leeds": "leeds",
    "leeds united": "leeds",
    "liverpool": "liverpool",
    "man city": "man_city",
    "manchester city": "man_city",
    "man united": "man_utd",
    "man utd": "man_utd",
    "manchester united": "man_utd",
    "newcastle": "newcastle",
    "newcastle united": "newcastle",
    "nott m forest": "forest",
    "nottingham forest": "forest",
    "nottm forest": "forest",
    "sunderland": "sunderland",
    "tottenham": "tottenham",
    "spurs": "tottenham",
    "tottenham hotspur": "tottenham",
    # Bundesliga
    "augsburg": "augsburg",
    "bayern": "bayern",
    "bayern munich": "bayern",
    "fc bayern": "bayern",
    "fc bayern munchen": "bayern",
    "bayern munchen": "bayern",
    "dortmund": "dortmund",
    "borussia dortmund": "dortmund",
    "bvb": "dortmund",
    "ein frankfurt": "frankfurt",
    "eintracht frankfurt": "frankfurt",
    "frankfurt": "frankfurt",
    "elversberg": "elversberg",
    "sv elversberg": "elversberg",
    "fc koln": "koln",
    "koln": "koln",
    "cologne": "koln",
    "1 fc koln": "koln",
    "freiburg": "freiburg",
    "sc freiburg": "freiburg",
    "hamburg": "hamburg",
    "hamburger sv": "hamburg",
    "hsv": "hamburg",
    "hoffenheim": "hoffenheim",
    "tsg hoffenheim": "hoffenheim",
    "leverkusen": "leverkusen",
    "bayer leverkusen": "leverkusen",
    "m gladbach": "gladbach",
    "gladbach": "gladbach",
    "borussia monchengladbach": "gladbach",
    "monchengladbach": "gladbach",
    "mainz": "mainz",
    "mainz 05": "mainz",
    "fsv mainz 05": "mainz",
    "paderborn": "paderborn",
    "sc paderborn": "paderborn",
    "rb leipzig": "leipzig",
    "leipzig": "leipzig",
    "schalke 04": "schalke",
    "schalke": "schalke",
    "fc schalke 04": "schalke",
    "stuttgart": "stuttgart",
    "vfb stuttgart": "stuttgart",
    "union berlin": "union_berlin",
    "1 fc union berlin": "union_berlin",
    "werder bremen": "werder",
    "werder": "werder",
    # Ligue 1
    "angers": "angers",
    "auxerre": "auxerre",
    "brest": "brest",
    "stade brestois": "brest",
    "le havre": "le_havre",
    "le mans": "le_mans",
    "lens": "lens",
    "rc lens": "lens",
    "lille": "lille",
    "losc lille": "lille",
    "lorient": "lorient",
    "fc lorient": "lorient",
    "lyon": "lyon",
    "olympique lyonnais": "lyon",
    "ol": "lyon",
    "marseille": "marseille",
    "olympique de marseille": "marseille",
    "om": "marseille",
    "monaco": "monaco",
    "as monaco": "monaco",
    "nice": "nice",
    "ogc nice": "nice",
    "paris fc": "paris_fc",
    "paris sg": "psg",
    "psg": "psg",
    "paris saint germain": "psg",
    "rennes": "rennes",
    "stade rennais": "rennes",
    "strasbourg": "strasbourg",
    "r strasbourg": "strasbourg",
    "rc strasbourg": "strasbourg",
    "toulouse": "toulouse",
    "troyes": "troyes",
    # Serie A
    "atalanta": "atalanta",
    "bologna": "bologna",
    "cagliari": "cagliari",
    "como": "como",
    "fiorentina": "fiorentina",
    "frosinone": "frosinone",
    "genoa": "genoa",
    "inter": "inter",
    "inter milan": "inter",
    "internazionale": "inter",
    "juventus": "juventus",
    "lazio": "lazio",
    "lecce": "lecce",
    "milan": "milan",
    "ac milan": "milan",
    "monza": "monza",
    "napoli": "napoli",
    "parma": "parma",
    "roma": "roma",
    "as roma": "roma",
    "sassuolo": "sassuolo",
    "torino": "torino",
    "udinese": "udinese",
    "venezia": "venezia",
}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().strip()
    s = s.replace("'", " ").replace("'", " ").replace(".", " ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\b(fc|cf|ca|cd|sc|sv|vfb|tsg|rc|as|ac|ogc|1)\b", " ", s)
    s = " ".join(s.split())
    if s in ALIAS:
        return ALIAS[s]
    for k, v in ALIAS.items():
        if k == s or (len(k) >= 4 and (k in s or s in k)):
            return v
    return s.replace(" ", "_")


def fetch_html(url: str) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60, context=CTX) as resp:
        return resp.read().decode("utf-8", "replace")


def parse_archive(html: str, slug_prefixes: tuple[str, ...]) -> list[dict]:
    out = []
    for m in re.finditer(
        r'<a href="(/tm_fixture/([^"]+))"\s+class="([^"]*fxline[^"]*)"[^>]*?'
        r'fid="(\d+)"[^>]*?ps_id="(\d+)"[^>]*?mt_date="([^"]+)"\s*>([\s\S]*?)</a>',
        html,
    ):
        href, slug, _cls, fid, ps_id, mt_date, body = m.groups()
        if not any(slug.startswith(p) for p in slug_prefixes):
            continue
        teams = [
            t.strip()
            for t in re.findall(
                r'<div class="fxteam"[^>]*>\s*<div class="fxlogo"[^>]*></div>\s*([^<\n]+)',
                body,
            )
        ]
        dt = re.search(r'<div class="dt">([^<]+)', body)
        st = re.search(r'<div class="fxdate[^"]*">[\s\S]*?<div class="blk">([^<]+)', body)
        sc = re.findall(
            r'<div class="fxscore">[\s\S]*?<div class="blk">(\d+)</div>\s*<div>-</div>\s*<div class="blk">(\d+)</div>',
            body,
        )
        out.append(
            {
                "href": href,
                "fid": fid,
                "ps_id": ps_id,
                "mt_date": mt_date,
                "fxdate": dt.group(1).strip() if dt else "",
                "status": st.group(1).strip() if st else "",
                "home": teams[0] if teams else "?",
                "away": teams[1] if len(teams) > 1 else "?",
                "score": f"{sc[0][0]}-{sc[0][1]}" if sc else "",
            }
        )
    return out


def scrape_league(cfg: dict) -> list[dict]:
    rows = []
    seen = set()
    d = cfg["start"]
    while d <= TODAY:
        url = f"https://userbet.info/user/arhive/?cpid={cfg['cpid']}&date={d.isoformat()}"
        try:
            html = fetch_html(url)
            day = parse_archive(html, cfg["slug_prefixes"])
            print(f"  # {d}: {len(day)}", flush=True)
            for r in day:
                if r["fid"] in seen:
                    continue
                seen.add(r["fid"])
                rows.append(r)
        except Exception as e:
            print(f"  # ERROR {d}: {type(e).__name__}: {e}", flush=True)
        d += timedelta(days=1)
        time.sleep(0.25)
    return rows


def parse_points(html: str) -> list[dict]:
    pts = []
    for mm in re.finditer(r"<circle\s+([^>]+)>", html):
        attrs = dict(re.findall(r'(\w+)="([^"]*)"', mm.group(1)))
        if "kf" not in attrs:
            continue
        pts.append(
            {
                "kf": float(attrs["kf"]),
                "dt": attrs.get("dt"),
                "oddtime": int(attrs["oddtime"]) if attrs.get("oddtime") else None,
                "bet": int(attrs["bet"]) if attrs.get("bet") else None,
            }
        )
    return pts


def fetch_graph(ps_id: str, market_id: int, handicap="", total="", label=""):
    q = urllib.parse.urlencode(
        {
            "ps_id": ps_id,
            "id_market": market_id,
            "id_bookmaker": BOOKMAKER_ID,
            "handicap": handicap,
            "total": total,
            "label": label,
        }
    )
    url = f"https://userbet.info/user/graph_lineups?{q}"
    return url, parse_points(fetch_html(url))


def upsert_chart(match_id, ps_id, market, label, points, source_url):
    now = datetime.now(timezone.utc).isoformat()
    q = urllib.parse.urlencode(
        {
            "select": "id",
            "match_id": f"eq.{match_id}",
            "external_match_id": f"eq.{ps_id}",
            "bookmaker": f"eq.{BOOKMAKER}",
            "market": f"eq.{market}",
            "label": f"eq.{label}",
            "limit": "1",
        }
    )
    existing = _request("GET", f"/match_odds_charts?{q}")
    body = {
        "match_id": match_id,
        "external_match_id": str(ps_id),
        "bookmaker": BOOKMAKER,
        "bookmaker_id": BOOKMAKER_ID,
        "market": market,
        "label": label,
        "points": points,
        "source_url": source_url,
        "fetched_at": now,
        "updated_at": now,
    }
    if existing:
        _request(
            "PATCH",
            f"/match_odds_charts?id=eq.{existing[0]['id']}",
            body={
                "points": points,
                "bookmaker_id": BOOKMAKER_ID,
                "source_url": source_url,
                "fetched_at": now,
                "updated_at": now,
            },
        )
        return "patched", existing[0]["id"]
    ins = _request("POST", "/match_odds_charts", body=body)
    rid = ins[0]["id"] if isinstance(ins, list) and ins else None
    return "inserted", rid


def process_league(cfg: dict) -> dict:
    print(f"\n========== {cfg['name']} ==========", flush=True)
    docs = Path("docs")
    docs.mkdir(exist_ok=True)
    art = Path("/opt/cursor/artifacts")
    art.mkdir(parents=True, exist_ok=True)

    ms = _request(
        "GET",
        f"/v_matches_full?select=match_id,match_date,home_team,away_team,"
        f"closing_ah_home,closing_total_line"
        f"&league_id=eq.{cfg['league_id']}&season_id=eq.{cfg['season_id']}"
        f"&order=match_date.asc&limit=500",
    )
    print(f"DB matches: {len(ms)}", flush=True)
    db_teams = sorted({m["home_team"] for m in ms} | {m["away_team"] for m in ms})
    print("DB teams:", db_teams, flush=True)
    print("DB norms:", {t: norm(t) for t in db_teams}, flush=True)

    ub = scrape_league(cfg)
    print(f"UB scraped unique: {len(ub)}", flush=True)
    ub_teams = sorted({r["home"] for r in ub} | {r["away"] for r in ub})
    print("UB teams:", ub_teams, flush=True)
    print("UB norms:", {t: norm(t) for t in ub_teams}, flush=True)

    db_by_pair = defaultdict(list)
    for m in ms:
        db_by_pair[(norm(m["home_team"]), norm(m["away_team"]))].append(m)

    matched, ambiguous, unmatched = [], [], []
    for r in ub:
        key = (norm(r["home"]), norm(r["away"]))
        cands = db_by_pair.get(key, [])
        if len(cands) == 1:
            m = cands[0]
            matched.append(
                {
                    **r,
                    "match_id": m["match_id"],
                    "db_date": m["match_date"],
                    "db_home": m["home_team"],
                    "db_away": m["away_team"],
                    "closing_ah_home": m.get("closing_ah_home"),
                    "closing_total_line": m.get("closing_total_line"),
                    "norm_key": key,
                }
            )
        elif len(cands) > 1:
            ambiguous.append((r, cands, key))
        else:
            unmatched.append((r, key))

    print(f"matched={len(matched)} ambiguous={len(ambiguous)} unmatched={len(unmatched)}", flush=True)
    if ambiguous:
        print("=== AMBIGUOUS ===", flush=True)
        for r, cands, key in ambiguous:
            print(f"UB {r['mt_date']} {r['home']} vs {r['away']} key={key}", flush=True)
            for c in cands:
                print(
                    f"  DB {c['match_id']} {c['match_date']} {c['home_team']} vs {c['away_team']}",
                    flush=True,
                )
    if unmatched:
        print("=== UNMATCHED ===", flush=True)
        for r, key in unmatched:
            print(
                f"UB {r['mt_date']} {r['home']} vs {r['away']} fid={r['fid']} ps_id={r['ps_id']} norm={key}",
                flush=True,
            )

    date_updates = [m for m in matched if m["db_date"] != m["mt_date"]]
    print(f"DATE UPDATES: {len(date_updates)}", flush=True)
    date_ok = 0
    date_fail = []
    for m in date_updates:
        try:
            _request("PATCH", f"/matches?id=eq.{m['match_id']}", body={"match_date": m["mt_date"]})
            print(
                f"  date OK {m['match_id']}: {m['db_date']} -> {m['mt_date']} {m['home']}/{m['away']}",
                flush=True,
            )
            date_ok += 1
        except Exception as e:
            print(f"  date FAIL {m['match_id']}: {e}", flush=True)
            date_fail.append(m)

    chart_ok, chart_fail, only_1x2 = [], [], []
    print(f"FETCH CHARTS for {len(matched)}", flush=True)
    for i, m in enumerate(matched):
        mid = m["match_id"]
        ps_id = m["ps_id"]
        ah = m.get("closing_ah_home")
        tot = m.get("closing_total_line")
        ah_s = f"{ah:g}" if ah is not None else ""
        tot_s = f"{float(tot):g}" if tot is not None else ""
        series = [("1X2", "1", 1, "", ""), ("1X2", "x", 1, "", ""), ("1X2", "2", 1, "", "")]
        if ah_s:
            series += [("AH", "1", 28, ah_s, ""), ("AH", "2", 28, ah_s, "")]
        if tot_s:
            series += [("OU", "o", 12, "", tot_s), ("OU", "u", 12, "", tot_s)]
        if not ah_s or not tot_s:
            only_1x2.append(mid)
        print(
            f"[{i+1}/{len(matched)}] {mid} ps={ps_id} {m['home']} vs {m['away']} AH={ah_s or '-'} OU={tot_s or '-'}",
            flush=True,
        )
        try:
            for j, (market, label, mid_mkt, h, t) in enumerate(series):
                if j or i:
                    time.sleep(0.45)
                url, pts = fetch_graph(ps_id, mid_mkt, h, t, label)
                action, rid = upsert_chart(mid, ps_id, market, label, pts, url)
                print(f"  {market} {label}: {len(pts)} pts ({action} {rid})", flush=True)
            chart_ok.append(mid)
        except Exception as e:
            print(f"  CHART FAIL: {type(e).__name__}: {e}", flush=True)
            chart_fail.append((mid, str(e)))

    # dumps
    upd_ids = {m["match_id"] for m in date_updates}
    fields = [
        "mt_date",
        "match_id",
        "fid",
        "ps_id",
        "home",
        "away",
        "score",
        "status",
        "fxdate",
        "href",
        "db_home",
        "db_away",
        "date_updated",
    ]
    matched_by_fid = {m["fid"]: m for m in matched}
    enriched = []
    for r in ub:
        if r["fid"] in matched_by_fid:
            m = matched_by_fid[r["fid"]]
            enriched.append(
                {
                    "mt_date": r["mt_date"],
                    "match_id": m["match_id"],
                    "fid": r["fid"],
                    "ps_id": r["ps_id"],
                    "home": r["home"],
                    "away": r["away"],
                    "score": r["score"],
                    "status": r["status"],
                    "fxdate": r["fxdate"],
                    "href": r["href"],
                    "db_home": m["db_home"],
                    "db_away": m["db_away"],
                    "date_updated": "yes" if m["match_id"] in upd_ids else "no_change",
                }
            )
        else:
            enriched.append(
                {
                    "mt_date": r["mt_date"],
                    "match_id": "",
                    "fid": r["fid"],
                    "ps_id": r["ps_id"],
                    "home": r["home"],
                    "away": r["away"],
                    "score": r["score"],
                    "status": r["status"],
                    "fxdate": r["fxdate"],
                    "href": r["href"],
                    "db_home": "",
                    "db_away": "",
                    "date_updated": "no_match",
                }
            )

    stem = f"{cfg['key']}_userbet_arhive_2026-27"
    csv_path = docs / f"{stem}.csv"
    txt_path = docs / f"{stem}.txt"
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(enriched)

    blocks = []
    for e in enriched:
        mid = e["match_id"] or "?"
        blocks.append(
            f'{e["mt_date"]}  match_id={mid}  fid="{e["fid"]}"\n'
            f'   ps_id="{e["ps_id"]}"\n'
            f'   mt_date="{e["mt_date"]}">\n'
            f'  <!-- fxdate: {e["fxdate"]} / {e["status"]} -->\n'
            f'  <!-- fxteams: {e["home"]} / {e["away"]} -->'
            + (f'\n  <!-- score: {e["score"]} -->' if e["score"] else "")
            + (
                f'\n  <!-- DB: {e["db_home"]} / {e["db_away"]} date_updated={e["date_updated"]} -->'
                if e["match_id"]
                else "\n  <!-- UNMATCHED -->"
            )
        )
    header = (
        f"# {cfg['name']} userbet arhive {cfg['start']} .. {TODAY}\n"
        f"# matched={len(matched)} ambiguous={len(ambiguous)} unmatched={len(unmatched)} "
        f"dates={date_ok} charts={len(chart_ok)}\n\n"
    )
    txt_path.write_text(header + "\n\n".join(blocks) + "\n")
    (art / csv_path.name).write_text(csv_path.read_text())
    (art / txt_path.name).write_text(txt_path.read_text())

    summary = {
        "league": cfg["name"],
        "ub": len(ub),
        "matched": len(matched),
        "ambiguous": len(ambiguous),
        "unmatched": len(unmatched),
        "dates_ok": date_ok,
        "date_fail": len(date_fail),
        "charts_ok": len(chart_ok),
        "chart_fail": chart_fail,
        "only_1x2_or_partial_lines": only_1x2,
        "unmatched_rows": [
            {"mt_date": r["mt_date"], "home": r["home"], "away": r["away"], "fid": r["fid"], "ps_id": r["ps_id"], "norm": key}
            for r, key in unmatched
        ],
        "ambiguous_rows": [
            {
                "mt_date": r["mt_date"],
                "home": r["home"],
                "away": r["away"],
                "fid": r["fid"],
                "cands": [
                    {"match_id": c["match_id"], "date": c["match_date"], "home": c["home_team"], "away": c["away_team"]}
                    for c in cands
                ],
            }
            for r, cands, key in ambiguous
        ],
        "csv": str(csv_path),
        "txt": str(txt_path),
    }
    (art / f"{cfg['key']}_sync_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"SUMMARY {cfg['name']}: {json.dumps({k: summary[k] for k in ['ub','matched','ambiguous','unmatched','dates_ok','charts_ok']})}", flush=True)
    return summary


def main():
    summaries = []
    for cfg in LEAGUES:
        summaries.append(process_league(cfg))
    print("\n========== ALL DONE ==========", flush=True)
    for s in summaries:
        print(
            f"{s['league']}: ub={s['ub']} matched={s['matched']} amb={s['ambiguous']} "
            f"un={s['unmatched']} dates={s['dates_ok']} charts={s['charts_ok']} "
            f"partial_lines={len(s['only_1x2_or_partial_lines'])}",
            flush=True,
        )
        if s["unmatched_rows"]:
            print("  UNMATCHED:", flush=True)
            for r in s["unmatched_rows"]:
                print(f"   {r}", flush=True)
        if s["ambiguous_rows"]:
            print("  AMBIGUOUS:", flush=True)
            for r in s["ambiguous_rows"]:
                print(f"   {r}", flush=True)
        if s["chart_fail"]:
            print("  CHART FAIL:", s["chart_fail"], flush=True)
    Path("/opt/cursor/artifacts/four_leagues_sync_summary.json").write_text(
        json.dumps(summaries, indent=2, ensure_ascii=False)
    )


if __name__ == "__main__":
    main()
