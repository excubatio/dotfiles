#!/usr/bin/env bash
# Regenerate the public, deceased-only mirror of local genealogy data into the
# family-tree Git repo, run the privacy audit, and commit (SSH-signed) + push
# to master only when tracked content changed.
#
# Emits a single JSON status object on stdout.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FILTER_SCRIPT="${FILTER_SCRIPT:-$SCRIPT_DIR/genealogy-repo-filter.py}"
SOURCE_DIR="${GENEALOGY_SOURCE_DIR:-/home/box/genealogy}"
SYNC_DIR="${GENEALOGY_SYNC_DIR:-/home/box/genealogy/repo-sync}"
REPO_DIR="${GENEALOGY_REPO_DIR:-$SYNC_DIR/family-tree}"
EXCLUDED_CSV="${GENEALOGY_EXCLUDED_CSV:-$SYNC_DIR/excluded.csv}"
SENSITIVE_TERMS="${GENEALOGY_SENSITIVE_TERMS:-$SYNC_DIR/sensitive-terms.txt}"
BRANCH="${GENEALOGY_REPO_BRANCH:-master}"
DRY_RUN=0

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

if [[ ! -d "$REPO_DIR/.git" ]]; then
  echo "Target repository not found at $REPO_DIR" >&2
  exit 1
fi

if ! command -v git-lfs >/dev/null 2>&1; then
  echo "git-lfs is not installed" >&2
  exit 1
fi

cd "$REPO_DIR"

# Pull latest remote changes cleanly before regenerating.
git fetch origin "$BRANCH" --quiet
current_branch="$(git symbolic-ref --short HEAD 2>/dev/null || true)"
if [[ "$current_branch" != "$BRANCH" ]]; then
  git checkout "$BRANCH" --quiet
fi
git pull --ff-only origin "$BRANCH" --quiet

# Ensure Git LFS hooks are installed in this clone.
git lfs install --local >/dev/null

# Run privacy filter + built-in audit. Aborts on any audit hit (exit != 0).
filter_json="$(
  python3 "$FILTER_SCRIPT" \
    --source-dir "$SOURCE_DIR" \
    --repo-dir "$REPO_DIR" \
    --excluded-csv "$EXCLUDED_CSV" \
    --sensitive-terms "$SENSITIVE_TERMS"
)"

# Regenerate the viewer JSON from the filtered GEDCOMs and commit it alongside them.
CONVERTER="$REPO_DIR/scripts/gedcom-to-json.py"
if [[ ! -f "$CONVERTER" ]]; then
  echo "JSON converter not found at $CONVERTER" >&2
  exit 1
fi
python3 "$CONVERTER" --root "$REPO_DIR" >/dev/null

# Stage all changes (including deletions) and check whether anything changed.
git add -A

if git diff --cached --quiet; then
  if command -v jq >/dev/null 2>&1; then
    jq -cn --argjson filter "$filter_json" \
      '{changed: false, pushed: false, status: "no changes", filter: $filter}'
  else
    printf '{"changed":false,"pushed":false,"status":"no changes"}\n'
  fi
  exit 0
fi

today_et="$(TZ=America/New_York date +%Y-%m-%d)"
changed_files="$(git diff --cached --name-only | wc -l | tr -d ' ')"
lfs_mb="$(printf '%s' "$filter_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["total_lfs_mb"])')"
commit_msg="Weekly sync ${today_et}: ${changed_files} file(s) updated (${lfs_mb} MB LFS)"

if [[ "$DRY_RUN" -eq 1 ]]; then
  git reset --quiet
  if command -v jq >/dev/null 2>&1; then
    jq -cn --argjson filter "$filter_json" --arg msg "$commit_msg" --argjson files "$changed_files" \
      '{changed: true, pushed: false, dry_run: true, changed_files: $files, commit_message: $msg, filter: $filter}'
  else
    printf '{"changed":true,"pushed":false,"dry_run":true}\n'
  fi
  exit 0
fi

git commit -S -m "$commit_msg" --quiet
commit_hash="$(git rev-parse HEAD)"

git push origin "$BRANCH" --quiet

if command -v jq >/dev/null 2>&1; then
  jq -cn --argjson filter "$filter_json" --arg hash "$commit_hash" --arg msg "$commit_msg" --argjson files "$changed_files" \
    '{changed: true, pushed: true, status: "pushed", commit: $hash, changed_files: $files, commit_message: $msg, filter: $filter}'
else
  printf '{"changed":true,"pushed":true,"status":"pushed","commit":"%s"}\n' "$commit_hash"
fi
