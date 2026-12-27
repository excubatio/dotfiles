#!/usr/bin/env python3
"""Fetch Weekly Market Wrap scoreboard data from public endpoints.

Outputs JSON with closing levels and weekly changes for major indices,
commodities, FX, crypto, VIX, 2y/10y Treasury yields, 30-year mortgage rate,
and the 11 S&P 500 sector ETFs (plus top/bottom 3 sectors).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import (
    DEFAULT_UA,
    ET,
    check_state,
    http_get,
    next_week_range,
    parse_date,
    print_json,
    week_start_et,
)

DEFAULT_STATE = Path("/home/box/agent-data/weekly-market-wrap/run-state.json")

SCOREBOARD_SYMBOLS: list[tuple[str, str, str]] = [
    ("dow", "Dow", "^DJI"),
    ("sp500", "S&P 500", "^GSPC"),
    ("nasdaq", "Nasdaq", "^IXIC"),
    ("russell2000", "Russell 2000", "^RUT"),
    ("wti", "WTI Crude", "CL=F"),
    ("gold", "Gold", "GC=F"),
    ("dxy", "US Dollar Index", "DX-Y.NYB"),
    ("btc", "Bitcoin", "BTC-USD"),
    ("vix", "VIX", "^VIX"),
]

SECTOR_ETFS: list[tuple[str, str]] = [
    ("XLK", "Technology"),
    ("XLF", "Financials"),
    ("XLV", "Health Care"),
    ("XLE", "Energy"),
    ("XLI", "Industrials"),
    ("XLY", "Consumer Discretionary"),
    ("XLP", "Consumer Staples"),
    ("XLU", "Utilities"),
    ("XLB", "Materials"),
    ("XLRE", "Real Estate"),
    ("XLC", "Communication Services"),
]


def _extract_weekly_pair(
    points: list[tuple[dt.date, float]],
    week_monday: dt.date,
    week_friday: dt.date,
) -> tuple[tuple[dt.date, float] | None, tuple[dt.date, float] | None]:
    """Return (latest_in_week_or_recent, prior_week_close) from sorted (date, val) pairs."""
    if not points:
        return None, None
    sorted_pts = sorted(points, key=lambda item: item[0])
    in_week = [p for p in sorted_pts if week_monday <= p[0] <= week_friday]
    latest = in_week[-1] if in_week else sorted_pts[-1]
    prior_candidates = [p for p in sorted_pts if p[0] < week_monday]
    prior = (
        prior_candidates[-1]
        if prior_candidates
        else (sorted_pts[-2] if len(sorted_pts) >= 2 else None)
    )
    return latest, prior


def _fetch_yahoo_json(symbol: str) -> tuple[int | None, str, str | None]:
    """Fetch Yahoo Finance chart JSON via curl (if available) with query2 fallback on 429."""
    encoded = urllib.parse.quote(symbol, safe="")
    hosts = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
    last_status: int | None = None
    last_body = ""
    last_err: str | None = None
    for idx, host in enumerate(hosts):
        url = f"https://{host}/v8/finance/chart/{encoded}?range=1mo&interval=1d"
        if shutil.which("curl"):
            marker = "\n__HTTP_STATUS__:"
            proc = subprocess.run(
                [
                    "curl",
                    "-sS",
                    "--max-time",
                    "15",
                    "-A",
                    "Mozilla/5.0",
                    "-w",
                    f"{marker}%{{http_code}}",
                    url,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and marker in proc.stdout:
                body, code_s = proc.stdout.rsplit(marker, 1)
                try:
                    status = int(code_s.strip())
                except ValueError:
                    status = None
                err = None if status == 200 else f"HTTP {status}"
            else:
                status, body, err = (
                    None,
                    "",
                    proc.stderr.strip() or f"curl exit {proc.returncode}",
                )
        else:
            status, body, err = http_get(
                url, headers={"User-Agent": DEFAULT_UA}, timeout=15
            )
        last_status, last_body, last_err = status, body, err
        if status == 200:
            return status, body, None
        if status == 429 and idx == 0:
            time.sleep(0.5)
            continue
        break
    return last_status, last_body, last_err


def fetch_yahoo_series(
    symbol: str,
    week_monday: dt.date,
    week_friday: dt.date,
) -> dict[str, Any]:
    """Fetch daily closes from Yahoo Finance chart API and compute weekly change."""
    status, body, err = _fetch_yahoo_json(symbol)
    if err or status != 200:
        return {"symbol": symbol, "value": None, "error": err or f"HTTP {status}"}
    try:
        payload = json.loads(body)
        result = payload["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        closes = result["indicators"]["quote"][0].get("close") or []
        points: list[tuple[dt.date, float]] = []
        for ts, close in zip(timestamps, closes):
            if close is None:
                continue
            d = dt.datetime.fromtimestamp(ts, tz=ET).date()
            points.append((d, float(close)))
        # Deduplicate same date keeping latest
        by_date: dict[dt.date, float] = {}
        for d, val in points:
            by_date[d] = val
        deduped = sorted(by_date.items())
        latest, prior = _extract_weekly_pair(deduped, week_monday, week_friday)
        if latest is None:
            return {
                "symbol": symbol,
                "value": None,
                "error": "No valid closes returned",
            }
        val = round(latest[1], 2)
        out: dict[str, Any] = {
            "symbol": symbol,
            "date": latest[0].isoformat(),
            "value": val,
            "prior_date": prior[0].isoformat() if prior else None,
            "prior_value": round(prior[1], 2) if prior else None,
            "change_points": round(latest[1] - prior[1], 2) if prior else None,
            "change_pct": (
                round(((latest[1] - prior[1]) / prior[1]) * 100.0, 2)
                if prior and prior[1] != 0
                else None
            ),
            "error": None,
        }
        return out
    except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError) as exc:
        return {"symbol": symbol, "value": None, "error": f"Parse error: {exc}"}


def parse_treasury_csv(
    csv_text: str,
    week_monday: dt.date,
    week_friday: dt.date,
) -> dict[str, dict[str, Any]]:
    """Parse U.S. Treasury daily yield curve CSV for 2 Yr and 10 Yr yields."""
    reader = csv.DictReader(io.StringIO(csv_text))
    series: dict[str, list[tuple[dt.date, float]]] = {"us2y": [], "us10y": []}
    for row in reader:
        raw_date = (row.get("Date") or "").strip()
        if not raw_date:
            continue
        try:
            d = dt.datetime.strptime(raw_date, "%m/%d/%Y").date()
        except ValueError:
            continue
        for key, col in (("us2y", "2 Yr"), ("us10y", "10 Yr")):
            raw_val = (row.get(col) or "").strip()
            if raw_val:
                try:
                    series[key].append((d, float(raw_val)))
                except ValueError:
                    pass
    out: dict[str, dict[str, Any]] = {}
    for key, label in (("us2y", "2-Year Treasury"), ("us10y", "10-Year Treasury")):
        latest, prior = _extract_weekly_pair(series[key], week_monday, week_friday)
        if latest is None:
            out[key] = {
                "label": label,
                "value": None,
                "error": "No Treasury rows found",
            }
        else:
            bp = round((latest[1] - prior[1]) * 100) if prior else None
            out[key] = {
                "label": label,
                "date": latest[0].isoformat(),
                "value": round(latest[1], 2),
                "prior_date": prior[0].isoformat() if prior else None,
                "prior_value": round(prior[1], 2) if prior else None,
                "change_bp": bp,
                "error": None,
            }
    return out


def fetch_treasury_yields(
    week_monday: dt.date,
    week_friday: dt.date,
) -> dict[str, dict[str, Any]]:
    """Fetch 2y and 10y yields from home.treasury.gov daily yield curve CSV."""
    year = week_friday.year
    url = (
        f"https://home.treasury.gov/resource-center/data-chart-center/"
        f"interest-rates/daily-treasury-rates.csv/{year}/all"
        f"?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
    )
    status, body, err = http_get(url, timeout=20)
    if err or status != 200:
        msg = err or f"HTTP {status}"
        return {
            "us2y": {"label": "2-Year Treasury", "value": None, "error": msg},
            "us10y": {"label": "10-Year Treasury", "value": None, "error": msg},
        }
    return parse_treasury_csv(body, week_monday, week_friday)


def parse_freddie_pmms_csv(csv_text: str) -> dict[str, Any]:
    """Parse Freddie Mac PMMS_history.csv for the latest 30-year fixed mortgage rate."""
    rows: list[tuple[dt.date, float]] = []
    reader = csv.reader(io.StringIO(csv_text))
    for idx, row in enumerate(reader):
        if idx == 0 or len(row) < 2:
            continue
        raw_date = row[0].strip()
        raw_rate = row[1].strip()
        if not raw_date or not raw_rate:
            continue
        try:
            d = dt.datetime.strptime(raw_date, "%m/%d/%Y").date()
            rate = float(raw_rate)
            rows.append((d, rate))
        except ValueError:
            continue
    if not rows:
        return {
            "label": "30-Year Fixed Mortgage",
            "value": None,
            "error": "No PMMS rows",
        }
    rows.sort(key=lambda item: item[0])
    latest = rows[-1]
    prior = rows[-2] if len(rows) >= 2 else None
    bp = round((latest[1] - prior[1]) * 100) if prior else None
    return {
        "label": "30-Year Fixed Mortgage",
        "date": latest[0].isoformat(),
        "value": round(latest[1], 2),
        "prior_date": prior[0].isoformat() if prior else None,
        "prior_value": round(prior[1], 2) if prior else None,
        "change_bp": bp,
        "error": None,
    }


def fetch_mortgage_rate() -> dict[str, Any]:
    """Fetch 30-year fixed mortgage rate from Freddie Mac PMMS history CSV."""
    url = "https://www.freddiemac.com/pmms/docs/PMMS_history.csv"
    status, body, err = http_get(url, timeout=20)
    if err or status != 200:
        return {
            "label": "30-Year Fixed Mortgage",
            "value": None,
            "error": err or f"HTTP {status}",
        }
    return parse_freddie_pmms_csv(body)


def build_scoreboard(target_date: dt.date) -> dict[str, Any]:
    """Gather all scoreboard assets, yields, mortgage rate, and sector ETFs."""
    week_monday = week_start_et(target_date)
    week_friday = week_monday + dt.timedelta(days=4)
    next_mon, next_fri = next_week_range(target_date)

    assets: dict[str, Any] = {}
    for key, label, symbol in SCOREBOARD_SYMBOLS:
        item = fetch_yahoo_series(symbol, week_monday, week_friday)
        item["label"] = label
        item["unit"] = "points" if key == "vix" else "pct"
        assets[key] = item

    yields = fetch_treasury_yields(week_monday, week_friday)
    assets["us2y"] = yields["us2y"]
    assets["us10y"] = yields["us10y"]
    assets["mortgage30y"] = fetch_mortgage_rate()

    sectors: list[dict[str, Any]] = []
    for symbol, name in SECTOR_ETFS:
        item = fetch_yahoo_series(symbol, week_monday, week_friday)
        item["name"] = name
        sectors.append(item)

    valid_sectors = [s for s in sectors if s.get("change_pct") is not None]
    ranked = sorted(valid_sectors, key=lambda s: float(s["change_pct"]), reverse=True)

    return {
        "already_done": False,
        "weekStart": week_monday.isoformat(),
        "weekEnd": week_friday.isoformat(),
        "nextWeekStart": next_mon,
        "nextWeekEnd": next_fri,
        "assets": assets,
        "sectors": sectors,
        "best_sectors": ranked[:3],
        "worst_sectors": list(reversed(ranked[-3:])) if ranked else [],
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description="Fetch Weekly Market Wrap scoreboard.")
    parser.add_argument("--state", default=str(DEFAULT_STATE), help="State file path.")
    parser.add_argument("--date", help="Reference date YYYY-MM-DD (default: ET today).")
    parser.add_argument("--force", action="store_true", help="Ignore completion guard.")
    parser.add_argument("--out", help="Optional output file path.")
    args = parser.parse_args(argv)

    target_date = parse_date(args.date)
    if not args.force:
        guard = check_state(args.state, mode="weekly", target_date=target_date)
        if guard["already_done"]:
            payload = {
                "already_done": True,
                "weekStart": guard["target"],
                "state": guard["state"],
            }
            print_json(payload)
            return 0

    data = build_scoreboard(target_date)
    if args.out:
        Path(args.out).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print_json(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
