"""Tests for ``tools/python-cmd.sh``.

Written before the implementation (test-driven). Each test sources the script
from a fresh bash whose ``PATH`` holds only a directory under ``tmp_path``. That
directory carries fake ``uv`` and ``python3`` executables plus symlinks to the
few real commands the script needs, so the real ``uv`` and ``python3`` are never
picked up. bash itself is started by absolute path, and the tests run under every
distinct bash found (the one on ``PATH`` and macOS's ``/bin/bash`` 3.2), because
the script has to work on both.
"""

from __future__ import annotations

import os
import select
import shutil
import subprocess
import time
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parent
SCRIPT = TOOLS_DIR / "python-cmd.sh"

#: Real commands the script may run, linked into the fake ``PATH``.
REAL_COMMANDS = ("sleep",)

#: ``python_cmd`` the script sets when it picks uv.
UV_COMMAND = ["uv", "run", "--quiet", "--with", "pyyaml", "--with", "pytest", "python"]

#: Upper bound for any single run; a hang beyond it fails the test.
RUN_TIMEOUT = 30

#: How long a process the script should have stopped may take to disappear.
STOPPED_GRACE = 5


def _bash_interpreters() -> list[str]:
    """Return each distinct bash to test with, the one on ``PATH`` first."""
    candidates = [shutil.which("bash"), "/bin/bash"]
    found: list[str] = []
    for candidate in candidates:
        if candidate is None or not os.access(candidate, os.X_OK):
            continue
        if any(os.path.samefile(candidate, seen) for seen in found):
            continue
        found.append(candidate)
    return found


BASH_INTERPRETERS = _bash_interpreters()

pytestmark = pytest.mark.skipif(not BASH_INTERPRETERS, reason="bash is not installed")


@pytest.fixture(params=BASH_INTERPRETERS, ids=lambda path: path)
def bash(request: pytest.FixtureRequest) -> str:
    """Absolute path of the bash that sources the script."""
    return request.param


def _write_executable(path: Path, body: str, bash: str) -> None:
    """Write a script with an absolute bash shebang to ``path`` and make it executable."""
    path.write_text(f"#!{bash}\n{body}", encoding="utf-8")
    path.chmod(0o755)


def _make_bin(tmp_path: Path) -> Path:
    """Create the directory that becomes the whole ``PATH``, with the real commands linked in."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in REAL_COMMANDS:
        real = shutil.which(name)
        assert real is not None, f"{name} is needed to run these tests"
        (bin_dir / name).symlink_to(real)
    return bin_dir


def _source(
    bash: str,
    bin_dir: Path,
    *modules: str,
    timeout: str | None = None,
    pass_fds: tuple[int, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Source the script under ``set -euo pipefail`` and print ``python_cmd`` one word per line.

    The trailing ``after-source`` line shows that the caller kept running after
    the script returned. ``pass_fds`` stay open in bash and in every process it
    starts.
    """
    env = {"PATH": str(bin_dir)}
    if timeout is not None:
        env["PYTHON_CMD_TIMEOUT"] = timeout
    code = (
        "set -euo pipefail\n"
        'script="$1"; shift\n'
        'source "$script" "$@"\n'
        'printf "%s\\n" "${python_cmd[@]}"\n'
        "echo after-source\n"
    )
    return subprocess.run(
        [bash, "-c", code, "_", str(SCRIPT), *modules],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=RUN_TIMEOUT,
        pass_fds=pass_fds,
    )


def _no_process_holds(read_fd: int) -> bool:
    """Tell whether every process holding the write end of the pipe has gone.

    The read end reports end-of-file only once no process has the write end
    open, so this sees a survivor however far it got before it was signalled.
    """
    readable, _, _ = select.select([read_fd], [], [], STOPPED_GRACE)
    return bool(readable) and os.read(read_fd, 1) == b""


# --------------------------------------------------------------------------- #
# uv on PATH
# --------------------------------------------------------------------------- #


def test_uv_is_used_without_starting_python3(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)
    marker = tmp_path / "python3-was-called"
    _write_executable(bin_dir / "uv", "exit 0\n", bash)
    _write_executable(bin_dir / "python3", f": > '{marker}'\nexit 0\n", bash)

    result = _source(bash, bin_dir, "yaml", "pytest")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [*UV_COMMAND, "after-source"]
    assert not marker.exists(), "python3 must not be started when uv is on PATH"


def test_uv_is_used_even_with_an_unusable_timeout(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)
    _write_executable(bin_dir / "uv", "exit 0\n", bash)

    result = _source(bash, bin_dir, "yaml", timeout="not-a-number")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [*UV_COMMAND, "after-source"]


# --------------------------------------------------------------------------- #
# python3 without uv
# --------------------------------------------------------------------------- #


def test_python3_that_imports_the_modules_is_used(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)
    args_file = tmp_path / "python3-args"
    _write_executable(bin_dir / "python3", f"printf '%s\\n' \"$@\" > '{args_file}'\nexit 0\n", bash)

    result = _source(bash, bin_dir, "yaml", "pytest")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["python3", "after-source"]
    args = args_file.read_text(encoding="utf-8").splitlines()
    assert args[0] == "-c"
    assert "import yaml, pytest" in args[1]


def test_single_module_is_imported(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)
    args_file = tmp_path / "python3-args"
    _write_executable(bin_dir / "python3", f"printf '%s\\n' \"$@\" > '{args_file}'\nexit 0\n", bash)

    result = _source(bash, bin_dir, "yaml")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["python3", "after-source"]
    args = args_file.read_text(encoding="utf-8").splitlines()
    assert args[:2] == ["-c", "import yaml"]


@pytest.mark.parametrize("timeout", ["0.5", "1"], ids=["fractional", "integer"])
def test_python3_that_hangs_is_stopped(tmp_path: Path, bash: str, timeout: str) -> None:
    bin_dir = _make_bin(tmp_path)
    _write_executable(bin_dir / "python3", "exec sleep 30\n", bash)
    # The fake python3 inherits the write end. Having it record its own process
    # ID instead would depend on it starting within the limit, which a busy
    # machine does not guarantee.
    read_fd, write_fd = os.pipe()
    try:
        started = time.monotonic()
        result = _source(bash, bin_dir, "yaml", "pytest", timeout=timeout, pass_fds=(write_fd,))
        elapsed = time.monotonic() - started
    finally:
        os.close(write_fd)
    try:
        stopped = _no_process_holds(read_fd)
    finally:
        os.close(read_fd)

    assert result.returncode == 1
    assert "after-source" not in result.stdout
    assert "check.sh" not in result.stderr
    assert result.stderr.startswith("_:"), "the message is prefixed with the caller's name"
    assert "did not respond" in result.stderr
    assert "uv" in result.stderr
    assert elapsed < float(timeout) + 5, f"took {elapsed:.1f}s with a {timeout}s limit"
    assert stopped, "the python3 that did not respond is still running"


def test_python3_that_cannot_import_is_rejected(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)
    _write_executable(bin_dir / "python3", "exit 1\n", bash)

    result = _source(bash, bin_dir, "yaml", "pytest")

    assert result.returncode == 1
    assert "after-source" not in result.stdout
    assert result.stderr.startswith("_:")
    assert "yaml" in result.stderr
    assert "pytest" in result.stderr
    assert "uv on PATH" in result.stderr


def test_invalid_timeout_is_rejected_before_starting_python3(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)
    marker = tmp_path / "python3-was-called"
    _write_executable(bin_dir / "python3", f": > '{marker}'\nexit 0\n", bash)

    result = _source(bash, bin_dir, "yaml", timeout="ten")

    assert result.returncode == 1
    assert "PYTHON_CMD_TIMEOUT" in result.stderr
    assert not marker.exists()


# --------------------------------------------------------------------------- #
# Neither uv nor python3
# --------------------------------------------------------------------------- #


def test_neither_uv_nor_python3_is_rejected(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)

    result = _source(bash, bin_dir, "yaml", "pytest")

    assert result.returncode == 1
    assert "after-source" not in result.stdout
    assert result.stderr.startswith("_:")
    assert "yaml" in result.stderr
    assert "pytest" in result.stderr
    assert "uv on PATH" in result.stderr


def test_no_module_arguments_is_rejected(tmp_path: Path, bash: str) -> None:
    bin_dir = _make_bin(tmp_path)
    _write_executable(bin_dir / "uv", "exit 0\n", bash)

    result = _source(bash, bin_dir)

    assert result.returncode == 1
    assert "after-source" not in result.stdout
    assert result.stderr.startswith("_:")


# --------------------------------------------------------------------------- #
# Callers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("caller", "source_line"),
    [
        ("check.sh", 'source "$repo_root/tools/python-cmd.sh" yaml pytest'),
        ("release-check.sh", 'source "$repo_root/tools/python-cmd.sh" yaml'),
    ],
    ids=["check", "release-check"],
)
def test_callers_source_the_shared_script(caller: str, source_line: str) -> None:
    text = (TOOLS_DIR / caller).read_text(encoding="utf-8")
    assert source_line in text.splitlines()
    assert "python3 -c 'import" not in text
