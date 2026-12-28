#!/usr/bin/env bash
# Runs the tests of the Claude Code plugin's hooks module (hooks/register.ts).
#
# `claude plugin test <folder>` only finds *.test.ts files inside the plugin
# folder, and these tests are kept out of it so they are not shipped with the
# plugin. This script copies the plugin and the tests into one temporary folder
# and runs the tests there. Extra arguments are passed to `claude plugin test`.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
plugin="$here/../../claude-code"

if ! command -v claude >/dev/null 2>&1; then
  echo "run.sh: the 'claude' CLI is not on PATH" >&2
  exit 127
fi

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT

mkdir "$stage/plugin"
# node_modules and caches are local leftovers, not part of the plugin.
(cd "$plugin" && tar -cf - --exclude=node_modules --exclude=__pycache__ .) | tar -xf - -C "$stage/plugin"
mkdir -p "$stage/plugin/hooks/tests"
cp "$here"/*.test.ts "$stage/plugin/hooks/tests/"

claude plugin test "$@" "$stage/plugin"
