#!/usr/bin/env bash
# Exit 0 only when the commit being deployed touches nothing but docs (*.md, docs/).
# Run from the repo root. Any doubt (no parent commit, a git error) exits non-zero: deploy.
set -euo pipefail

changed=$(git diff --name-only 'HEAD^1' HEAD)
[[ -n $changed ]] || exit 1

while IFS= read -r path; do
  case $path in
    docs/* | *.md) ;;
    *) exit 1 ;;
  esac
done <<<"$changed"
