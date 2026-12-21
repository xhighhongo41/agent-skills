# shellcheck shell=bash
# shellcheck disable=SC2034  # python_cmd is read by the caller.
#
# Choose the Python interpreter the repository's helper scripts run.
#
# Sourced, not executed. The arguments are the modules python3 has to be able
# to import when it is the one chosen; at least one is required. On return the
# bash array `python_cmd` holds the command to run:
#
#     source "$repo_root/tools/python-cmd.sh" yaml pytest
#     "${python_cmd[@]}" -m pytest tools/ -q
#
# uv comes first: it resolves the dependencies into a throwaway environment
# without installing anything into the user's Python, and it never starts the
# python3 on PATH, which can be a shim that does not return. Without uv, python3
# is tried once with a time limit, so a python3 that does not respond stops the
# caller with a message instead of hanging it. CI has no uv and installs the
# dependencies into python3 with pip.
#
# PYTHON_CMD_TIMEOUT sets that limit in seconds (an integer or a decimal such as
# 0.5; default 10), rounded up to the next tenth of a second.
#
# Every failure prints a message prefixed with the caller's name and runs
# `exit 1`, which ends the caller. Safe under `set -euo pipefail`; written for
# bash 3.2 (macOS /bin/bash) as well as bash 5.

# Print the arguments as an error from the calling script and end it.
_python_cmd_fail() {
    echo "${0##*/}: $*" >&2
    exit 1
}

# Convert PYTHON_CMD_TIMEOUT to tenths of a second, at least 1, on stdout.
# Integer arithmetic only, because bash has no decimals.
_python_cmd_ticks() {
    local value="${PYTHON_CMD_TIMEOUT:-10}"
    local whole fraction ticks
    if [[ "$value" =~ ^[0-9]+$ ]]; then
        whole="$value"
        fraction=""
    elif [[ "$value" =~ ^[0-9]*\.[0-9]+$ ]]; then
        whole="${value%%.*}"
        fraction="${value#*.}"
    else
        return 1
    fi
    # 10# keeps a leading zero from being read as octal.
    ticks=$((10#${whole:-0} * 10))
    if [[ -n "$fraction" ]]; then
        ticks=$((ticks + 10#${fraction:0:1}))
        # Round up whatever lies beyond the first decimal digit.
        if [[ "${fraction:1}" =~ [1-9] ]]; then
            ticks=$((ticks + 1))
        fi
    fi
    if ((ticks < 1)); then
        ticks=1
    fi
    echo "$ticks"
}

# Run the arguments in the background with their output discarded, allowing
# them the given number of tenths of a second. Returns 0 on success, 1 on any
# other exit status and 2 if the limit ran out, in which case the process has
# been killed and reaped.
#
# The function's whole stderr goes to /dev/null: bash reports a job that a
# signal ended ("Terminated: 15"), and bash 3.2 prints that report whenever it
# notices, not only from `wait`.
_python_cmd_try() {
    local ticks="$1"
    shift
    local pid status=0 waited=0
    "$@" >/dev/null &
    pid=$!
    while kill -0 "$pid"; do
        if ((waited >= ticks)); then
            kill "$pid" || true
            sleep 0.1
            if kill -0 "$pid"; then
                kill -9 "$pid" || true
            fi
            wait "$pid" || true
            return 2
        fi
        sleep 0.1
        waited=$((waited + 1))
    done
    wait "$pid" || status=$?
    if ((status == 0)); then
        return 0
    fi
    return 1
} 2>/dev/null

_python_cmd_select() {
    if (($# == 0)); then
        _python_cmd_fail "python-cmd.sh needs the modules python3 must import as arguments."
    fi
    local module
    for module in "$@"; do
        # The names go into Python source, so allow only dotted identifiers.
        if [[ ! "$module" =~ ^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$ ]]; then
            _python_cmd_fail "python-cmd.sh: not a module name: '$module'."
        fi
    done
    local modules="$1"
    shift
    for module in "$@"; do
        modules="$modules, $module"
    done
    local missing="needs uv on PATH, or a python3 that can import: $modules."

    if command -v uv >/dev/null 2>&1; then
        python_cmd=(uv run --quiet --with pyyaml --with pytest python)
        return 0
    fi
    if ! command -v python3 >/dev/null 2>&1; then
        _python_cmd_fail "$missing"
    fi

    local ticks
    if ! ticks="$(_python_cmd_ticks)"; then
        _python_cmd_fail "PYTHON_CMD_TIMEOUT must be a number of seconds, such as 10 or 0.5;" \
            "got '${PYTHON_CMD_TIMEOUT:-}'."
    fi
    local status=0
    _python_cmd_try "$ticks" python3 -c "import $modules" || status=$?
    case "$status" in
        0)
            python_cmd=(python3)
            ;;
        2)
            _python_cmd_fail "python3 did not respond within ${PYTHON_CMD_TIMEOUT:-10} seconds" \
                "(it may be a pyenv shim that hangs). Install uv, or fix PATH so that python3" \
                "starts."
            ;;
        *)
            _python_cmd_fail "$missing"
            ;;
    esac
}

_python_cmd_select "$@"
unset -f _python_cmd_fail _python_cmd_ticks _python_cmd_try _python_cmd_select
