#!/usr/bin/env python3
"""Format Weekly Market Wrap email (plain text + email-safe HTML) and validate length."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import escape_html, print_json, word_count


def _fmt_signed(val: float | None, suffix: str = "%", decimals: int = 2) -> str:
    if val is None:
        return "n/a"
    sign = "+" if val > 0 else ""
    if decimals == 0:
        return f"{sign}{round(val)}{suffix}"
    return f"{sign}{val:.{decimals}f}{suffix}"


def _fmt_level(val: float | None, prefix: str = "", suffix: str = "") -> str:
    if val is None:
        return "n/a"
    if abs(val) >= 1000:
        return f"{prefix}{val:,.2f}{suffix}"
    return f"{prefix}{val:.2f}{suffix}"


def format_scoreboard_lines(scoreboard: dict[str, Any]) -> list[str]:
    """Build compact scoreboard lines from market-wrap-scoreboard.py output."""
    assets = scoreboard.get("assets") or {}
    lines: list[str] = []

    def _pct_line(key: str, prefix: str = "") -> None:
        item = assets.get(key) or {}
        if item.get("value") is None:
            return
        label = item.get("label", key)
        lvl = _fmt_level(item.get("value"), prefix=prefix)
        chg = _fmt_signed(item.get("change_pct"), "%", 2)
        lines.append(f"{label}: {lvl} ({chg})")

    for key, prefix in (
        ("sp500", ""),
        ("dow", ""),
        ("nasdaq", ""),
        ("russell2000", ""),
        ("wti", "$"),
        ("gold", "$"),
        ("dxy", ""),
        ("btc", "$"),
    ):
        _pct_line(key, prefix=prefix)

    vix = assets.get("vix") or {}
    if vix.get("value") is not None:
        lines.append(
            f"VIX: {_fmt_level(vix['value'])} ({_fmt_signed(vix.get('change_points'), ' pts', 2)})"
        )

    for key in ("us2y", "us10y", "mortgage30y"):
        item = assets.get(key) or {}
        if item.get("value") is None:
            continue
        label = item.get("label", key)
        bp = _fmt_signed(item.get("change_bp"), " bp", 0)
        lines.append(f"{label}: {item['value']:.2f}% ({bp})")

    return lines


def format_market_wrap(
    scoreboard: dict[str, Any],
    model: dict[str, Any],
    *,
    max_words: int = 500,
) -> dict[str, Any]:
    """Produce subject, text_body, html_body, word_count, and within_limit flag."""
    week_end = dt.date.fromisoformat(scoreboard["weekEnd"])
    subject = f"Weekly Market Wrap — Week Ended Friday, {week_end.strftime('%B')} {week_end.day}"

    sb_lines = format_scoreboard_lines(scoreboard)
    best = scoreboard.get("best_sectors") or []
    worst = scoreboard.get("worst_sectors") or []

    sector_lines: list[str] = []
    if best:
        best_str = ", ".join(
            f"{s['name']} ({_fmt_signed(s.get('change_pct'), '%', 2)})" for s in best
        )
        sector_lines.append(f"Leaders: {best_str}")
    if worst:
        worst_str = ", ".join(
            f"{s['name']} ({_fmt_signed(s.get('change_pct'), '%', 2)})" for s in worst
        )
        sector_lines.append(f"Laggards: {worst_str}")

    themes: list[str] = [
        str(x).strip() for x in (model.get("key_themes") or []) if str(x).strip()
    ]
    watch: list[str] = [
        str(x).strip() for x in (model.get("watch_next_week") or []) if str(x).strip()
    ]
    further: list[str] = [
        str(x).strip() for x in (model.get("further_ahead") or []) if str(x).strip()
    ]
    sources: list[str] = [
        str(x).strip() for x in (model.get("sources") or []) if str(x).strip()
    ]

    text_sections: list[str] = []
    html_parts: list[str] = []

    def add_section(title: str, items: list[str]) -> None:
        if not items:
            return
        text_sections.append(title + "\n" + "\n".join(f"- {item}" for item in items))
        li_html = "".join(f"<li>{escape_html(item)}</li>" for item in items)
        html_parts.append(
            f"<p><strong>{escape_html(title)}</strong></p><ul>{li_html}</ul>"
        )

    add_section("Scoreboard", sb_lines)
    add_section("S&P 500 Sectors", sector_lines)
    add_section("Key Themes", themes)
    add_section("Watch Next Week", watch)
    add_section("Further Ahead", further)
    if sources:
        text_sections.append("Sources: " + ", ".join(sources))
        html_parts.append(
            f"<p><strong>Sources:</strong> {escape_html(', '.join(sources))}</p>"
        )

    text_body = "\n\n".join(text_sections)
    html_body = "".join(html_parts)
    wc = word_count(text_body)
    return {
        "subject": subject,
        "text_body": text_body,
        "html_body": html_body,
        "word_count": wc,
        "max_words": max_words,
        "within_limit": wc < max_words,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description="Format Weekly Market Wrap email.")
    parser.add_argument("--scoreboard", required=True, help="Scoreboard JSON path.")
    parser.add_argument(
        "--model",
        help="Model JSON path (key_themes, watch_next_week, further_ahead, sources); default stdin.",
    )
    parser.add_argument(
        "--max-words", type=int, default=500, help="Word limit (default: 500)."
    )
    args = parser.parse_args(argv)

    scoreboard = json.loads(Path(args.scoreboard).read_text(encoding="utf-8"))
    if args.model:
        model = json.loads(Path(args.model).read_text(encoding="utf-8"))
    else:
        model = json.load(sys.stdin)

    result = format_market_wrap(scoreboard, model, max_words=args.max_words)
    print_json(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
