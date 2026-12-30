#!/usr/bin/env bash
# shellcheck disable=SC2034,SC1091  # the config vars below feed the sourced run-common.sh
# Scanner weekly runner — invokes the scanner agent headlessly.
# Lives in this repo; the OpenCode automation references it through
# ~/.dotfiles_path. The runner's state gate makes a repeat run a
# fast no-op after a successful scan; the weekly scan sweeps every
# repository (the deterministic script) and reviews GitHub's alerts,
# so it gets a longer cap than the dailies.
#
# Every run continues the dedicated ses_scanner session, created in
# the Projects directory. Garret opens it in the OpenCode mobile app
# and sends one message from the phone, which attaches the push
# callback the failure alert needs (it expires after 30 days; message
# the session from the phone again to renew).
set -euo pipefail

state_dir="$HOME/.local/state/scanner"
run_name="Scanner"
agent="scanner"
session="ses_scanner"
prompt="Scheduled Scanner run. Run this week's security scan exactly as your instructions specify: run the scan script, review the GitHub alerts, triage the findings, and file the issues."
run_timeout=3600

# gh authenticates with GH_TOKEN first, so translate the provisioned
# token into the variable gh prefers and refuse to run without one.
# Never print it. The deterministic scan script uses gh too (the
# org repository list), and the agent passes GH_TOKEN through.
source "$(dirname "$(readlink -f "$0")")/run-common.sh"
automation_precheck() {
  if [[ -z "${GH_TOKEN:-}" ]]; then
    GH_TOKEN="${GITHUB_PERSONAL_ACCESS_TOKEN:-}"
  fi
  export GH_TOKEN
  if [[ -z "$GH_TOKEN" ]]; then
    automation_log "$run_name: no GH_TOKEN or GITHUB_PERSONAL_ACCESS_TOKEN in the environment; not running"
    exit 1
  fi
  local scan_script="$HOME/Projects/system-scripts/security-scripts/semgrep-scan-all.sh"
  if [[ ! -f "$scan_script" ]]; then
    automation_log "$run_name: scan script missing: $scan_script; not running"
    exit 1
  fi
}
automation_run
