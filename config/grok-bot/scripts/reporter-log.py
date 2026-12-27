#!/usr/bin/env python3
"""Trim, deduplicate, and export entries from Reporter's reported.md log."""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import DEFAULT_VAULT, parse_date, print_json, run_markdownlint

DEFAULT_LOG = Path("/home/box/Notes/Computers/AI/Agents/Personal Reporter/reported.md")
ENTRY_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*<?(https?://[^>\s]+)>?\s*$"
)


def parse_entries(markdown: str) -> list[dict[str, str]]:
    """Extract structured entries from reported.md, deduplicating by URL/headline."""
    entries: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for line in markdown.splitlines():
        m = ENTRY_RE.match(line.strip())
        if not m:
            continue
        date_s, area, status, headline, url = (g.strip() for g in m.groups())
        key = (url.lower(), headline.lower())
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            {
                "date": date_s,
                "area": area,
                "status": status,
                "headline": headline,
                "url": url,
            }
        )
    return entries


def trim_log_markdown(
    markdown: str,
    *,
    days: int = 30,
    today: str | dt.date | None = None,
) -> tuple[str, dict[str, int]]:
    """Drop entries older than days and deduplicate remaining entry lines."""
    ref = parse_date(today)
    cutoff = ref - dt.timedelta(days=days)
    kept_lines: list[str] = []
    seen_entries: set[str] = set()
    removed_old = 0
    removed_dup = 0
    kept_entries = 0

    for raw_line in markdown.splitlines():
        stripped = raw_line.strip()
        m = ENTRY_RE.match(stripped)
        if not m:
            kept_lines.append(raw_line)
            continue
        entry_date = dt.date.fromisoformat(m.group(1))
        if entry_date < cutoff:
            removed_old += 1
            continue
        norm_line = (
            f"{m.group(1)} | {m.group(2).strip()} | {m.group(3).strip()} | "
            f"{m.group(4).strip()} | <{m.group(5).strip()}>"
        )
        if norm_line in seen_entries:
            removed_dup += 1
            continue
        seen_entries.add(norm_line)
        kept_entries += 1
        kept_lines.append(norm_line)

    cleaned: list[str] = []
    blanks = 0
    for ln in kept_lines:
        if ln.strip() == "":
            blanks += 1
            if blanks <= 1:
                cleaned.append("")
        else:
            blanks = 0
            cleaned.append(ln)

    result = "\n".join(cleaned).rstrip() + "\n"
    stats = {
        "kept": kept_entries,
        "removed_old": removed_old,
        "removed_duplicates": removed_dup,
    }
    return result, stats


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Inspect or trim Reporter reported.md log."
    )
    parser.add_argument("--file", default=str(DEFAULT_LOG), help="Path to reported.md.")
    parser.add_argument(
        "--urls", action="store_true", help="Output compact deduplicated JSON."
    )
    parser.add_argument(
        "--trim", action="store_true", help="Trim entries older than --days."
    )
    parser.add_argument(
        "--days", type=int, default=30, help="Retention window in days."
    )
    parser.add_argument("--date", help="Reference date YYYY-MM-DD (default: ET today).")
    parser.add_argument(
        "--dry-run", action="store_true", help="Do not write file when trimming."
    )
    parser.add_argument(
        "--vault", default=str(DEFAULT_VAULT), help="Obsidian vault root."
    )
    parser.add_argument(
        "--no-lint", action="store_true", help="Skip markdownlint-cli2."
    )
    args = parser.parse_args(argv)

    path = Path(args.file)
    if not path.exists():
        print_json({"error": f"Log file not found: {path}"})
        return 1

    text = path.read_text(encoding="utf-8")
    if args.trim:
        trimmed, stats = trim_log_markdown(text, days=args.days, today=args.date)
        lint: dict[str, Any] = {"ok": True, "skipped": True}
        if not args.dry_run:
            path.write_text(trimmed, encoding="utf-8")
            if not args.no_lint:
                lint = run_markdownlint([path], vault=args.vault)
        print_json(
            {
                "file": str(path),
                "dry_run": args.dry_run,
                "stats": stats,
                "lint": lint,
            }
        )
        return 0 if lint.get("ok", True) else 1

    entries = parse_entries(text)
    print_json({"file": str(path), "count": len(entries), "entries": entries})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
