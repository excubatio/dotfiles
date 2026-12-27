#!/usr/bin/env bash
# Fast-forward pull the local dotfiles clone safely for Grok Bot routines.
# Always exits 0 with a JSON status line so routines gracefully fall back
# if offline, on a feature branch, or when the working tree is dirty.
set -u -o pipefail

DOTFILES_DIR="${1:-${DOTFILES_DIR:-/home/box/dotfiles}}"

emit() {
  local synced="$1"
  local reason="$2"
  local head="${3:-}"
  if command -v jq >/dev/null 2>&1; then
    jq -cn --argjson synced "$synced" --arg reason "$reason" --arg head "$head" '{synced: $synced, reason: $reason, head: $head}'
  else
    printf '{"synced":%s,"reason":"%s","head":"%s"}\n' "$synced" "$reason" "$head"
  fi
}

if [[ ! -d "$DOTFILES_DIR/.git" ]]; then
  emit false "not a git repository" ""
  exit 0
fi

cd "$DOTFILES_DIR" || {
  emit false "cannot cd to dotfiles directory" ""
  exit 0
}

current_branch="$(git symbolic-ref --short HEAD 2>/dev/null || true)"
if [[ -z "$current_branch" ]]; then
  emit false "detached HEAD" "$(git rev-parse --short HEAD 2>/dev/null || true)"
  exit 0
fi

default_ref="$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null || echo "origin/master")"
default_branch="${default_ref#origin/}"

if [[ "$current_branch" != "$default_branch" ]]; then
  emit false "on non-default branch: $current_branch" "$(git rev-parse --short HEAD 2>/dev/null || true)"
  exit 0
fi

if [[ -n "$(git status --porcelain 2>/dev/null)" ]]; then
  emit false "working tree dirty" "$(git rev-parse --short HEAD 2>/dev/null || true)"
  exit 0
fi

if git pull --ff-only --quiet >/dev/null 2>&1; then
  emit true "fast-forwarded" "$(git rev-parse --short HEAD 2>/dev/null || true)"
else
  emit false "git pull --ff-only failed" "$(git rev-parse --short HEAD 2>/dev/null || true)"
fi
exit 0
