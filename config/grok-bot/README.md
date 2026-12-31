# Grok Bot Scripts

Deterministic Python 3 (standard library only) and Bash helpers for Garret's Grok Bot routines,
synced to `/home/box/dotfiles` on the Grok Bot Linux box.

This tree is deliberately kept separate from `config/opencode/scripts/` so OpenCode server
provisioning (`config/opencode/scripts/provision-automations.sh`) and `automation-health` do not
treat Grok Bot scripts as home-server OpenCode automations.

## Conventions

- **Runtime:** Python 3 standard library only (no `pip` installs required), `bash`, `curl`, `jq`,
  `gh`, `git`, and `npx markdownlint-cli2`.
- **Timezone:** All dates and timestamps use `America/New_York` (ET).
- **Output:** Scripts emit clean JSON on `stdout` so routines can consume deterministic data
  without scraping raw HTML or hand-computing arithmetic.
- **Graceful degradation:** `sync.sh` always exits `0` with a JSON status object; network scripts
  never invent numbers and report per-source errors as `null` + error reason.

## Unified Routine State Contract

All Grok Bot routines standardize on one JSON state schema managed via
`config/grok-bot/scripts/state.py` (atomic write via temp file + rename):

```json
{
  "date": "2026-12-27",
  "status": "completed",
  "lastError": "",
  "updatedAt": "2026-12-27T06:03:21-05:00",
  "weekStart": "2026-12-21"
}
```

`weekStart` (Monday of the current ET week) is included on weekly routines.

## Scripts

### Shared library & sync

- **`scripts/lib/common.py`** — ET date/time helpers, unified state read/check/atomic-write,
  `markdownlint-cli2` wrapper against `/home/box/Notes/.markdownlint.jsonc`, HTTP GET helper,
  word count, and HTML escaping.
- **`scripts/state.py`** — CLI for checking and writing routine state files:
  - `state.py check <path> [--mode daily|weekly] [--date YYYY-MM-DD]`
  - `state.py write <path> --status completed|failed|in_progress [--date YYYY-MM-DD] [--week-start YYYY-MM-DD|auto] [--last-error "..."]`
- **`scripts/sync.sh`** — Safely fast-forward pulls `/home/box/dotfiles` (only when clean on the
  default branch). Always exits `0` with `{"synced": true|false, "reason": "...", "head": "..."}`.

### Weekly Market Wrap (Wealth Manager)

- **`scripts/market-wrap-scoreboard.py`** — Checks the `weekStart` completion guard (unless
  `--force`), pulls closing levels and weekly changes from Yahoo Finance chart JSON (Dow, S&P 500,
  Nasdaq, Russell 2000, WTI, Gold, DXY, BTC, VIX in points, and all 11 S&P 500 sector ETFs),
  U.S. Treasury daily yield curve CSV (2y & 10y yields + bp change), and Freddie Mac PMMS CSV
  (30-year fixed mortgage rate + bp change).
- **`scripts/market-wrap-format.py`** — Combines scoreboard JSON (`--scoreboard`) and model JSON
  (`--model` or stdin with `key_themes`, `watch_next_week`, `further_ahead`, `sources`) into
  `subject`, plain-text `text_body`, email-safe HTML `html_body` (no CSS), `word_count`, and
  `within_limit` (< 500 words).

### Morning Brief (Consigliere)

- **`scripts/morning-brief-preflight.py`** — Checks `run-state.json`, calls
  `/home/box/agent-data/google-tasks/gapi.py` for today's Calendar events (24-hour ET, excluding
  Google Tasks) and overdue / due-today tasks from `Tasks` and `Systems`, and fetches NWS
  forecast + active alerts for Milton, GA 30004.
- **`scripts/morning-brief-format.py`** — Formats structured Morning Brief JSON into plain text
  (indented tasks under `Overdue` and `Due today`) and email-safe HTML, validating section order
  (ending at `World News`, rejecting `top_sales`), 24-hour times, and the 500-word cap.

### Sale Watch (Consigliere)

- **`scripts/sale-watch-fetch.py`** — Parses `Monitored Shops` from `Sale Watch State.md`,
  fetches each URL, strips HTML boilerplate, saves snapshots under
  `/home/box/agent-data/sale-watch/snapshots/`, diffs against prior snapshots, and classifies each
  shop as `changed`, `unchanged`, or `needs_browser_or_search`.
- **`scripts/sale-watch-finalize.py`** — Alphabetically sorts updated Active Sales bullets,
  replaces the `## Active Sales` list and italic `*Updated ... (ET)*` footer in
  `Sale Watch State.md`, preserves all other sections/tags, and runs `markdownlint-cli2`.

### Weekly Automation Audit (Consigliere)

- **`scripts/automation-audit-diff.py`** — Reads the last audit date from
  `/home/box/agent-data/automation-audit/state.json` (or `--since YYYY-MM-DD`), lists new commits
  and merged PRs in `excubatio/dotfiles` and `excubatio/ubuntu-setup-scripts` via `gh api`, lists
  modified notes under `/home/box/Notes/Computers/`, and includes `prior-recommendations.md`.

### Per-Bot Helpers

- **`scripts/reporter-log.py`** (Reporter) — Exports deduplicated entries (`--urls`) or trims
  entries older than 30 days (`--trim [--days 30] [--dry-run]`) from `reported.md` and runs
  `markdownlint-cli2`.
- **`scripts/health-rollup.py`** (Health Bot) — Rolls up `/home/box/agent-data/nutritionist/daily/`
  notes over `--days N` or `--month YYYY-MM` into averages, missing days, and trigger counts.
- **`scripts/wealth-drift.py`** (Wealth Manager) — Parses `Portfolio Allocations.md`, fetches
  latest prices (or accepts `--prices <json>`), computes 80/15/5 allocation drift, and reports
  Finance note staleness.
- **`scripts/career-presence-diff.py`** (Career Advisor) — Reads saved `repo_head` state and uses
  `gh api` to list `excubatio` profile metadata, public repos, and `garretpatten.com` commits
  since the last review.

### Genealogy Repo Sync (Genealogist)

- **`scripts/genealogy-repo-filter.py`** — Filters canonical verified GEDCOMs (obfuscating living
  individuals as `Living /Private/` stubs while preserving `SEX` and `FAMS`/`FAMC` links and
  stripping marriage events for living spouses), sourced `records/`, `media/`, and
  `ancestry-archive/` (deceased-only, excluding 1940+ censuses, directories, public records,
  voter lists, obituaries, funeral home records, yearbooks, and any item referencing living
  people or sensitive patterns), writes an out-of-repo exclusion CSV, and runs a privacy audit.
- **`scripts/genealogy-repo-sync.sh`** — Idempotent wrapper that fast-forward pulls the local
  `family-tree` clone, runs `genealogy-repo-filter.py`, stages changes (with Git LFS for images
  and binary documents), and creates an SSH-signed commit on `master` and pushes only when
  tracked content changed (supports `--dry-run`).

## Routine Invocation Pattern

Routines pull the latest scripts before running and fall back to doing the step directly if the
pull or script fails:

```bash
/home/box/dotfiles/config/grok-bot/scripts/sync.sh
python3 /home/box/dotfiles/config/grok-bot/scripts/morning-brief-preflight.py
```

## Tests

Run offline unit tests from the repository root:

```bash
python3 -m unittest discover -s tests/grok-bot -v
```
