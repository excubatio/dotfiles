#!/usr/bin/env python3
"""Fetch public GitHub profile, repos, and garretpatten.com commits since last review."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import print_json, read_state, today_et

DEFAULT_STATE = Path("/home/box/agent-data/career-advisor/presence-review/state.json")
DEFAULT_USER = "excubatio"
DEFAULT_SITE_REPO = "excubatio/garretpatten.com"


def _gh_api(endpoint: str) -> tuple[Any, str | None]:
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


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Diff GitHub and site commits for Career Advisor."
    )
    parser.add_argument("--state", default=str(DEFAULT_STATE), help="State JSON path.")
    parser.add_argument("--user", default=DEFAULT_USER, help="GitHub username.")
    parser.add_argument(
        "--site-repo", default=DEFAULT_SITE_REPO, help="Website source repo."
    )
    parser.add_argument("--since-sha", help="Override saved repo_head SHA.")
    parser.add_argument(
        "--since-days", type=int, default=30, help="Fallback lookback days."
    )
    args = parser.parse_args(argv)

    state = read_state(args.state)
    since_sha = args.since_sha or state.get("repo_head")
    since_date = (today_et() - dt.timedelta(days=args.since_days)).isoformat()
    errors: dict[str, str] = {}

    profile_raw, err = _gh_api(f"users/{args.user}")
    profile = None
    if err or not isinstance(profile_raw, dict):
        errors["profile"] = err or "Failed to load profile"
    else:
        profile = {
            "login": profile_raw.get("login"),
            "name": profile_raw.get("name"),
            "bio": profile_raw.get("bio"),
            "blog": profile_raw.get("blog"),
            "company": profile_raw.get("company"),
            "followers": profile_raw.get("followers"),
            "public_repos": profile_raw.get("public_repos"),
        }

    repos_raw, err = _gh_api(
        f"users/{args.user}/repos?type=owner&sort=updated&per_page=50"
    )
    repos: list[dict[str, Any]] = []
    if err or not isinstance(repos_raw, list):
        errors["repos"] = err or "Failed to load repos"
    else:
        for r in repos_raw:
            if r.get("private"):
                continue
            repos.append(
                {
                    "name": r.get("name"),
                    "description": r.get("description"),
                    "topics": r.get("topics") or [],
                    "stars": r.get("stargazers_count"),
                    "archived": r.get("archived"),
                    "pushed_at": r.get("pushed_at"),
                    "homepage": r.get("homepage"),
                }
            )

    commits_raw, err = _gh_api(f"repos/{args.site_repo}/commits?per_page=30")
    site_head = None
    site_commits: list[dict[str, Any]] = []
    if err or not isinstance(commits_raw, list):
        errors["site_commits"] = err or "Failed to load site commits"
    else:
        if commits_raw:
            site_head = commits_raw[0].get("sha")
        for c in commits_raw:
            sha = c.get("sha") or ""
            if since_sha and sha.startswith(since_sha):
                break
            c_date = ((c.get("commit") or {}).get("committer") or {}).get("date") or ""
            if not since_sha and c_date[:10] < since_date:
                break
            msg = ((c.get("commit") or {}).get("message") or "").splitlines()[0]
            site_commits.append({"sha": sha[:7], "date": c_date, "message": msg})

    print_json(
        {
            "user": args.user,
            "site_repo": args.site_repo,
            "previous_repo_head": since_sha,
            "current_repo_head": site_head,
            "profile": profile,
            "public_repos": repos,
            "site_commits_since_last": site_commits,
            "errors": errors,
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
