#!/usr/bin/env python3
"""Import fixture calendars from top-5 leagues Excel into Supabase.

Default mode inserts matches. Use --dates-only to PATCH only match_date
on existing season rows matched by home/away (+ league), leaving odds and
other fields untouched.
"""

from __future__ import annotations

import argparse
import sys
import urllib.parse
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import openpyxl  # noqa: E402
from supabase_teams import SupabaseError, _request, fetch_teams  # noqa: E402

DEFAULT_SEASON = "2026-27"


@dataclass(frozen=True)
class LeagueImport:
    sheet: str
    league_id: str
    label: str


@dataclass(frozen=True)
class CalendarFixture:
    match_date: str
    home: str
    away: str
    status: str = ""


LEAGUE_IMPORTS: dict[str, LeagueImport] = {
    "epl": LeagueImport(
        sheet="АПЛ",
        league_id="2613ee27-7e8d-4d18-bd5e-e3f525121848",
        label="Premier League",
    ),
    "la_liga": LeagueImport(
        sheet="Ла Лига",
        league_id="8a33ea15-b5e2-4962-8196-a31c8b9fa8fe",
        label="La Liga",
    ),
    "bundesliga": LeagueImport(
        sheet="Бундеслига",
        league_id="0e928134-ae08-48fd-8d2c-3539a994b054",
        label="Bundesliga",
    ),
    "serie_a": LeagueImport(
        sheet="Серия A",
        league_id="c95e9c68-5679-41ca-ac92-b5b3975bfb02",
        label="Serie A",
    ),
    "ligue_1": LeagueImport(
        sheet="Лига 1",
        league_id="f89e6854-2836-4540-9d82-b3ff4019dc6a",
        label="Ligue 1",
    ),
}

DEFAULT_LEAGUE = "epl"


def _normalize_date(raw_date: Any) -> str:
    if isinstance(raw_date, datetime):
        return raw_date.strftime("%Y-%m-%d")
    return str(raw_date).strip()[:10]


def read_sheet_fixtures(xlsx_path: Path, sheet: str) -> list[tuple[str, str, str]]:
    """Legacy 3-tuple reader used by full import."""
    return [
        (f.match_date, f.home, f.away) for f in read_sheet_calendar_fixtures(xlsx_path, sheet)
    ]


def read_sheet_calendar_fixtures(xlsx_path: Path, sheet: str) -> list[CalendarFixture]:
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    if sheet not in wb.sheetnames:
        raise ValueError(f"Лист {sheet!r} не найден. Доступны: {wb.sheetnames}")
    ws = wb[sheet]
    out: list[CalendarFixture] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or len(row) < 3:
            continue
        raw_date, home, away = row[0], row[1], row[2]
        if not raw_date or not home or not away:
            continue
        status = str(row[3]).strip() if len(row) > 3 and row[3] is not None else ""
        out.append(
            CalendarFixture(
                match_date=_normalize_date(raw_date),
                home=str(home).strip(),
                away=str(away).strip(),
                status=status,
            )
        )
    wb.close()
    if not out:
        raise ValueError(f"На листе {sheet!r} нет матчей")
    return out


def team_name_map(league_id: str) -> dict[str, int]:
    return {t.name_team: t.id for t in fetch_teams(league_id)}


def fetch_season_id(league_id: str, label: str) -> int | None:
    q = urllib.parse.urlencode(
        {
            "select": "id,label",
            "leagues_id": f"eq.{league_id}",
            "label": f"eq.{label}",
        }
    )
    rows = _request("GET", f"/season?{q}")
    if not rows:
        return None
    return int(rows[0]["id"])


def create_season(league_id: str, label: str) -> int:
    rows = _request(
        "POST",
        "/season?select=id,label",
        body={"leagues_id": league_id, "label": label},
    )
    return int(rows[0]["id"])


def count_season_matches(season_id: int) -> int:
    q = urllib.parse.urlencode({"select": "id", "season_id": f"eq.{season_id}"})
    rows = _request("GET", f"/matches?{q}")
    return len(rows) if isinstance(rows, list) else 0


def fetch_season_matches(season_id: int) -> list[dict[str, Any]]:
    q = urllib.parse.urlencode(
        {
            "select": "id,match_date,home_team_id,away_team_id",
            "season_id": f"eq.{season_id}",
            "order": "id.asc",
        }
    )
    rows = _request("GET", f"/matches?{q}")
    if not isinstance(rows, list):
        raise SupabaseError("Некорректный ответ matches")
    return rows


def patch_match_date(match_id: int, match_date: str) -> None:
    """Update only matches.match_date."""
    _request(
        "PATCH",
        f"/matches?id=eq.{int(match_id)}",
        body={"match_date": match_date},
    )


def plan_date_updates(
    fixtures: list[CalendarFixture],
    team_map: dict[str, int],
    db_matches: list[dict[str, Any]],
) -> dict[str, Any]:
    """Match calendar rows to DB by (home_id, away_id); skip unclear pairs."""
    by_pair: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for row in db_matches:
        pair = (int(row["home_team_id"]), int(row["away_team_id"]))
        by_pair[pair].append(row)

    updates: list[dict[str, Any]] = []
    unchanged = 0
    skipped: list[dict[str, Any]] = []
    claimed_match_ids: set[int] = set()
    pair_counts: dict[tuple[str, str], int] = defaultdict(int)
    for fx in fixtures:
        pair_counts[(fx.home, fx.away)] += 1

    for fx in fixtures:
        if pair_counts[(fx.home, fx.away)] > 1:
            skipped.append(
                {
                    "reason": "duplicate_calendar_pair",
                    "home": fx.home,
                    "away": fx.away,
                    "date": fx.match_date,
                    "detail": f"calendar_rows={pair_counts[(fx.home, fx.away)]}",
                }
            )
            continue
        if fx.home not in team_map or fx.away not in team_map:
            missing = [n for n in (fx.home, fx.away) if n not in team_map]
            skipped.append(
                {
                    "reason": "unknown_team",
                    "home": fx.home,
                    "away": fx.away,
                    "date": fx.match_date,
                    "detail": ",".join(missing),
                }
            )
            continue
        pair = (team_map[fx.home], team_map[fx.away])
        cands = by_pair.get(pair, [])
        if not cands:
            skipped.append(
                {
                    "reason": "no_db_match",
                    "home": fx.home,
                    "away": fx.away,
                    "date": fx.match_date,
                }
            )
            continue
        if len(cands) > 1:
            skipped.append(
                {
                    "reason": "ambiguous_pair",
                    "home": fx.home,
                    "away": fx.away,
                    "date": fx.match_date,
                    "detail": f"db_rows={len(cands)}",
                }
            )
            continue
        row = cands[0]
        mid = int(row["id"])
        if mid in claimed_match_ids:
            skipped.append(
                {
                    "reason": "already_claimed",
                    "home": fx.home,
                    "away": fx.away,
                    "date": fx.match_date,
                    "detail": f"match_id={mid}",
                }
            )
            continue
        claimed_match_ids.add(mid)
        old_date = str(row.get("match_date") or "")[:10]
        if old_date == fx.match_date:
            unchanged += 1
            continue
        updates.append(
            {
                "match_id": mid,
                "home": fx.home,
                "away": fx.away,
                "old_date": old_date,
                "new_date": fx.match_date,
                "status": fx.status,
            }
        )

    return {
        "updates": updates,
        "unchanged": unchanged,
        "skipped": skipped,
        "calendar": len(fixtures),
        "db": len(db_matches),
    }


def _match_payload(season_id: int, match_date: str, home_id: int, away_id: int) -> dict:
    return {
        "season_id": season_id,
        "match_date": match_date,
        "home_team_id": home_id,
        "away_team_id": away_id,
        "is_neutral": False,
        "match_weight": 1.0,
        "derby_weight": 0.0,  # DERBY_FLAG_NO — «не дерби» в полной модели (1.0 = дерби)
        "neutral_weight": 1.0,
        "active": True,
        "home_rotation_code": "none",
        "away_rotation_code": "none",
        "motivation": True,
    }


def insert_matches(
    season_id: int,
    fixtures: list[tuple[str, str, str]],
    team_map: dict[str, int],
    *,
    batch_size: int = 50,
) -> int:
    missing: set[str] = set()
    payloads: list[dict] = []
    for match_date, home, away in fixtures:
        if home not in team_map:
            missing.add(home)
        if away not in team_map:
            missing.add(away)
        if home in team_map and away in team_map:
            payloads.append(
                _match_payload(season_id, match_date, team_map[home], team_map[away])
            )
    if missing:
        raise ValueError(
            "Команды отсутствуют в Supabase (таблица team): "
            + ", ".join(sorted(missing))
        )

    inserted = 0
    for i in range(0, len(payloads), batch_size):
        batch = payloads[i : i + batch_size]
        _request("POST", "/matches?select=id", body=batch)
        inserted += len(batch)
    return inserted


def import_league(
    xlsx_path: Path,
    cfg: LeagueImport,
    *,
    season_label: str,
    replace: bool,
    skip_existing: bool,
    dry_run: bool,
) -> dict[str, object]:
    fixtures = read_sheet_fixtures(xlsx_path, cfg.sheet)
    team_map = team_name_map(cfg.league_id)
    teams_used = sorted({n for _, h, a in fixtures for n in (h, a)})
    unknown = [t for t in teams_used if t not in team_map]

    print(f"\n=== {cfg.label} ({cfg.sheet}) ===")
    print(f"Матчей: {len(fixtures)}, команд: {len(teams_used)}")
    if unknown:
        raise ValueError(f"{cfg.label}: не найдены в Supabase: {', '.join(unknown)}")

    existing_id = fetch_season_id(cfg.league_id, season_label)
    existing_count = count_season_matches(existing_id) if existing_id else 0
    if existing_id:
        print(f"Сезон {season_label}: season_id={existing_id}, матчей={existing_count}")
    else:
        print(f"Сезон {season_label} ещё не создан")

    if dry_run:
        print("Dry-run: запись не выполнялась")
        return {
            "league": cfg.label,
            "matches": len(fixtures),
            "season_id": existing_id,
            "imported": 0,
            "dry_run": True,
        }

    if existing_id and existing_count:
        if skip_existing and not replace:
            print(f"Пропуск: сезон уже заполнен ({existing_count} матчей)")
            return {
                "league": cfg.label,
                "matches": len(fixtures),
                "season_id": existing_id,
                "imported": 0,
                "skipped": True,
                "dry_run": dry_run,
            }
        if not replace:
            raise ValueError(
                f"{cfg.label}: сезон {season_label} уже содержит {existing_count} матчей. "
                "Используйте --replace."
            )
        _request("DELETE", f"/matches?season_id=eq.{existing_id}")
        print(f"Удалено матчей: {existing_count}")

    season_id = existing_id or create_season(cfg.league_id, season_label)
    if not existing_id:
        print(f"Создан season_id={season_id}")

    n = insert_matches(season_id, fixtures, team_map)
    final_count = count_season_matches(season_id)
    print(f"Импортировано: {n} (всего в сезоне: {final_count})")
    print(f"Первый: {fixtures[0][0]} {fixtures[0][1]} vs {fixtures[0][2]}")
    print(f"Последний: {fixtures[-1][0]} {fixtures[-1][1]} vs {fixtures[-1][2]}")
    return {
        "league": cfg.label,
        "matches": len(fixtures),
        "season_id": season_id,
        "imported": n,
        "dry_run": False,
    }


def update_league_dates(
    xlsx_path: Path,
    cfg: LeagueImport,
    *,
    season_label: str,
    dry_run: bool,
) -> dict[str, object]:
    fixtures = read_sheet_calendar_fixtures(xlsx_path, cfg.sheet)
    team_map = team_name_map(cfg.league_id)
    season_id = fetch_season_id(cfg.league_id, season_label)
    if season_id is None:
        raise ValueError(f"Сезон {season_label} не найден для {cfg.label}")

    db_matches = fetch_season_matches(season_id)
    plan = plan_date_updates(fixtures, team_map, db_matches)
    updates: list[dict[str, Any]] = plan["updates"]
    skipped: list[dict[str, Any]] = plan["skipped"]

    print(f"\n=== {cfg.label} ({cfg.sheet}) — dates-only ===")
    print(
        f"Календарь: {plan['calendar']}, в БД: {plan['db']}, "
        f"обновить: {len(updates)}, без изменений: {plan['unchanged']}, "
        f"пропуск: {len(skipped)}"
    )
    for u in updates[:5]:
        print(
            f"  {u['old_date']} → {u['new_date']}  "
            f"{u['home']}–{u['away']}  (id={u['match_id']})"
        )
    if len(updates) > 5:
        print(f"  … ещё {len(updates) - 5}")
    for s in skipped[:8]:
        print(
            f"  SKIP [{s['reason']}] {s.get('date')} {s['home']}–{s['away']}"
            + (f" ({s['detail']})" if s.get("detail") else "")
        )
    if len(skipped) > 8:
        print(f"  … ещё пропусков: {len(skipped) - 8}")

    applied = 0
    if dry_run:
        print("Dry-run: PATCH не выполнялся")
    else:
        for u in updates:
            patch_match_date(int(u["match_id"]), str(u["new_date"]))
            applied += 1
        print(f"Обновлено дат: {applied}")

    return {
        "league": cfg.label,
        "season_id": season_id,
        "matches": plan["calendar"],
        "updated": applied if not dry_run else len(updates),
        "unchanged": plan["unchanged"],
        "skipped": len(skipped),
        "skipped_detail": skipped,
        "dry_run": dry_run,
        "imported": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xlsx", type=Path, help="Excel с календарями топ-5 лиг")
    parser.add_argument(
        "--season-label",
        default=DEFAULT_SEASON,
        help=f"Метка сезона (default: {DEFAULT_SEASON})",
    )
    parser.add_argument(
        "--league",
        choices=sorted(LEAGUE_IMPORTS),
        default=DEFAULT_LEAGUE,
        help=f"Лига для импорта (default: {DEFAULT_LEAGUE})",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Обработать все 5 лиг из файла",
    )
    parser.add_argument(
        "--dates-only",
        action="store_true",
        help="Только обновить match_date у существующих матчей (без insert/delete)",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Удалить существующие матчи сезона перед импортом (не с --dates-only)",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="Пропустить лиги, у которых сезон уже содержит матчи (не с --dates-only)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Только проверка, без записи в Supabase",
    )
    args = parser.parse_args()

    if not args.xlsx.is_file():
        raise SystemExit(f"Файл не найден: {args.xlsx}")
    if args.dates_only and (args.replace or args.skip_existing):
        raise SystemExit("--dates-only несовместим с --replace / --skip-existing")

    keys = sorted(LEAGUE_IMPORTS) if args.all else [args.league]
    mode = "dates-only" if args.dates_only else "import"
    print(f"Файл: {args.xlsx.name}")
    print(f"Сезон: {args.season_label}")
    print(f"Режим: {mode}")
    print(f"Лиги: {', '.join(keys)}")

    results: list[dict[str, object]] = []
    errors: list[str] = []
    for key in keys:
        cfg = LEAGUE_IMPORTS[key]
        try:
            if args.dates_only:
                results.append(
                    update_league_dates(
                        args.xlsx,
                        cfg,
                        season_label=args.season_label,
                        dry_run=args.dry_run,
                    )
                )
            else:
                results.append(
                    import_league(
                        args.xlsx,
                        cfg,
                        season_label=args.season_label,
                        replace=args.replace,
                        skip_existing=args.skip_existing,
                        dry_run=args.dry_run,
                    )
                )
        except (ValueError, SupabaseError) as exc:
            body = getattr(exc, "body", "")[:200] if isinstance(exc, SupabaseError) else ""
            msg = f"{cfg.label}: {exc}" + (f" ({body})" if body else "")
            errors.append(msg)
            print(f"ОШИБКА: {msg}")

    print("\n--- Итог ---")
    if args.dates_only:
        total_u = total_same = total_skip = 0
        for r in results:
            total_u += int(r["updated"])
            total_same += int(r["unchanged"])
            total_skip += int(r["skipped"])
            print(
                f"{r['league']}: updated={r['updated']}, "
                f"unchanged={r['unchanged']}, skipped={r['skipped']}, "
                f"season_id={r['season_id']}"
                + (" (dry-run)" if r.get("dry_run") else "")
            )
        print(
            f"Всего: updated={total_u}, unchanged={total_same}, skipped={total_skip}"
        )
    else:
        for r in results:
            print(
                f"{r['league']}: {r['matches']} матчей, "
                f"season_id={r['season_id']}, imported={r['imported']}"
            )
    if errors:
        raise SystemExit(f"Ошибки ({len(errors)}): " + "; ".join(errors))


if __name__ == "__main__":
    main()
