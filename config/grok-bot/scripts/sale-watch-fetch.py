#!/usr/bin/env python3
"""Fetch Monitored Shops from Sale Watch State.md, diff snapshots, and classify sites."""

from __future__ import annotations

import argparse
import difflib
import html
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import DEFAULT_UA, http_get, print_json

DEFAULT_STATE_NOTE = Path(
    "/home/box/Notes/Computers/AI/Agents/Sale Watch/Sale Watch State.md"
)
DEFAULT_SNAPSHOTS_DIR = Path("/home/box/agent-data/sale-watch/snapshots")

FALLBACK_SHOP_URLS: dict[str, str] = {
    "aran crafts": "https://arancrafts.com/sale/",
    "ascension press": "https://ascensionpress.com/",
    "boston college bookstore": (
        "https://www.bkstr.com/bostoncollegestore/shop/clothing-accessories-sale-and-clearance"
    ),
    "j.crew": "https://www.jcrew.com/sale",
    "johnston & murphy": "https://www.johnstonmurphy.com/c/sale/jmholiday-sale",
    "levi's": "https://www.levi.com/US/en_US/sale/c/levi_clothing_sale_us",
    "new jersey devils (nhl shop)": (
        "https://shop.nhl.com/new-jersey-devils/t-47045202+z-9102782-511447169"
    ),
    "patagonia": "https://www.patagonia.com/shop/web-specials",
    "shodan.io": "https://account.shodan.io/billing",
    "tecovas": "https://www.tecovas.com/shop?collection=last-call",
    "vuori": "https://vuoriclothing.com/collections/sale",
    "word on fire": "https://bookstore.wordonfire.org/",
}

BLOCK_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"access denied",
        r"just a moment",
        r"enable javascript",
        r"attention required",
        r"cloudflare",
        r"perimeterx",
        r"px-captcha",
        r"bot detection",
        r"down for maintenance",
        r"scheduled maintenance",
        r"verify you are human",
    )
]


def _normalize_name(name: str) -> str:
    cleaned = name.replace("\u2019", "'").replace("\u2018", "'").strip().lower()
    return re.sub(r"\s+", " ", cleaned)


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", _normalize_name(name)).strip("-") or "shop"


def parse_monitored_shops(markdown: str) -> list[dict[str, str]]:
    """Parse Monitored Shops and existing Active Sales URLs from Sale Watch State.md."""
    active_urls: dict[str, str] = {}
    in_monitored = False
    in_active = False
    shops: list[str] = []

    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            heading = line[3:].strip().lower()
            in_monitored = heading == "monitored shops"
            in_active = heading == "active sales"
            continue
        if in_monitored and line.startswith("- "):
            shop_name = line[2:].strip()
            if shop_name:
                shops.append(shop_name)
        elif in_active and line.startswith("- **"):
            m = re.match(
                r"^-\s+\*\*([^*]+)\*\*.*\[(?:Shop|Link)\]\((https?://[^)]+)\)",
                line,
            )
            if m:
                active_urls[_normalize_name(m.group(1))] = m.group(2).strip()

    results: list[dict[str, str]] = []
    for shop in shops:
        norm = _normalize_name(shop)
        base_norm = re.sub(r"\s*\([^)]*\)\s*$", "", norm).strip()
        url = (
            active_urls.get(norm)
            or active_urls.get(base_norm)
            or FALLBACK_SHOP_URLS.get(norm)
            or FALLBACK_SHOP_URLS.get(base_norm)
            or ""
        )
        results.append({"shop": shop, "slug": _slugify(shop), "url": url})
    return results


def strip_html_to_text(raw_html: str) -> str:
    """Strip scripts, styles, and HTML tags into normalized readable lines."""
    text = re.sub(
        r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", raw_html
    )
    text = re.sub(r"(?i)<(?:br|/p|/div|/li|/h[1-6]|/tr)[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if len(ln) >= 3]
    return "\n".join(lines)


def fetch_url(url: str, timeout: int = 15) -> tuple[int | None, str, str | None]:
    """Fetch URL with curl when available (better TLS compatibility), else urllib."""
    if shutil.which("curl"):
        marker = "\n__HTTP_STATUS__:"
        proc = subprocess.run(
            [
                "curl",
                "-sSL",
                "--max-time",
                str(timeout),
                "-A",
                DEFAULT_UA,
                "-H",
                "Accept: text/html,application/xhtml+xml",
                "-H",
                "Accept-Language: en-US,en;q=0.9",
                "-w",
                f"{marker}%{{http_code}}",
                url,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return None, "", proc.stderr.strip() or f"curl exit {proc.returncode}"
        if marker in proc.stdout:
            body, code_str = proc.stdout.rsplit(marker, 1)
            try:
                return int(code_str.strip()), body, None
            except ValueError:
                return None, body, f"Unparsable HTTP status: {code_str}"
        return None, proc.stdout, "Missing HTTP status marker"
    return http_get(url, timeout=timeout)


def classify_response(
    status: int | None,
    visible_text: str,
    error: str | None,
    prior_text: str | None,
) -> tuple[str, str, list[str]]:
    """Classify shop response as changed, unchanged, or needs_browser_or_search."""
    if error or status != 200:
        return "needs_browser_or_search", error or f"HTTP {status}", []
    if len(visible_text) < 200:
        return (
            "needs_browser_or_search",
            f"Tiny page body ({len(visible_text)} chars)",
            [],
        )
    sample = visible_text[:4000]
    for pat in BLOCK_PATTERNS:
        if pat.search(sample):
            return (
                "needs_browser_or_search",
                f"Matched block pattern: {pat.pattern}",
                [],
            )
    if prior_text is None:
        return "changed", "First snapshot captured", visible_text.splitlines()[:15]
    if prior_text == visible_text:
        return "unchanged", "No text change from prior snapshot", []
    diff_lines = [
        ln
        for ln in difflib.unified_diff(
            prior_text.splitlines(),
            visible_text.splitlines(),
            lineterm="",
            n=1,
        )
        if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---"))
    ]
    return "changed", f"{len(diff_lines)} diff lines", diff_lines[:30]


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Fetch and diff Sale Watch shop pages."
    )
    parser.add_argument(
        "--state-note", default=str(DEFAULT_STATE_NOTE), help="Sale Watch State.md"
    )
    parser.add_argument(
        "--snapshots-dir",
        default=str(DEFAULT_SNAPSHOTS_DIR),
        help="Snapshot cache directory.",
    )
    parser.add_argument(
        "--timeout", type=int, default=15, help="Per-shop HTTP timeout seconds."
    )
    parser.add_argument(
        "--no-save", action="store_true", help="Do not update saved snapshots."
    )
    args = parser.parse_args(argv)

    note_path = Path(args.state_note)
    if not note_path.exists():
        print_json({"error": f"State note not found: {note_path}"})
        return 1

    shops = parse_monitored_shops(note_path.read_text(encoding="utf-8"))
    snap_dir = Path(args.snapshots_dir)
    if not args.no_save:
        snap_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    counts = {"changed": 0, "unchanged": 0, "needs_browser_or_search": 0}

    for shop in shops:
        url = shop["url"]
        if not url:
            counts["needs_browser_or_search"] += 1
            results.append(
                {
                    **shop,
                    "classification": "needs_browser_or_search",
                    "reason": "No URL mapped",
                    "http_status": None,
                    "diff_sample": [],
                }
            )
            continue

        snap_file = snap_dir / f"{shop['slug']}.txt"
        prior_text = (
            snap_file.read_text(encoding="utf-8") if snap_file.exists() else None
        )
        status, body, err = fetch_url(url, timeout=args.timeout)
        visible = strip_html_to_text(body) if body else ""
        classification, reason, diff_sample = classify_response(
            status, visible, err, prior_text
        )
        counts[classification] += 1

        if not args.no_save and classification in {"changed", "unchanged"}:
            snap_file.write_text(visible, encoding="utf-8")

        results.append(
            {
                **shop,
                "classification": classification,
                "reason": reason,
                "http_status": status,
                "text_length": len(visible),
                "diff_sample": diff_sample,
            }
        )

    print_json({"counts": counts, "shops": results})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
