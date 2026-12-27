"""Shared utilities for Grok Bot routines: ET dates, state files, HTTP, and lint."""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
DEFAULT_VAULT = Path("/home/box/Notes")
DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def now_et() -> dt.datetime:
    """Return current timezone-aware datetime in America/New_York."""
    return dt.datetime.now(ET)


def today_et() -> dt.date:
    """Return today's date in America/New_York."""
    return now_et().date()


def iso_now_et() -> str:
    """Return current ISO 8601 timestamp in America/New_York (seconds precision)."""
    return now_et().isoformat(timespec="seconds")


def parse_date(value: str | dt.date | None) -> dt.date:
    """Parse YYYY-MM-DD string or return today_et() when None."""
    if value is None:
        return today_et()
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    return dt.date.fromisoformat(str(value))


def week_start_et(target: str | dt.date | None = None) -> dt.date:
    """Return the Monday (YYYY-MM-DD) of the week containing target date."""
    d = parse_date(target)
    return d - dt.timedelta(days=d.weekday())


def next_week_range(target: str | dt.date | None = None) -> tuple[str, str]:
    """Return (next_monday, next_friday) ISO strings relative to target date."""
    monday = week_start_et(target) + dt.timedelta(days=7)
    friday = monday + dt.timedelta(days=4)
    return monday.isoformat(), friday.isoformat()


def read_state(path: str | Path) -> dict[str, Any]:
    """Read a JSON state file, returning an empty dict if missing or invalid."""
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def check_state(
    path: str | Path,
    *,
    mode: str = "daily",
    target_date: str | dt.date | None = None,
) -> dict[str, Any]:
    """Check whether a routine already completed for the target day or week."""
    d = parse_date(target_date)
    state = read_state(path)
    status = state.get("status")
    if mode == "weekly":
        key_name = "weekStart"
        target_key = week_start_et(d).isoformat()
        recorded = state.get("weekStart") or state.get("week")
    else:
        key_name = "date"
        target_key = d.isoformat()
        recorded = state.get("date")
    already_done = status == "completed" and recorded == target_key
    return {
        "already_done": already_done,
        "mode": mode,
        "key": key_name,
        "target": target_key,
        "state": state,
    }


def write_state(
    path: str | Path,
    *,
    status: str,
    date: str | dt.date | None = None,
    week_start: str | dt.date | None = None,
    last_error: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atomically write a unified Grok Bot routine state file."""
    if status not in {"completed", "failed", "in_progress"}:
        raise ValueError(f"Unsupported status: {status}")
    d = parse_date(date)
    payload: dict[str, Any] = {
        "date": d.isoformat(),
        "status": status,
        "lastError": last_error,
        "updatedAt": iso_now_et(),
    }
    if week_start is not None:
        payload["weekStart"] = parse_date(week_start).isoformat()
    if extra:
        payload.update(extra)

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return payload


def run_markdownlint(
    paths: list[str | Path],
    *,
    vault: str | Path = DEFAULT_VAULT,
) -> dict[str, Any]:
    """Run markdownlint-cli2 against the given files using the vault config."""
    config = Path(vault) / ".markdownlint.jsonc"
    str_paths = [str(p) for p in paths]
    if shutil.which("markdownlint-cli2"):
        cmd = ["markdownlint-cli2"]
    elif shutil.which("npx"):
        cmd = ["npx", "--yes", "markdownlint-cli2"]
    else:
        return {
            "ok": False,
            "returncode": 127,
            "stdout": "",
            "stderr": "markdownlint-cli2 and npx not found on PATH",
        }
    if config.exists():
        cmd.extend(["--config", str(config)])
    cmd.extend(str_paths)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
) -> tuple[int | None, str, str | None]:
    """Perform an HTTP GET request and return (status, body, error)."""
    req_headers = {"User-Agent": DEFAULT_UA}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.status, raw.decode(charset, errors="replace"), None
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:500]
        except (OSError, UnicodeDecodeError):
            body = ""
        return exc.code, body, f"HTTP {exc.code}: {exc.reason}"
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        return None, "", str(exc)


def word_count(text: str) -> int:
    """Count whitespace-separated words in text."""
    return len(re.findall(r"\S+", text))


def escape_html(text: str) -> str:
    """Escape text safely for HTML email bodies."""
    return html.escape(text, quote=True)


def print_json(data: Any) -> None:
    """Pretty-print JSON to stdout."""
    print(json.dumps(data, indent=2, ensure_ascii=False))
