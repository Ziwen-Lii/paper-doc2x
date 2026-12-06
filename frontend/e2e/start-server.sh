#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
test_data_path="$(mktemp -d "${TMPDIR:-/tmp}/paper-doc2x-playwright.XXXXXX")"
server_pid=
cleanup() {
  if [[ -n "$server_pid" ]]; then
    kill "$server_pid" 2>/dev/null || true
    wait "$server_pid" 2>/dev/null || true
  fi
  rm -rf -- "$test_data_path"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

PAPER_DOC2X_DATA="$test_data_path" ./start.sh &
server_pid=$!
wait "$server_pid"
