#!/usr/bin/env python3
"""CLI for checking and atomically writing unified Grok Bot routine state files."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import check_state, print_json, week_start_et, write_state


def build_parser() -> argparse.ArgumentParser:
    """Build argument parser for state CLI."""
    parser = argparse.ArgumentParser(
        description="Check or atomically write Grok Bot routine state files.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check if routine already completed.")
    p_check.add_argument("path", help="Path to state JSON file.")
    p_check.add_argument(
        "--mode",
        choices=["daily", "weekly"],
        default="daily",
        help="Guard granularity (default: daily).",
    )
    p_check.add_argument("--date", help="Target date YYYY-MM-DD (default: ET today).")

    p_write = sub.add_parser("write", help="Atomically write routine state JSON.")
    p_write.add_argument("path", help="Path to state JSON file.")
    p_write.add_argument(
        "--status",
        choices=["completed", "failed", "in_progress"],
        required=True,
    )
    p_write.add_argument("--date", help="Run date YYYY-MM-DD (default: ET today).")
    p_write.add_argument(
        "--week-start",
        help="Optional weekStart YYYY-MM-DD (or 'auto' for current ET Monday).",
    )
    p_write.add_argument("--last-error", default="", help="Error summary if failed.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = build_parser().parse_args(argv)
    if args.command == "check":
        result = check_state(args.path, mode=args.mode, target_date=args.date)
        print_json(result)
        return 0
    week_start = args.week_start
    if week_start == "auto":
        week_start = week_start_et(args.date).isoformat()
    payload = write_state(
        args.path,
        status=args.status,
        date=args.date,
        week_start=week_start,
        last_error=args.last_error,
    )
    print_json(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
