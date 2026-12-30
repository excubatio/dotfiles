#!/usr/bin/env bash
# Recreate the scheduled automations in the OpenCode service database.
# The automations live outside this repo (the service's own database), so
# a rebuilt server starts with none until they are created again. This
# script is idempotent: it creates the five scheduled runs when missing
# and replaces same-named entries whose schedule or command drifted.
# Requires the OpenCode background service up (`opencode service
# status`); schedules and behavior are documented in
# ../README.md (Scheduled usage).
set -euo pipefail

# Prefer PATH; fall back to the standard install location for minimal
# automation shells.
if ! command -v opencode >/dev/null 2>&1; then
  PATH="$HOME/.opencode/bin:$PATH"
fi

if ! command -v opencode >/dev/null 2>&1; then
  echo "opencode CLI not found" >&2
  exit 1
fi
if ! command -v jq >/dev/null 2>&1; then
  echo "jq is required" >&2
  exit 1
fi

# The automations run in the dotfiles project directory; resolve the clone
# the same way the runner scripts do.
dotfiles_dir="$(cat "$HOME/.dotfiles_path" 2>/dev/null || echo "$HOME/Projects/dotfiles")"

# name|cron|tz|runner — keep in sync with ../README.md (Scheduled usage).
# One scheduled fire per automation: a failure is recorded `failed` and
# fixed by improving error handling, never by a retry fire.
spec=(
  "Scanner weekly scan|0 5 * * 1|America/New_York|run-scanner.sh"
  "Auditor standards audit|0 6 1 * *|America/New_York|run-auditor.sh"
  "Automation Health|0 11 * * *|America/New_York|run-automation-health.sh"
  "Fixer daily fixes|0 8 * * *|America/New_York|run-fixer.sh"
  "Automation Health test|0 15 15 * *|America/New_York|run-automation-health-test.sh"
)

existing="$(opencode api experimental.automation.list \
  --param "directory=$dotfiles_dir" | jq '.data // .')"

# Shell automations must belong to a session. Reuse a deterministic
# provisioning session: the API returns it unchanged when it already
# exists, so repeated runs neither duplicate nor grow junk sessions.
session_id="ses_automation_provisioning"
opencode api post /api/session --data "$(jq -nc \
  --arg id "$session_id" \
  --arg dir "$dotfiles_dir" \
  '{id: $id, title: "Automation provisioning (provision-automations.sh)",
    location: {directory: $dir}}')" >/dev/null

# The agent runners continue these dedicated sessions (see their
# runners); create each in the Projects directory when that exists
# (repos are cloned there), else in the home directory.
agent_session_dir="$HOME/Projects"
[[ -d "$agent_session_dir" ]] || agent_session_dir="$HOME"
for agent_session in "ses_scanner:Scanner" "ses_auditor:Auditor" "ses_fixer:Fixer"; do
  IFS=':' read -r agent_sid agent_title <<<"$agent_session"
  opencode api post /api/session --data "$(jq -nc \
    --arg id "$agent_sid" \
    --arg dir "$agent_session_dir" \
    --arg title "$agent_title" \
    '{id: $id, title: $title,
      location: {directory: $dir}}')" >/dev/null
done

# Automations removed from the spec or renamed; provisioning deletes
# any still live so an old schedule stops firing (idempotent). Prune
# a name from this list once the deletion has been confirmed.
retired=(
  "GitHub Security Issues review"
  "GitHub Standards Audit"
  "GitHub Fixer daily fixes"
)
for name in "${retired[@]}"; do
  id="$(jq -r --arg name "$name" \
    '[.[] | select(.name == $name)][0].id // empty' <<<"$existing")"
  if [[ -n "$id" ]]; then
    opencode api delete "/api/experimental/automation/$id" >/dev/null
    printf 'retired:  %s\n' "$name"
  fi
done

for entry in "${spec[@]}"; do
  IFS='|' read -r name cron tz runner <<<"$entry"
  # The same indirection the runner scripts document: the automation keeps
  # working wherever the clone sits.
  # shellcheck disable=SC2016  # literal $(...) baked into the automation
  command_str="$(printf '%s/config/opencode/scripts/%s' \
    '$(cat "$HOME/.dotfiles_path" 2>/dev/null || echo "$HOME/Projects/dotfiles")' \
    "$runner")"

  payload="$(jq -nc \
    --arg name "$name" \
    --arg dir "$dotfiles_dir" \
    --arg sid "$session_id" \
    --arg cron "$cron" \
    --arg tz "$tz" \
    --arg cmd "$command_str" \
    '{name: $name, directory: $dir, sessionID: $sid,
      trigger: {type: "cron", cron: $cron, tz: $tz},
      action: {type: "shell", command: $cmd}}')"

  match="$(jq -c --arg name "$name" '[.[] | select(.name == $name)][0] // empty' \
    <<<"$existing")"

  if [[ -z "$match" ]]; then
    opencode api post /api/experimental/automation --data "$payload" >/dev/null
    printf 'created:  %s (%s %s)\n' "$name" "$cron" "$tz"
  elif ! jq -e --arg cron "$cron" --arg tz "$tz" --arg cmd "$command_str" \
    '.trigger.cron == $cron and .trigger.tz == $tz and .action.command == $cmd' \
    <<<"$match" >/dev/null; then
    id="$(jq -r '.id' <<<"$match")"
    opencode api delete "/api/experimental/automation/$id" >/dev/null
    opencode api post /api/experimental/automation --data "$payload" >/dev/null
    printf 'replaced: %s (schedule or command had drifted)\n' "$name"
  else
    printf 'current:  %s\n' "$name"
  fi
done
