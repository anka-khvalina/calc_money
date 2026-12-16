#!/usr/bin/env python3
"""Догрузить match_advanced_stats из CSV. Повторный запуск обновляет те же матчи.

Не участвует в расчёте коэффициентов. Ключ — config/supabase.json (anon), как у приложения.
Таблица и политики: docs/sql/match_advanced_stats.sql.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from supabase_config import SupabaseConfigError, load_supabase_settings  # noqa: E402

DEFAULT_CSV = ROOT / "data" / "match_advanced_stats_2026-27.csv"
STAT_FIELDS = (
    "home_xg",
    "away_xg",
    "home_xgot",
    "away_xgot",
    "home_big_chances",
    "away_big_chances",
    "home_touches_box",
    "away_touches_box",
)


def parse_number(value: str):
    text = str(value or "").strip()
    if text == "":
        return None
    number = float(text)
    if number.is_integer():
        return int(number)
    return number


def source_url(event_id: int) -> str:
    return f"https://www.sofascore.com/api/v1/event/{event_id}/statistics"


def rows_from_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = {"match_id", "sofascore_event_id", *STAT_FIELDS} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"В CSV нет колонок: {', '.join(sorted(missing))}")
        rows = []
        seen_match = set()
        seen_event = set()
        for line_no, raw in enumerate(reader, start=2):
            try:
                match_id = int(str(raw["match_id"]).strip())
                event_id = int(str(raw["sofascore_event_id"]).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Строка {line_no}: нет match_id или sofascore_event_id") from exc
            if match_id in seen_match:
                raise ValueError(f"Строка {line_no}: повтор match_id {match_id}")
            if event_id in seen_event:
                raise ValueError(f"Строка {line_no}: повтор sofascore_event_id {event_id}")
            seen_match.add(match_id)
            seen_event.add(event_id)
            row = {
                "match_id": match_id,
                "sofascore_event_id": event_id,
                "source_url": source_url(event_id),
            }
            for field in STAT_FIELDS:
                row[field] = parse_number(raw.get(field) or "")
            rows.append(row)
    if not rows:
        raise ValueError(f"CSV пустой: {path}")
    return rows


def _request(method: str, path: str, *, body=None, prefer: str | None = None):
    settings = load_supabase_settings()
    headers = {
        "apikey": settings.anon_key,
        "Authorization": f"Bearer {settings.anon_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{settings.rest_url}/{path.lstrip('/')}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else None
            return resp.status, parsed, resp.headers
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Supabase HTTP {exc.code}: {err[:500]}") from exc


def count_rows() -> int:
    _, _, headers = _request(
        "GET",
        "/match_advanced_stats?select=match_id&limit=1",
        prefer="count=exact",
    )
    content_range = headers.get("Content-Range") or headers.get("content-range") or ""
    if "/" not in content_range:
        raise RuntimeError(f"Нет Content-Range в ответе: {content_range!r}")
    return int(content_range.rsplit("/", 1)[-1])


def upsert_rows(rows: list[dict], *, batch_size: int) -> None:
    fetched_at = datetime.now(timezone.utc).isoformat()
    payload = [{**row, "fetched_at": fetched_at} for row in rows]
    for start in range(0, len(payload), batch_size):
        batch = payload[start : start + batch_size]
        _request(
            "POST",
            "/match_advanced_stats?on_conflict=match_id",
            body=batch,
            prefer="resolution=merge-duplicates,return=minimal",
        )
        print(f"upsert {start + len(batch)}/{len(payload)}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Upsert match_advanced_stats из CSV")
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV,
        help="CSV сезона (по умолчанию data/match_advanced_stats_2026-27.csv)",
    )
    parser.add_argument("--batch-size", type=int, default=200)
    args = parser.parse_args(argv)
    path = args.csv.expanduser()
    if not path.is_file():
        print(f"CSV не найден: {path}", file=sys.stderr)
        return 1
    if args.batch_size < 1:
        print("--batch-size должен быть больше 0", file=sys.stderr)
        return 1
    try:
        rows = rows_from_csv(path)
        print(f"csv {path} rows {len(rows)}", flush=True)
        upsert_rows(rows, batch_size=args.batch_size)
        total = count_rows()
    except (OSError, ValueError, SupabaseConfigError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        if "row-level security" in str(exc):
            print(
                "Нужны политики INSERT/UPDATE для anon. "
                "Один раз выполните GRANT и POLICY из docs/sql/match_advanced_stats.sql.",
                file=sys.stderr,
            )
        return 1
    print(f"match_advanced_stats rows {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
