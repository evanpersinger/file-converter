#!/usr/bin/env bash
# Run a pull request's code in a throwaway Docker container: ./test-pr.sh 139
# Docker has to be running. The code can't see this machine's files or .env. Ctrl+C stops it.
set -euo pipefail
pr="${1:?usage: ./test-pr.sh <pr number>}"

# The copy the security check read, so commits pushed after it never run
code="$HOME/worktrees/file-converter-pr-$pr"
if [ ! -d "$code" ]; then
  echo "No copy of PR #$pr at $code. It needs a security check first." >&2
  exit 1
fi

docker build -t "file-converter-pr-$pr" "$code"

echo "PR #$pr ($(git -C "$code" rev-parse --short HEAD)) is at http://localhost:8024"
# This machine only, on its own port so the normal app can stay up next to it.
# The container gets its own keys file, never this repo's .env.
docker run --rm -p 127.0.0.1:8024:8023 \
  --mount "type=bind,source=$HOME/.config/file-converter-pr/keys,target=/app/.env,readonly" \
  "file-converter-pr-$pr"
