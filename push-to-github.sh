#!/usr/bin/env bash
set -euo pipefail

REPO_URL='https://github.com/wwxst/AI-Dance-Studio.git'
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMP_ROOT="$(mktemp -d)"
TEMP_REPO="$TEMP_ROOT/repo"
cleanup() { rm -rf "$TEMP_ROOT"; }
trap cleanup EXIT

command -v git >/dev/null 2>&1 || { echo 'Git is not installed.' >&2; exit 1; }

echo 'Cloning the target repository...'
git clone "$REPO_URL" "$TEMP_REPO"

# Overlay project files into a temporary clone, preserving unrelated remote files.
# Never copy local credentials, virtual environments, or interpreter/test caches.
while IFS= read -r -d '' item; do
  name="$(basename "$item")"
  case "$name" in
    .git|.env|.venv|venv|__pycache__|.pytest_cache|.ruff_cache|.mypy_cache) continue ;;
  esac
  cp -R "$item" "$TEMP_REPO/"
done < <(find "$SOURCE_DIR" -mindepth 1 -maxdepth 1 -print0)

if git -C "$TEMP_REPO" rev-parse --verify HEAD >/dev/null 2>&1; then
  BRANCH="ai-dance-studio-v0.2.0-$(date +%Y%m%d-%H%M%S)"
  git -C "$TEMP_REPO" switch -c "$BRANCH"
else
  BRANCH='main'
  git -C "$TEMP_REPO" switch -c main
fi

AUTHOR_NAME="$(git config --global user.name || true)"
AUTHOR_EMAIL="$(git config --global user.email || true)"
if [[ -z "$AUTHOR_NAME" ]]; then read -r -p 'Enter Git commit author name: ' AUTHOR_NAME; fi
if [[ -z "$AUTHOR_EMAIL" ]]; then read -r -p 'Enter Git commit author email: ' AUTHOR_EMAIL; fi
[[ -n "$AUTHOR_NAME" && -n "$AUTHOR_EMAIL" ]] || { echo 'Git author name and email are required.' >&2; exit 1; }
git -C "$TEMP_REPO" config user.name "$AUTHOR_NAME"
git -C "$TEMP_REPO" config user.email "$AUTHOR_EMAIL"

git -C "$TEMP_REPO" add -A
if git -C "$TEMP_REPO" diff --cached --quiet; then
  echo 'No changes to push; the remote repository already contains these files.'
  exit 0
fi

git -C "$TEMP_REPO" commit -m 'Add AI Dance Studio v0.2.0'
git -C "$TEMP_REPO" push -u origin "$BRANCH"
echo "Successfully pushed branch: $BRANCH"
echo "Repository: https://github.com/wwxst/AI-Dance-Studio"
if [[ "$BRANCH" != 'main' ]]; then
  echo 'Open GitHub and create a Pull Request from this branch when ready.'
fi
