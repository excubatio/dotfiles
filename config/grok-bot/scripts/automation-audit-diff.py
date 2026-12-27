#!/usr/bin/env python3
"""Collect delta since last weekly automation audit: repo commits/PRs, changed notes, prior recs."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import ET, parse_date, print_json, read_state, today_et

DEFAULT_STATE = Path("/home/box/agent-data/automation-audit/state.json")
DEFAULT_PRIOR = Path("/home/box/agent-data/automation-audit/prior-recommendations.md")
DEFAULT_NOTES_DIR = Path("/home/box/Notes/Computers")
REPOS = ["excubatio/dotfiles", "excubatio/ubuntu-setup-scripts"]


def _gh_api(endpoint: str) -> tuple[Any, str | None]:
    """Call gh api and return parsed JSON."""
    proc = subprocess.run(
        ["gh", "api", endpoint],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout).strip()[:300]
    try:
        return json.loads(proc.stdout), None
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON: {exc}"


def fetch_repo_delta(repo: str, since_date: dt.date) -> dict[str, Any]:
    """List commits and merged PRs in repo since since_date."""
    since_iso = f"{since_date.isoformat()}T00:00:00Z"
    commits_raw, c_err = _gh_api(f"repos/{repo}/commits?since={since_iso}&per_page=30")
    commits: list[dict[str, Any]] = []
    if isinstance(commits_raw, list):
        for c in commits_raw:
            msg = ((c.get("commit") or {}).get("message") or "").splitlines()[0]
            date_val = ((c.get("commit") or {}).get("committer") or {}).get("date")
            commits.append(
                {"sha": (c.get("sha") or "")[:7], "date": date_val, "message": msg}
            )

    prs_raw, p_err = _gh_api(
        f"repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=20"
    )
    merged_prs: list[dict[str, Any]] = []
    if isinstance(prs_raw, list):
        for pr in prs_raw:
            merged_at = pr.get("merged_at")
            if not merged_at or merged_at[:10] < since_date.isoformat():
                continue
            merged_prs.append(
                {
                    "number": pr.get("number"),
                    "title": pr.get("title"),
                    "merged_at": merged_at,
                    "url": pr.get("html_url"),
                }
            )

    errors = [e for e in (c_err, p_err) if e]
    return {
        "repo": repo,
        "commits": commits,
        "merged_prs": merged_prs,
        "error": "; ".join(errors) if errors else None,
    }


def list_changed_notes(notes_dir: Path, since_date: dt.date) -> list[dict[str, Any]]:
    """List markdown files under notes_dir modified on or after since_date (ET)."""
    if not notes_dir.exists():
        return []
    cutoff = dt.datetime.combine(since_date, dt.time.min, tzinfo=ET).timestamp()
    changed: list[dict[str, Any]] = []
    for path in sorted(notes_dir.rglob("*.md")):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            m_dt = dt.datetime.fromtimestamp(mtime, tz=ET)
            changed.append(
                {
                    "path": str(path.relative_to(notes_dir)),
                    "modified": m_dt.isoformat(timespec="seconds"),
                }
            )
    changed.sort(key=lambda item: item["modified"], reverse=True)
    return changed


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Collect weekly automation audit deltas."
    )
    parser.add_argument(
        "--state", default=str(DEFAULT_STATE), help="Audit state JSON path."
    )
    parser.add_argument(
        "--prior", default=str(DEFAULT_PRIOR), help="Prior recommendations path."
    )
    parser.add_argument(
        "--notes-dir", default=str(DEFAULT_NOTES_DIR), help="Computers notes dir."
    )
    parser.add_argument("--since", help="Override since date YYYY-MM-DD.")
    parser.add_argument("--skip-github", action="store_true", help="Skip gh api calls.")
    args = parser.parse_args(argv)

    state = read_state(args.state)
    if args.since:
        since_date = parse_date(args.since)
    elif state.get("date"):
        since_date = parse_date(state["date"])
    else:
        since_date = today_et() - dt.timedelta(days=7)

    repos = [] if args.skip_github else [fetch_repo_delta(r, since_date) for r in REPOS]
    notes = list_changed_notes(Path(args.notes_dir), since_date)

    prior_path = Path(args.prior)
    prior_text = prior_path.read_text(encoding="utf-8") if prior_path.exists() else None

    print_json(
        {
            "since": since_date.isoformat(),
            "state": state,
            "repos": repos,
            "changed_notes": notes,
            "prior_recommendations": prior_text,
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
