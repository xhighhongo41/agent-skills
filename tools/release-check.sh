#!/usr/bin/env bash
# Gather the evidence needed before a release, without changing anything.
#
# A thin entry point: it finds an interpreter that can import pyyaml (through
# tools/python-cmd.sh, as tools/check.sh does) and hands every argument to
# tools/release_check.py, whose exit code it keeps.
#
# Usage: bash tools/release-check.sh <X.Y.Z> [--fetch] [--base <branch>]
#            [--check-timeout <seconds>] [--skip-checks]
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

# Use uv when it is on PATH: it resolves the dependency into a throwaway
# environment without installing anything into the user's Python, and it avoids
# a python3 shim that does not respond. Otherwise use a python3 that can import
# it. CI has no uv and installs it into python3 with pip.
source "$repo_root/tools/python-cmd.sh" yaml

exec "${python_cmd[@]}" tools/release_check.py "$@"
