#!/usr/bin/env bash
# Run a pull request's code in a throwaway Docker container: ./test-pr.sh 139
# Docker has to be running. The code can't see this machine's files or .env. Ctrl+C stops it.
set -euo pipefail
pr="${1:?usage: ./test-pr.sh <pr number>}"

# Docker fetches the PR from GitHub itself, so its code never lands in this folder
docker build -t file-converter-pr "https://github.com/evanpersinger/file-converter.git#pull/$pr/head"

echo "PR #$pr is at http://localhost:8024"
# This machine only, on its own port so the normal app can stay up next to it
docker run --rm -p 127.0.0.1:8024:8023 file-converter-pr
