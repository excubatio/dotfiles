#!/usr/bin/env python3
"""Compute 80/15/5 portfolio allocation drift and Finance note staleness."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import ET, http_get, print_json, today_et

DEFAULT_FINANCE_DIR = Path("/home/box/Notes/Finance")
DEFAULT_PORTFOLIO = DEFAULT_FINANCE_DIR / "Portfolio Allocations.md"

TARGETS = {"us_equity": 80.0, "intl_equity": 15.0, "cash_short_term": 5.0}

TICKER_BUCKETS: dict[str, str] = {
    "VTI": "us_equity",
    "FXAIX": "us_equity",
    "VXUS": "intl_equity",
    "SGOV": "cash_short_term",
    "SPAXX": "cash_short_term",
}

STABLE_ONE_DOLLAR = {"SPAXX"}


def parse_portfolio_markdown(markdown: str) -> dict[str, Any]:
    """Extract Last updated date and share holdings from Portfolio Allocations.md."""
    last_updated: str | None = None
    m_upd = re.search(r"\*Last updated:\s*([^*]+)\*", markdown, re.IGNORECASE)
    if m_upd:
        raw = m_upd.group(1).strip()
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%B %d, %Y"):
            try:
                last_updated = dt.datetime.strptime(raw, fmt).date().isoformat()
                break
            except ValueError:
                pass
        if last_updated is None:
            last_updated = raw

    section = "root"
    holdings: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            continue
        m_shares = re.match(
            r"^-\s+([A-Za-z0-9 .-]+?):\s*([\d,]+(?:\.\d+)?)\s+shares\b",
            line,
        )
        if m_shares:
            asset = m_shares.group(1).strip()
            shares = float(m_shares.group(2).replace(",", ""))
            entry = {"account": section, "asset": asset, "shares": shares}
            if asset in TICKER_BUCKETS:
                entry["bucket"] = TICKER_BUCKETS[asset]
                holdings.append(entry)
            else:
                excluded.append(entry)

    return {"last_updated": last_updated, "holdings": holdings, "excluded": excluded}


def fetch_price(ticker: str) -> tuple[float | None, str | None]:
    """Fetch latest market price for a ticker (returns 1.0 for money market funds)."""
    if ticker in STABLE_ONE_DOLLAR:
        return 1.0, None
    encoded = urllib.parse.quote(ticker, safe="")
    last_err = "No data"
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{encoded}?range=5d&interval=1d"
        if shutil.which("curl"):
            proc = subprocess.run(
                ["curl", "-sS", "--max-time", "15", "-A", "Mozilla/5.0", url],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                last_err = proc.stderr.strip() or f"curl exit {proc.returncode}"
                continue
            body = proc.stdout
        else:
            status, body, err = http_get(
                url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15
            )
            if err or status != 200:
                last_err = err or f"HTTP {status}"
                continue
        try:
            payload = json.loads(body)
            meta = payload["chart"]["result"][0]["meta"]
            price = meta.get("regularMarketPrice") or meta.get("chartPreviousClose")
            if price is not None:
                return round(float(price), 4), None
            last_err = "No price in Yahoo response"
        except (
            json.JSONDecodeError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
        ) as exc:
            last_err = f"Parse error: {exc}"
    return None, last_err


def compute_drift(
    parsed: dict[str, Any],
    prices: dict[str, float | None],
) -> dict[str, Any]:
    """Compute dollar values, allocation percentages, and drift vs 80/15/5 targets."""
    bucket_values = {"us_equity": 0.0, "intl_equity": 0.0, "cash_short_term": 0.0}
    missing_prices: list[str] = []
    valued_holdings: list[dict[str, Any]] = []

    for h in parsed["holdings"]:
        ticker = h["asset"]
        price = prices.get(ticker)
        if price is None:
            if ticker not in missing_prices:
                missing_prices.append(ticker)
            valued_holdings.append({**h, "price": None, "value": None})
            continue
        val = round(h["shares"] * price, 2)
        bucket_values[h["bucket"]] += val
        valued_holdings.append({**h, "price": price, "value": val})

    total = round(sum(bucket_values.values()), 2)
    allocations: dict[str, Any] = {}
    for bucket, target in TARGETS.items():
        val = round(bucket_values[bucket], 2)
        pct = round((val / total) * 100.0, 2) if total > 0 else None
        drift = round(pct - target, 2) if pct is not None else None
        allocations[bucket] = {
            "value": val,
            "current_pct": pct,
            "target_pct": target,
            "drift_pct_pts": drift,
        }

    return {
        "total_core_value": total,
        "allocations": allocations,
        "missing_prices": missing_prices,
        "holdings": valued_holdings,
        "excluded_non_core": parsed["excluded"],
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Compute 80/15/5 portfolio drift and staleness."
    )
    parser.add_argument(
        "--portfolio", default=str(DEFAULT_PORTFOLIO), help="Portfolio note path."
    )
    parser.add_argument(
        "--prices", help="Optional JSON map of ticker->price (offline mode)."
    )
    parser.add_argument(
        "--no-fetch", action="store_true", help="Skip live Yahoo price fetches."
    )
    args = parser.parse_args(argv)

    portfolio_path = Path(args.portfolio)
    if not portfolio_path.exists():
        print_json({"error": f"Portfolio note not found: {portfolio_path}"})
        return 1

    parsed = parse_portfolio_markdown(portfolio_path.read_text(encoding="utf-8"))
    tickers = sorted({h["asset"] for h in parsed["holdings"]})
    prices: dict[str, float | None] = {}
    price_errors: dict[str, str] = {}

    if args.prices:
        prices = json.loads(Path(args.prices).read_text(encoding="utf-8"))
    elif not args.no_fetch:
        for t in tickers:
            p, err = fetch_price(t)
            prices[t] = p
            if err:
                price_errors[t] = err

    drift = compute_drift(parsed, prices)

    today = today_et()
    stale_days = None
    if parsed["last_updated"]:
        try:
            d = dt.date.fromisoformat(parsed["last_updated"])
            stale_days = (today - d).days
        except ValueError:
            pass

    notes_staleness: list[dict[str, Any]] = []
    fin_dir = portfolio_path.parent
    for name in (
        "Portfolio Allocations.md",
        "Financial Summary.md",
        "Investment Policy Statement.md",
    ):
        p = fin_dir / name
        if p.exists():
            m_dt = dt.datetime.fromtimestamp(p.stat().st_mtime, tz=ET)
            notes_staleness.append(
                {
                    "note": name,
                    "modified": m_dt.date().isoformat(),
                    "age_days": (today - m_dt.date()).days,
                }
            )

    print_json(
        {
            "date": today.isoformat(),
            "portfolio_last_updated": parsed["last_updated"],
            "portfolio_stale_days": stale_days,
            "notes_staleness": notes_staleness,
            "price_errors": price_errors,
            **drift,
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
