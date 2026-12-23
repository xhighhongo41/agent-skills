#!/usr/bin/env bash
# Run every deterministic check this repository has, in one command.
#
# The GitHub Actions workflow calls this script too, so a green run here means a
# green run in CI. Steps are ordered cheapest first, so a formatting slip is
# reported without waiting for the test suite.
#
# Usage: bash tools/check.sh
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

# Number of skills this version ships. Stated here rather than left at the
# default of 1 so that a skill folder disappearing fails the build instead of
# quietly shrinking the release.
expected_skills=15
# The same for the variants under variants/<harness>/, counted separately.
expected_variants=0

# Use uv when it is on PATH: it resolves the dependencies into a throwaway
# environment without installing anything into the user's Python, and it avoids
# a python3 shim that does not respond. Otherwise use a python3 that can import
# them. CI has no uv and installs them into python3 with pip.
source "$repo_root/tools/python-cmd.sh" yaml pytest

if command -v ruff >/dev/null 2>&1; then
    ruff_cmd=(ruff)
elif command -v uvx >/dev/null 2>&1; then
    ruff_cmd=(uvx ruff)
else
    echo "check.sh: needs ruff installed, or uvx on PATH." >&2
    exit 1
fi

run() {
    echo "==> $*"
    "$@"
}

run "${ruff_cmd[@]}" check .
run "${ruff_cmd[@]}" format --check .
run "${python_cmd[@]}" -m pytest tools/ -q
# Covers the skills and their variants (V00..V12, V15..V19, V21) and the generated
# install manifests (V13/V14).
run "${python_cmd[@]}" tools/validate.py \
    --min-skills "$expected_skills" --min-variants "$expected_variants"
# Catches an edited skill or variant that kept its old version. Skips itself, rather than
# failing, in a checkout without tags.
run "${python_cmd[@]}" tools/version_guard.py

echo
echo "check.sh: all checks passed."
