#!/usr/bin/env python3
"""Summarize Health Bot daily logs over a rolling N-day window or YYYY-MM month."""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import ET, parse_date, print_json

DEFAULT_DAILY_DIR = Path("/home/box/agent-data/nutritionist/daily")
DEFAULT_HEALTH_NOTES = Path("/home/box/Notes/Self/Health")


def _num(pattern: str, text: str) -> float | None:
    m = re.search(pattern, text, re.IGNORECASE)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_daily_note(date_str: str, text: str) -> dict[str, Any]:
    """Extract structured nutrition, hydration, activity, and trigger metrics from one daily note."""
    triggers_line = ""
    m_trig = re.search(
        r"^-\s*Likely triggers:\s*(.+)$", text, re.MULTILINE | re.IGNORECASE
    )
    if m_trig:
        triggers_line = m_trig.group(1).strip()

    trigger_tags: list[str] = []
    lower_trig = triggers_line.lower()
    for tag, pat in (
        ("high_fat", r"high\s+(?:total\s+)?fat"),
        ("dairy_lactose", r"dairy|lactose"),
        ("caffeine", r"caffeine"),
        ("high_sodium", r"high\s+sodium"),
        ("low_water", r"low\s+water"),
        ("low_fiber", r"low\s+fiber"),
        ("red_bull", r"red\s+bull(?!.*no\s+red\s+bull)"),
        ("late_meal", r"late\s+(?:meal|dinner|eating|snack)"),
    ):
        if re.search(pat, lower_trig) and not re.search(rf"no\s+{pat}", lower_trig):
            trigger_tags.append(tag)

    return {
        "date": date_str,
        "calories": _num(r"Total\s+([\d,]+)\s*kcal", text),
        "protein_g": _num(r"Protein\s+([\d,.]+)\s*g", text),
        "carbs_g": _num(r"carbs\s+([\d,.]+)\s*g", text),
        "fat_g": _num(r"fat\s+([\d,.]+)\s*g", text),
        "fiber_g": _num(r"fiber\s+([\d,.]+)\s*g", text),
        "sodium_mg": _num(r"sodium\s+([\d,]+)\s*mg", text),
        "lactose_g": _num(r"lactose\s+([\d,.]+)\s*g", text),
        "caffeine_mg": _num(r"(?m)^-\s*Caffeine\s+([\d,]+)\s*mg", text),
        "weight_lb": _num(r"Weight:[^\n]*?([\d]+\.[\d]+)\s*lb", text),
        "steps": _num(r"Steps\s+([\d,]+)", text),
        "trigger_tags": trigger_tags,
    }


def _avg(values: list[float | None]) -> float | None:
    nums = [v for v in values if v is not None]
    return round(sum(nums) / len(nums), 1) if nums else None


def build_rollup(
    daily_dir: Path,
    *,
    days: int = 7,
    month: str | None = None,
    end_date: str | dt.date | None = None,
    health_notes_dir: Path | None = None,
) -> dict[str, Any]:
    """Roll up daily health notes for a date range or calendar month."""
    if month:
        year, mon = (int(p) for p in month.split("-"))
        start = dt.date(year, mon, 1)
        if mon == 12:
            end = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
        else:
            end = dt.date(year, mon + 1, 1) - dt.timedelta(days=1)
    else:
        end = parse_date(end_date)
        start = end - dt.timedelta(days=max(days - 1, 0))

    entries: list[dict[str, Any]] = []
    missing_dates: list[str] = []
    trigger_counts: collections.Counter[str] = collections.Counter()

    cur = start
    while cur <= end:
        ds = cur.isoformat()
        p = daily_dir / f"{ds}.md"
        if p.exists():
            parsed = parse_daily_note(ds, p.read_text(encoding="utf-8"))
            entries.append(parsed)
            trigger_counts.update(parsed["trigger_tags"])
        else:
            missing_dates.append(ds)
        cur += dt.timedelta(days=1)

    averages = {
        key: _avg([e[key] for e in entries])
        for key in (
            "calories",
            "protein_g",
            "carbs_g",
            "fat_g",
            "fiber_g",
            "sodium_mg",
            "caffeine_mg",
            "weight_lb",
            "steps",
        )
    }

    notes_meta: list[dict[str, str]] = []
    if health_notes_dir and health_notes_dir.exists():
        for md in sorted(health_notes_dir.glob("*.md")):
            mtime = dt.datetime.fromtimestamp(md.stat().st_mtime, tz=ET).isoformat(
                timespec="seconds"
            )
            notes_meta.append({"name": md.name, "modified": mtime})

    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "days_logged": len(entries),
        "missing_dates": missing_dates,
        "averages": averages,
        "trigger_counts": dict(trigger_counts.most_common()),
        "entries": entries,
        "health_notes": notes_meta,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description="Roll up Health Bot daily logs.")
    parser.add_argument(
        "--daily-dir", default=str(DEFAULT_DAILY_DIR), help="Daily logs dir."
    )
    parser.add_argument(
        "--health-notes-dir",
        default=str(DEFAULT_HEALTH_NOTES),
        help="Obsidian Self/Health dir.",
    )
    parser.add_argument(
        "--days", type=int, default=7, help="Number of days (default: 7)."
    )
    parser.add_argument("--month", help="Calendar month YYYY-MM (overrides --days).")
    parser.add_argument("--end-date", help="End date YYYY-MM-DD (default: ET today).")
    args = parser.parse_args(argv)

    result = build_rollup(
        Path(args.daily_dir),
        days=args.days,
        month=args.month,
        end_date=args.end_date,
        health_notes_dir=Path(args.health_notes_dir),
    )
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
