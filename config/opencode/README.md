# OpenCode configuration

This directory holds the global OpenCode configuration: the
`opencode.jsonc`/`opencode.work.jsonc` config variants, global agent
instructions (`AGENTS.md`), agents (`agents/`), commands (`commands/`),
skills (`skills/`), scheduled-run scripts (`scripts/`), and TUI
preferences (`cli.json`).
Provisioning links selected entries into the real `~/.config/opencode/` —
see
[docs/opencode/README.md](../../docs/opencode/README.md) for the hybrid
layout, MCP servers, and credential setup. This README documents the skills
and how a scheduled skill runs.

## Skills

- **`automation-health`** — daily watchdog that checks every scheduled
  OpenCode automation and the server itself, emailing
  `garret.patten@proton.me` only when something is wrong (documented
  below).
- **`resolve-issue`** — resolve a GitHub issue in the checked-out
  repository: branch off, fix, commit, push, and open a PR.
- **`obsidian-skills`** — pinned submodule of Obsidian-related skills.

## Agents

The agent set was rebuilt around three agents on 2026-12-30: the
**Auditor** (the github-audit skill converted to an agent), the
**Fixer** (the GitHub Fixer renamed), and the **Scanner** (the
github-security-issues skill absorbed, plus a new Semgrep routine).
The two skills were deleted — their routines moved into the agent
files. The three agents follow one pattern: `permissions` enforce the
hard rules, the Markdown body is the system prompt with the routine's
fixed steps, each continues a dedicated session (created by
`provision-automations.sh` in the Projects directory) that carries the
push callback its alerts need, and each runs headlessly through its
runner for the scheduled automation.

- **Auditor** — `agents/auditor.md` keeps Garret's repositories up to
  the canonical standards in
  [excubatio/github-standards](https://github.com/excubatio/github-standards):
  the monthly standards audit (1st of the month, 6:00 AM ET) audits
  every non-archived, non-fork `excubatio` repository, files one
  `YYYY-MM-DD Standards Audit` issue in each repository with findings,
  and closes every repository's previous open audit issue — compliant
  repositories with a closing comment. It never fixes anything: no
  PRs, no commits, no pushes (permission-denied); filing the issues is
  the entire deliverable.
- **Fixer** — `agents/fixer.md` (the GitHub Fixer, recreated from the
  Grok Bot "Coder") resolves GitHub security and quality issues across
  Garret's repos: the daily choice-first **Daily Fixes** routine
  documented in Scheduled usage below, plus general fixing on request.
  It triages the Scanner's critical and high Semgrep findings — a true
  positive offers the rule's remediation, a likely false positive
  offers suppression (a PR adding `# nosemgrep` annotations with
  justifications). Its `permissions` enforce the hard rules — merging,
  closing issues, touching secrets, deleting a repo, force-pushing,
  and pushing to the common default branches all denied.
- **Scanner** — `agents/scanner.md` runs Garret's weekly security scan
  (Mondays 5:00 AM ET), documented in detail below: the deterministic
  Semgrep OWASP Top 10 sweep across his synced repositories plus the
  GitHub security alert review, filing the alert tracking issues and
  the `YYYY-MM-DD Semgrep scan` issues the Fixer later triages. It
  never fixes or judges findings — remediation and suppression are the
  Fixer's, closing alert tracking issues is Garret's.

The Note Taker agent managed Garret's Obsidian vault (`$HOME/Notes`)
and his Notion workspace. It was removed on 2026-12-29 — its duties
migrated back to Grok Bot — and the `Note Taker standards check`
automation, the dedicated `ses_note_taker` session, and the
`note-taker` state directory went with it.

The Gmail routines were the **Gmail Manager** agent's until the weekday
recruiter sweep left it on 2026-12-20 (Grok Bot owns it again) and the
Friday cleanup moved to the `gmail-cleanup` skill on 2026-12-22; the
agent was then deleted — one scheduled routine did not need an agent.
The cleanup itself moved back to Grok Bot on 2026-12-27 and the skill
was removed.

The running daemon discovers agent files when the `agents/` symlink
itself changes (its file watcher cannot see inside the symlink target):
after adding an agent file, replace the symlink —
`ln -sfn "$DOTFILES/config/opencode/agents" ~/.config/opencode/agents`
— or restart the service, so the daemon picks it up.

## Scanner security routine

The Scanner agent (created from the former GitHub Security Issues
skill in the 2026-12-30 agent overhaul) runs the weekly security scan
every Monday at 5:00 AM ET, in two parts.

**GitHub alert review.** Each run reviews open code scanning,
Dependabot, and secret scanning alerts on every non-archived
`excubatio` repo and files or updates one well-scoped tracking issue
per alert, keeping the issue set accurate so alerts are never tracked
twice. Each issue carries the severity, affected file or package, a
link to the alert, concrete remediation steps, and the **earliest fix
date** under Garret's dependency cooldown (his Dec 5, 2026 rule: a
minimum release age — currently 7 days, e.g. `.npmrc`
`min-release-age=7` — before a new package version can be installed;
dependency issues always show the date the recommended version becomes
installable). Related Dependabot alerts for the same package share one
issue. Secrets are never quoted in issues — alert links only — labels
come only from labels that already exist in each repo, and the routine
never closes alert tracking issues, opens PRs, or dismisses alerts; it
files and maintains them only, commenting on any open tracking issue
whose referenced alerts are now all fixed or dismissed (closing stays
with Garret).

**Semgrep OWASP Top 10 sweep.** Each run executes the deterministic
`security-scripts/semgrep-scan-all.sh` from the
[system-scripts](https://github.com/excubatio/system-scripts) clone at
`~/Projects/system-scripts`: it syncs every repository
(`npm run git:sync-all`), scans each non-archived `excubatio`
repository (`m11s`, the work repository, excluded) with Semgrep's
`p/owasp-top-ten` ruleset, and writes the aggregated findings to
`~/.local/state/scanner/semgrep-findings.json`. The Scanner (on the
automation flash model) classifies the findings mechanically —
`CRITICAL` is Critical, `HIGH` is High, and a legacy `ERROR` finding
is in scope when its rule metadata carries `HIGH` impact (Critical
when likelihood is also `HIGH`, otherwise High); `MEDIUM`, `WARNING`,
`LOW`, and `INFO` are counted but never filed — and files exactly one
`YYYY-MM-DD Semgrep scan` issue per repository with in-scope findings,
closing that repository's previous open scan issue first (a now-clean
repository's old issue closes with a "clean as of" comment). Judging
whether a critical or high finding is a true or false positive — and
whether it gets remediated or suppressed — belongs to the Fixer's
daily fixes, never the Scanner.

## Automation Health

`skills/automation-health/` is the watchdog for the automations above:
nothing watched the OpenCode automations on this server, so a run that
quietly died, a stopped service, or a full disk would only show up as a
missing email. It runs **daily at 11:00 AM ET** and
emails `garret.patten@proton.me` **only when something is wrong** — a
healthy day sends nothing and calls no model.

It is mostly deterministic: `scripts/automation-health-check.sh` (bash
and jq) does every check and writes its findings to
`~/.local/state/automation-health/last-report.json`; the model's only
jobs are to send the email the checker composed (`--print-email` prints
the exact subject, body, and HTML) through the Gmail MCP server and then
record the send (`--mark-sent`). The model never runs checks or edits
state.

What it checks:

- **Each scheduled automation** — schedule read live from the
  `spec=(...)` array in `provision-automations.sh`, so new automations
  are watched automatically. For the most recent expected day (from the
  cron string plus a 30-minute grace period), it verifies the canonical
  `run-state.json` shape is completed, flags a `failed` status or a
  `completed` state carrying a non-empty `lastError` (the legacy
  encoding), a `started`
  state that never finished, a missed day, a non-zero runner exit in
  `run.log`, degraded text (re-authorization, missing token, a failed
  failure-alert push), a hung run
  (lock held, no finish line after 90 minutes), and `run.log` over
  50 MB (the runners rotate at 10 MB, so crossing the line means
  rotation itself failed).
  The hung check is a backstop: every runner already caps its
  `opencode run` with a hard timeout, so a wedged model run kills itself
  and logs `run finished (status 124)` long before this check fires — it
  still covers hangs the runner cannot see (for example, a wedged
  checker process before the model is ever invoked).
  When the state file has already moved on to a newer day — the
  watchdog's own guard overwrites it moments before the self-check — the
  expected day is judged from the runner's `run finished` line in
  `run.log` instead, so the in-progress run is never mistaken for a
  failed previous day. An unrecognized state shape is a warning so a new
  automation is never silently unwatched, and a first-seen baseline
  prevents false "missed" alerts the day an automation is provisioned.
- **The service database** — `opencode api
experimental.automation.list` must contain every spec entry with the
  same cron, tz, and command; a missing entry is critical, drift is a
  warning.
- **The OpenCode service** — the daemon must be alive and, ideally,
  supervised. An active `opencode.service` is the healthy case; any
  restart is a warning, three or more critical. An inactive unit with a
  live `opencode serve --service` process is a warning, not an outage:
  OpenCode launches, updates, and `opencode service start` fork the
  daemon outside the unit, automations keep firing, and the finding's
  hint is the reconcile (`opencode service stop && systemctl --user
start opencode.service`). ubuntu-setup-scripts provisions an
  `opencode-reconcile.timer` that applies that reconcile automatically
  every 15 minutes when the machine is quiet, so a live warning means
  the timer has not yet caught up. An inactive unit with no daemon is critical
  — nothing can fire. The `calendar`, `tasks`, `github`, and
  machine-local `gmail` MCP servers must be connected; `gmail` down is
  critical (it is the only email path, including this alert). The MCP
  status is retried three times five seconds apart before anything is
  reported, because a cold service re-establishes MCP connections for
  about a second after an automation fires and one early empty
  `opencode mcp list` read as every server down; output that still
  cannot be parsed is saved to `mcp-raw.txt` in the state directory.
- **The server** — disk (80% warning / 90% or under 5 GiB free critical
  on `/`, `/home`, and every real mounted filesystem including the T7
  Shield while attached), inodes, memory available, swap, out-of-memory
  kills in the kernel journal, pending security updates (judged by how
  many consecutive days the same set has stayed pending, since
  unattended-upgrades should be landing them nightly and a persistent
  set means the update pipeline stalled),
  `/run/reboot-required` age (a file from today's window is expected;
  only over 36 hours means the next window did not reboot), failed
  systemd units, the `reboot-window`, `server-maintenance`,
  `apt-daily-upgrade`, `server-update`, `projects-sync`, `files-sync`,
  `opencode-reconcile`, and `automation-health-backstop` timers (a timer
  that has
  never fired is flagged only when it also has no scheduled next
  trigger — a newly provisioned timer with a future first fire is
  healthy), the `server-update.service` last run result, Docker
  containers that should be running, and Tailscale (the only way into
  the box).
- **Obsidian Sync** — the `obsidian-sync.service` user service (Obsidian
  Headless `ob sync --continuous`, provisioned by ubuntu-setup-scripts)
  must be enabled and active, its journal must be free of recent sync
  errors (logged out or encryption password failures, or disconnects
  with no successful sync after the last one — routine reconnects that
  recover stay quiet), and the vault at `~/Notes` must hold no
  `conflicted copy` files — a stopped sync serves stale data to
  everything reading the vault and strands edits from other devices.
- **Backups** — backup-manager's `logs/backups-last-run.json`
  (`outcome` or any step `FAILED` is critical; `lastSuccessAt` older
  than 8 days warns, 15 days is critical) and
  `~/.local/state/backup-mount.log` errors newer than the last success.
- **Files Sync** — the weekly Proton Drive → T7 Shield SSD copy job
  (a deterministic systemd user timer provisioned by ubuntu-setup-scripts
  `config/server/files-sync.sh`, not an OpenCode automation, so it is
  watched directly) reports through
  `~/.local/state/files-sync/last-run.json`: a `failed` run is critical,
  `partial` or `skipped` warns, any size conflict warns (the Proton
  version was already downloaded beside the SSD copy with a dated
  suffix), the last success older than 8 days warns and 15 days is
  critical, and a missing result file warns — a fresh install before
  its first Sunday run lands there too.

An alert condition is emailed once, again only if it worsens, plus one
reminder after 3 days if still open. If the day's run cannot send, the
checker writes `PENDING-ALERT.txt` and a journal entry; the
next day's alert includes the undelivered text. On Sundays at 11:00, a
weekly all-clear email lists every automation, timer, and server
headline even when everything is healthy — it is **on by default** and
turned off with one line in `~/.local/state/automation-health/config.json`:

```json
{ "weekly_all_clear": false }
```

The same file carries threshold overrides, `ignore_units`,
`extra_mounts`, and `ignore_automations` (the way to pause watching an
automation without deleting it). The checker is read-only everywhere
except its own state files under
`~/.local/state/automation-health/`; it never restarts services, edits
other automations' state, or reboots anything. Its logic is covered by
`tests/automation-health-test.sh`, which runs it against fixture state
trees with stubbed commands.

The watchdog runs inside the OpenCode daemon it watches, so a dead
daemon could not report itself. `automation-health-backstop.timer` — a
user systemd timer outside the service, installed once per server with
`scripts/provision-automation-backstop.sh` — fires daily at 12:05 PM ET,
after the 11:00 AM scheduled fire and its grace window. If the day is
already completed it exits
after one line; if not, it first tries `systemctl --user start
opencode.service` and then re-runs the runner. A still-dead daemon ends
in the fallback path above (`PENDING-ALERT.txt` plus a journal entry),
and the next healthy run delivers the undelivered alert.

## Scheduled usage

These routines — skills and agents alike — run headlessly on the home
server from OpenCode automations
(shell actions scheduled in the OpenCode service database, outside this
repo). The machine source of truth for the schedule is the `spec=(...)`
array in `scripts/provision-automations.sh`; this section is its human
copy — keep the two in sync. The automations invoke the fixed runner
scripts in this repo through `~/.dotfiles_path` so they keep working
wherever the clone sits.

Every runner shares one scaffolding library, `scripts/run-common.sh`
(sourced by each `run-*.sh`), which invokes the model like this (the
agent runners add `--agent`/`--session`):

```sh
timeout --kill-after=2m "$run_timeout" opencode run \
  --auto --model opencode-go/glm-5.3-flash \
  --agent scanner --session ses_scanner \
  "Scheduled Scanner run. Run this week's security scan exactly as your instructions specify."
```

- **Bash-side gate** — a repeat run reads the state file itself in bash
  and exits before ever starting a model session once the day (or week)
  is completed, so an overlapping or manual re-run costs one jq call,
  not a model run. The same
  gate inside each skill or agent covers manual `opencode run`
  invocations.
- **Post-run verification** — a zero exit attests the CLI, not the work:
  after the model exits, the runner verifies the state file actually
  advanced for today, so a run that no-oped or misfired (an unresolved
  `@skill` mention, a missing state write) is caught immediately and
  the Automation Health watchdog reports the day.
- **Hard cap** — every runner caps its `opencode run` at 30 minutes (60
  for the monthly standards audit, the Fixer, and the Scanner). A run
  that hits
  the cap is killed, logs `run finished
(status 124)`, and releases the runner's flock;
  the Automation Health watchdog then reports the timed-out day as a
  failed run.
- **Failure push and state** — every skill and agent records the day
  `failed` with `lastError` when it cannot finish (the email skills
  after a failed send, the agents with a phone push), so the watchdog
  sees every failure the same way; the fix belongs in error handling,
  never in a retry fire.
- **Log hygiene** — `run.log` rotates at the start of a run past 10 MB
  (one generation back), and the starting/finished line pair is
  guaranteed on every exit path.

- Scanner runs on Mondays at 5:00 AM ET, done before the Fixer's 8 AM
  Daily Fixes so the week's new security issues are already candidates.
  The runner's state gate makes a repeat run a no-op after a completed
  day, and a failed run records the day failed and sends a phone push.
  The run never judges or fixes anything: it executes the scan script
  (sync + Semgrep sweep), reviews the GitHub alerts, and files the
  issues — alert tracking issues plus one `YYYY-MM-DD Semgrep scan`
  issue per repository with critical or high findings, superseding the
  previous week's.
- Fixer runs daily at 8:00 AM ET; the runner's state gate makes
  a repeat run a no-op
  after a completed day, and a failed run records the day failed and
  sends a phone push. The run is choice-first: it vets, ranks,
  and reports 3–5 options only — plus a short phone push with the
  headlines each morning — and Garret picks in the session; only
  then does the agent fix and open a PR (never merge).
- Auditor runs the 1st of every month at 6:00 AM ET;
  the agent's run-state guard keeps a repeat run from
  doing the audit twice. Instead of printing a findings report, it
  files one `YYYY-MM-DD Standards Audit` issue in each repository with
  findings and closes every repository's previous open audit issue —
  in a now-compliant repo with no new findings, the closing comment
  says the repo is compliant as of the audit date.
- Automation Health runs daily at 11:00 AM ET;
  silent unless something is wrong (the state guard keeps a repeat run
  from sending a second email). On Sundays it sends the weekly
  all-clear inventory instead (on by default; `weekly_all_clear:
false` in its config turns it off).
- Automation Health also runs a monthly test on the 15th at 3:00 PM
  ET: one canned `[Test]` alert through the real checker → skill →
  Gmail MCP → mark-sent path, against the isolated test state root,
  proving the alert channel works before a real failure needs it.
  Real state and alert memory are never touched.
- The `@skill` mention loads the skill deterministically for the headless
  run instead of relying on the model noticing its description.
- `--auto` approves the permissions the runs need (read/edit, shell,
  websearch/webfetch); explicitly denied permissions still block.
- Each run prints a brief report to stdout (shops checked / issues filed,
  counts, whether anything changed); the runner tees it into
  `~/.local/state/<automation>/run.log`.

## Provisioning the automations

The automations live only in the OpenCode service database, so a rebuilt
server starts with none. `scripts/provision-automations.sh` recreates
them idempotently over the server API (`opencode api`): it creates
every entry in its spec when missing, replaces same-named entries whose
schedule or command drifted, deletes any live automation named in its
`retired` list (the record of what the spec no longer has), and leaves
every other automation alone.
It needs the
OpenCode background service up; on the home server that service runs
under a systemd user unit (`opencode.service`) provisioned by
ubuntu-setup-scripts (`config/server/opencode-service.sh`), so it
survives the daily reboot window without a login session.

## Adding a new automation

The pieces a new scheduled automation needs, in order:

1. **A skill** at `skills/<name>/SKILL.md` (or an agent at
   `agents/<name>.md`): the workflow and guardrails, written against the
   canonical state contract — gate on `status: completed` for the judged
   day, write `completed` only after the work succeeded, and write
   `failed` with `lastError` whenever the day cannot be completed (the
   agents add a failure phone push). Keep the skill self-contained —
   write what it needs rather than copying prose between skills.
2. **A runner** at `scripts/run-<name>.sh`: a thin wrapper that sources
   `run-common.sh` and calls `automation_run`, defining the config
   variables the library documents (`state_dir`, `run_name`, `skill` or
   `agent`/`session`, `prompt`, `run_timeout`, and optionally
   `shared_lock`, `gate_jq`/`verify_jq`, `model`, or an
   `automation_precheck` override). Keep the `state_dir=` line bare —
   the watchdog greps it to find the state file.
3. **A spec line** in `provision-automations.sh`
   (`name|cron|tz|runner`) plus a matching bullet in this README's
   Scheduled usage (the human copy of the spec). Run the script to
   create the automation in the service database; on the home server,
   re-link the `skills/` or `agents/` symlink (`ln -sfn …
~/.config/opencode/<dir>`) so the running daemon picks up the new
   files.
4. **Machine-local state**: nothing to build — the canonical contract
   covers it. Document any extra field (like `outcome`)
   in the Machine-local state section below.

The watchdog picks the new automation up automatically from the spec,
and its first-seen baseline keeps it quiet until its first expected run
completes. After touching the checker itself, run
`tests/automation-health-test.sh` from the repository root; after
touching shell scripts, mirror CI locally (shellcheck, shfmt — the
`.editorconfig` carries the 2-space shell style).

## Machine-local state

Every automation writes the same canonical run-state contract to
`$HOME/.local/state/<automation>/run-state.json`:

```json
{
  "date": "<scheduled ET day, YYYY-MM-DD>",
  "status": "started" | "completed" | "failed",
  "lastError": "<why a run failed, or null>",
  "updatedAt": "<ISO 8601 ET timestamp>"
}
```

- `started` — a run in progress (written before work begins).
- `completed` — the day's work finished successfully. The email skills
  write it only after the send succeeded, so a failed send records
  `failed` without risking a duplicate email.
- `failed` — the run did not finish, with `lastError` carrying why; the
  watchdog reports it and the fix belongs in error handling, not a
  retry. (A `completed`
  state carrying a non-empty `lastError` is the same verdict — the
  legacy encoding before the contract was unified.)

The `date` key is the automation's judged day: today for the dailies
and weekday routines. The Automation
Health runner's own state adds `outcome` (`ok`
for a silent healthy day, `alerted` for an emailed one, `failed` when
the fallback ran) and `attempts` (state writes per day; the backstop
re-run after an unfinished day is what trips the fallback); the
Fixer agent adds `notes`
and appends
the same record to `history.jsonl` alongside the state file.

A missing file, an older date, or any other status counts as not
completed, in both the runner's bash-side gate and each skill's own
gate — the two gates read the same contract, so a repeat run no-ops in
bash once the day is done and a manual `opencode run` is
still safe. An unrecognized shape is a watchdog warning: a new or
drifted automation must never end up silently unwatched.

The watchdog keeps the rest of its workspace in
`$HOME/.local/state/automation-health/` (override with
`AUTOMATION_HEALTH_STATE_ROOT` for tests): `alerts.json` is its memory
between days — the first-seen baseline per automation, open findings
with `lastNotified` (recorded by `--mark-sent` from `last-report.json`
after each send, which is what makes the alert-once,
escalate-on-worsen, remind-after-3-days rules actually hold), cleared
findings, and the security-update pending streak. `last-report.json`
is the single input to the alert email; `PENDING-ALERT.txt` holds an
alert that could not be emailed until a successful send deletes it;
`config.json` (optional) carries `weekly_all_clear`, threshold
overrides, and the ignore lists.

All of these files are machine-local state that provisioning never
touches: the synced note and the GitHub issues are shared, the schedule
state is not.
