#!/usr/bin/env python3
"""Update Active Sales and footer in Sale Watch State.md, sort alphabetically, and lint."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import DEFAULT_VAULT, parse_date, print_json, run_markdownlint

DEFAULT_STATE_NOTE = Path(
    "/home/box/Notes/Computers/AI/Agents/Sale Watch/Sale Watch State.md"
)


def _format_bullet(item: dict[str, Any] | str) -> tuple[str, str]:
    """Return (sort_key, markdown_bullet) for an active sale entry."""
    if isinstance(item, str):
        line = item.strip()
        if not line.startswith("- "):
            line = f"- {line}"
        m = re.match(r"^-\s+\*\*([^*]+)\*\*", line)
        key = m.group(1).strip().lower() if m else line.lower()
        return key, line
    shop = str(item["shop"]).strip()
    desc = str(item["description"]).strip()
    url = str(item.get("url") or "").strip()
    bullet = f"- **{shop}**: {desc}"
    if url:
        bullet += f" [Shop]({url})"
    return shop.lower(), bullet


def update_sale_watch_markdown(
    markdown: str,
    sales: list[dict[str, Any] | str],
    *,
    date_str: str | None = None,
) -> str:
    """Replace Active Sales bullets and italic Updated footer while preserving everything else."""
    d = parse_date(date_str)
    footer = (
        f"*Updated {d.strftime('%B')} {d.day}, {d.year} (ET). "
        f"Only currently active qualifying online sales shown.*"
    )
    formatted = sorted((_format_bullet(s) for s in sales), key=lambda pair: pair[0])
    bullets_block = (
        "\n".join(b for _, b in formatted) if formatted else "- None currently active."
    )

    lines = markdown.splitlines()
    active_idx = None
    for idx, line in enumerate(lines):
        if line.strip() == "## Active Sales":
            active_idx = idx
            break
    if active_idx is None:
        raise ValueError("Could not find '## Active Sales' section")

    body_start = active_idx + 1
    while body_start < len(lines):
        s = lines[body_start].strip()
        if s.startswith(("- ", "*Updated ", "#")):
            break
        body_start += 1

    tail_idx = body_start
    while tail_idx < len(lines):
        s = lines[tail_idx].strip()
        if s.startswith("#") and not s.startswith("## "):
            break
        if s.startswith("## "):
            break
        tail_idx += 1

    prefix = lines[:body_start]
    while prefix and prefix[-1].strip() == "":
        prefix.pop()
    suffix = lines[tail_idx:]
    while suffix and suffix[0].strip() == "":
        suffix.pop(0)

    new_lines = prefix + ["", bullets_block, "", footer]
    if suffix:
        new_lines.extend([""] + suffix)
    return "\n".join(new_lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description="Finalize Sale Watch State.md.")
    parser.add_argument("--sales", help="JSON file of active sales (default: stdin).")
    parser.add_argument(
        "--state-note", default=str(DEFAULT_STATE_NOTE), help="Sale Watch State.md"
    )
    parser.add_argument("--date", help="Date YYYY-MM-DD (default: ET today).")
    parser.add_argument(
        "--vault", default=str(DEFAULT_VAULT), help="Obsidian vault root."
    )
    parser.add_argument(
        "--no-lint", action="store_true", help="Skip markdownlint-cli2."
    )
    args = parser.parse_args(argv)

    if args.sales:
        sales = json.loads(Path(args.sales).read_text(encoding="utf-8"))
    else:
        sales = json.load(sys.stdin)

    note_path = Path(args.state_note)
    original = note_path.read_text(encoding="utf-8")
    updated = update_sale_watch_markdown(original, sales, date_str=args.date)
    note_path.write_text(updated, encoding="utf-8")

    lint = {"ok": True, "skipped": True}
    if not args.no_lint:
        lint = run_markdownlint([note_path], vault=args.vault)

    print_json(
        {
            "updated": str(note_path),
            "sales_count": len(sales),
            "changed": updated != original,
            "lint": lint,
        }
    )
    return 0 if lint.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
