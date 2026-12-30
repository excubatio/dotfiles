#!/usr/bin/env bash
# shellcheck disable=SC2034,SC1091  # the config vars below feed the sourced run-common.sh
# Fixer daily runner — invokes the fixer agent headlessly. Lives in
# this repo; the OpenCode automation references it through
# ~/.dotfiles_path. The runner's state gate makes a repeat run a no-op
# after a completed day, and a failed run records `failed` and sends
# the failure push (the agent's instructions, not the agent's clock,
# decide when to alert).
#
# Every run continues the dedicated ses_fixer session, created in the
# Projects directory. Garret opens it in the OpenCode mobile app and
# sends one message from the phone, which attaches the push callback
# the failure alert and the morning picks push need (it expires after
# 30 days; message the session from the phone again to renew). The
# daily run is choice-first by design: it vets, ranks, reports
# options, and pushes the headlines; fixes and PRs happen when Garret
# picks in that chat.
set -euo pipefail

state_dir="$HOME/.local/state/fixer"
run_name="Fixer"
agent="fixer"
session="ses_fixer"
prompt="Scheduled Fixer run. Run today's Daily Fixes exactly as your instructions specify: collect, rank, report options, and send the morning push — choice-first, no PRs."
run_timeout=3600

source "$(dirname "$(readlink -f "$0")")/run-common.sh"
automation_run
