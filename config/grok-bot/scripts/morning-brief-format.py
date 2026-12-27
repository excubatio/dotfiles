#!/usr/bin/env python3
"""Format Morning Brief email (plain text + email-safe HTML) and validate constraints."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import escape_html, print_json, word_count

AMPM_RE = re.compile(
    r"\b(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*(?:AM|PM|a\.m\.|p\.m\.)\b", re.IGNORECASE
)


def format_morning_brief(
    data: dict[str, Any], *, max_words: int = 500
) -> dict[str, Any]:
    """Build Morning Brief text and HTML bodies and run validation checks."""
    warnings: list[str] = []
    if data.get("top_sales"):
        warnings.append("top_sales is not allowed in Morning Brief and was omitted")

    subject = str(data.get("subject") or "Morning Brief").strip()
    text_sections: list[str] = []
    html_parts: list[str] = []

    # 1. Today
    today_lines = [str(x).strip() for x in (data.get("today") or []) if str(x).strip()]
    if today_lines:
        text_sections.append("Today\n" + "\n".join(f"- {line}" for line in today_lines))
        html_parts.append(
            "<p><strong>Today</strong></p><ul>"
            + "".join(f"<li>{escape_html(line)}</li>" for line in today_lines)
            + "</ul>"
        )
    else:
        warnings.append("Missing Today section")

    # 2. Optional Today's Saint (4 bullets)
    saint_lines = [
        str(x).strip() for x in (data.get("todays_saint") or []) if str(x).strip()
    ]
    if saint_lines:
        if len(saint_lines) != 4:
            warnings.append(
                f"Today's Saint should have 4 bullets, got {len(saint_lines)}"
            )
        text_sections.append(
            "Today's Saint\n" + "\n".join(f"- {line}" for line in saint_lines)
        )
        html_parts.append(
            "<p><strong>Today's Saint</strong></p><ul>"
            + "".join(f"<li>{escape_html(line)}</li>" for line in saint_lines)
            + "</ul>"
        )

    # 3. Weather
    weather = str(data.get("weather") or "").strip()
    if weather:
        text_sections.append(f"Weather\n{weather}")
        html_parts.append(f"<p><strong>Weather</strong><br>{escape_html(weather)}</p>")
    else:
        warnings.append("Missing Weather section")

    # 4. Calendar (24-hour times)
    cal_items = data.get("calendar") or []
    cal_lines: list[str] = []
    for item in cal_items:
        if isinstance(item, dict):
            t_str = str(item.get("time") or "").strip()
            title = str(item.get("title") or "").strip()
            line = f"{t_str} {title}".strip() if t_str else title
        else:
            line = str(item).strip()
        if not line:
            continue
        if AMPM_RE.search(line):
            warnings.append(f"Non-24-hour time in Calendar: {line}")
        cal_lines.append(line)
    if cal_lines:
        text_sections.append(
            "Calendar\n" + "\n".join(f"- {line}" for line in cal_lines)
        )
        html_parts.append(
            "<p><strong>Calendar</strong></p><ul>"
            + "".join(f"<li>{escape_html(line)}</li>" for line in cal_lines)
            + "</ul>"
        )
    else:
        text_sections.append("Calendar\nNo events scheduled.")
        html_parts.append("<p><strong>Calendar</strong><br>No events scheduled.</p>")

    # 5. Tasks (indented under Overdue and Due today)
    tasks = data.get("tasks") or {}
    overdue = [str(x).strip() for x in (tasks.get("overdue") or []) if str(x).strip()]
    due_today = [
        str(x).strip() for x in (tasks.get("due_today") or []) if str(x).strip()
    ]
    for t_line in overdue + due_today:
        if AMPM_RE.search(t_line):
            warnings.append(f"Non-24-hour time in Tasks: {t_line}")

    task_text_lines: list[str] = ["Tasks"]
    task_html_parts: list[str] = ["<p><strong>Tasks</strong></p>"]
    if overdue:
        task_text_lines.append("Overdue")
        task_text_lines.extend(f"  - {item}" for item in overdue)
        task_html_parts.append(
            "<p>Overdue</p><ul>"
            + "".join(f"<li>{escape_html(item)}</li>" for item in overdue)
            + "</ul>"
        )
    if due_today:
        task_text_lines.append("Due today")
        task_text_lines.extend(f"  - {item}" for item in due_today)
        task_html_parts.append(
            "<p>Due today</p><ul>"
            + "".join(f"<li>{escape_html(item)}</li>" for item in due_today)
            + "</ul>"
        )
    if not overdue and not due_today:
        task_text_lines.append("No tasks due today.")
        task_html_parts.append("<p>No tasks due today.</p>")
    text_sections.append("\n".join(task_text_lines))
    html_parts.append("".join(task_html_parts))

    # 6. World News (final section)
    news_items = [
        str(x).strip() for x in (data.get("world_news") or []) if str(x).strip()
    ]
    if news_items:
        text_sections.append(
            "World News\n" + "\n".join(f"- {item}" for item in news_items)
        )
        html_parts.append(
            "<p><strong>World News</strong></p><ul>"
            + "".join(f"<li>{escape_html(item)}</li>" for item in news_items)
            + "</ul>"
        )
    else:
        warnings.append("Missing World News section")

    text_body = "\n\n".join(text_sections)
    html_body = "".join(html_parts)
    wc = word_count(text_body)
    within_limit = wc < max_words
    if not within_limit:
        warnings.append(f"Word count {wc} exceeds limit of {max_words}")

    return {
        "subject": subject,
        "text_body": text_body,
        "html_body": html_body,
        "word_count": wc,
        "max_words": max_words,
        "within_limit": within_limit,
        "warnings": warnings,
        "valid": len(warnings) == 0 and within_limit,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Format and validate Morning Brief email."
    )
    parser.add_argument("--input", help="Input JSON file path (default: stdin).")
    parser.add_argument(
        "--max-words", type=int, default=500, help="Word limit (default: 500)."
    )
    args = parser.parse_args(argv)

    if args.input:
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    else:
        data = json.load(sys.stdin)

    result = format_morning_brief(data, max_words=args.max_words)
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
