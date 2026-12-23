"""Tests for ``skills/competition/scripts/exclusive.py``.

Written before the implementation (test-driven). The script is always run as a
real process, because what matters is what survives when processes die.

No test waits a fixed time. The commands under test announce themselves through
files in a shared folder, and hold an OS lock for as long as they live, so a test
can ask "is it still running?" without process numbers. Long-lived commands end by
themselves when the file ``stop`` appears, which the fixture creates at the end:
cleaning up never has to look for processes to kill.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = (
    Path(__file__).resolve().parent.parent / "skills" / "competition" / "scripts" / "exclusive.py"
)

IS_WINDOWS = os.name == "nt"

#: On Windows the interpreter of a virtual environment is a launcher that starts
#: the real one as a child, which would hide the process a test wants to kill.
PYTHON = (getattr(sys, "_base_executable", None) if IS_WINDOWS else None) or sys.executable

#: Upper bound for any wait; reaching it fails the test.
DEADLINE = 20.0

#: Longest a command may run in tests that do not expect a timeout.
AMPLE_SECONDS = 15

#: Limit in tests that do expect one: long enough for an interpreter to start.
SHORT_SECONDS = 2.0 if IS_WINDOWS else 0.6

#: Seconds between asking a command to stop and killing it.
GRACE_SECONDS = 0.3

#: Folder of outputs and results, whose name is part of the script's contract.
RESULTS_DIRNAME = "結果"

#: Strings that must never appear in the script's own records.
COMMAND_MARK = "secret-command-mark"
WORKDIR_MARK = "secret-workdir-mark"

posix_only = pytest.mark.skipif(
    IS_WINDOWS, reason="process groups and inherited locks exist on POSIX only"
)

#: Module the commands under test import; ``SHARED`` is the folder they talk through.
HELPER_SOURCE = '''
import os, signal, subprocess, sys, time

SHARED = os.environ["TEST_SHARED"]
STOP_SIGNAL = signal.SIGBREAK if os.name == "nt" else signal.SIGTERM

def at(name):
    return os.path.join(SHARED, name)

def touch(name):
    open(at(name), "w").close()

def log(text):
    with open(at("log"), "a", encoding="utf-8") as stream:
        stream.write(text + "\\n")

def hold(name):
    """Hold a lock until this process dies, then announce the start."""
    fd = os.open(at(name + ".held"), os.O_RDWR | os.O_CREAT)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    touch(name + ".started")

def wait_for(name):
    limit = time.monotonic() + 30
    while not os.path.exists(at(name)) and not os.path.exists(at("stop")):
        if time.monotonic() > limit:
            sys.exit(99)
        time.sleep(0.01)

def linger():
    wait_for("stop")

def ignore_stop_request():
    signal.signal(STOP_SIGNAL, signal.SIG_IGN)

def spawn(code, **options):
    return subprocess.Popen([sys.executable, "-c", "from helper import *\\n" + code], **options)
'''


def _eventually(condition: Callable[[], bool], what: str) -> None:
    """Wait until ``condition`` holds, failing the test at the deadline."""
    limit = time.monotonic() + DEADLINE
    while not condition():
        assert time.monotonic() < limit, f"timed out waiting until {what}"
        time.sleep(0.01)


def _lock(fd: int) -> None:
    """Lock an open file until it is closed, raising ``OSError`` when it is locked already."""
    if IS_WINDOWS:
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Arena:
    """One competition folder, the agents' work folders, and the commands' shared folder."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.place = root / "競技 フォルダ" / "排他"
        self.shared = root / "shared"
        self.shared.mkdir()
        (root / "lib").mkdir()
        (root / "lib" / "helper.py").write_text(HELPER_SOURCE, encoding="utf-8")
        self.env = {
            **os.environ,
            "EXCLUSIVE_POLL_SECONDS": "0.02",
            "PYTHONPATH": str(root / "lib"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TEST_SHARED": str(self.shared),
        }
        # The suite itself may be running under the script.
        self.env.pop("EXCLUSIVE_INSIDE", None)
        self.foreground: list[subprocess.Popen[str]] = []

    def workdir(self, name: str) -> Path:
        """Return the work folder of agent ``name``, which looks like a git worktree."""
        path = self.root / f"{WORKDIR_MARK} {name}"
        path.mkdir(exist_ok=True)
        (path / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
        return path

    def argv(self, *args: str) -> list[str]:
        return [PYTHON, str(SCRIPT), "--dir", str(self.place), *args]

    def call(
        self, *args: str, agent: str = "caller", cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run the script to its end."""
        return subprocess.run(
            self.argv(*args),
            cwd=cwd or self.workdir(agent),
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=DEADLINE,
            check=False,
        )

    def submit(self, agent: str, code: str, *args: str, seconds: float = AMPLE_SECONDS) -> str:
        """Reserve ``code`` for ``agent`` and return the reservation number."""
        done = self.call(
            "submit", "--seconds", str(seconds), "--", *python(code, *args), agent=agent
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def start_foreground(self, agent: str, code: str) -> tuple[subprocess.Popen[str], str]:
        """Start ``run --foreground`` and return the process with its reservation number."""
        process = subprocess.Popen(
            self.argv("run", "--foreground", "--seconds", str(AMPLE_SECONDS), "--", *python(code)),
            cwd=self.workdir(agent),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )
        self.foreground.append(process)
        assert process.stderr is not None
        return process, process.stderr.readline().split()[-1]

    def wait(self, number: str) -> tuple[int, dict[str, object]]:
        """Wait for a reservation; return the exit code and the printed result."""
        done = self.call("wait", number, "--for", str(DEADLINE - 2))
        assert done.stdout.count("\n") == 1, (done.returncode, done.stdout, done.stderr)
        return done.returncode, json.loads(done.stdout)

    def status(self) -> dict[str, object]:
        done = self.call("status")
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def touch(self, name: str) -> None:
        (self.shared / name).touch()

    def exists(self, name: str) -> bool:
        return (self.shared / name).exists()

    def await_file(self, name: str) -> None:
        _eventually(lambda: self.exists(name), f"{name} appears")

    def log(self) -> list[str]:
        path = self.shared / "log"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def is_running(self, name: str) -> bool:
        """Tell whether the process that called ``hold(name)`` is alive."""
        fd = os.open(self.shared / f"{name}.held", os.O_RDWR)
        try:
            _lock(fd)
        except OSError:
            return True
        finally:
            os.close(fd)
        return False

    def close(self) -> None:
        """End every command, then check that no process of this test is left."""
        self.touch("stop")
        for process in self.foreground:
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=DEADLINE)
            if process.poll() is None:
                process.kill()
            process.communicate()
        results = self.place / RESULTS_DIRNAME
        if results.exists() and any(results.iterdir()):
            idle = {"running": False, "remaining_seconds": None, "waiting": 0}
            _eventually(lambda: self.status() == idle, "the queue is empty")
        for held in self.shared.glob("*.held"):
            _eventually(lambda name=held.stem: not self.is_running(name), f"{held.stem} ends")


def python(code: str, *args: str) -> list[str]:
    """Return a command that runs ``code`` with the helper functions in scope."""
    return [PYTHON, "-c", f"from helper import *\n{code}", *args]


@pytest.fixture
def bare(tmp_path: Path) -> Iterator[Arena]:
    """An arena whose competition folder is not initialized."""
    arena = Arena(tmp_path)
    yield arena
    arena.close()


@pytest.fixture(scope="session")
def initialized(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder as ``init`` leaves it, made once because each test needs one."""
    arena = Arena(tmp_path_factory.mktemp("template"))
    done = arena.call("init", "--max-seconds", "60", "--grace", str(GRACE_SECONDS))
    assert done.returncode == 0, done.stderr
    return arena.place


@pytest.fixture
def arena(bare: Arena, initialized: Path) -> Arena:
    """An arena ready for reservations."""
    shutil.copytree(initialized, bare.place)
    return bare


# --------------------------------------------------------------------------- #
# Order and exclusion
# --------------------------------------------------------------------------- #


def test_commands_run_in_the_order_they_were_reserved(arena: Arena) -> None:
    arena.submit("first", "touch('first.up'); wait_for('go')")
    numbers = [arena.submit(f"agent{i}", f"log('{i}')") for i in range(3)]
    arena.await_file("first.up")
    assert arena.log() == []
    arena.touch("go")
    assert [arena.wait(number)[0] for number in numbers] == [0, 0, 0]
    assert arena.log() == ["0", "1", "2"]


def test_commands_reserved_at_once_never_overlap(arena: Arena) -> None:
    code = "log('start'); time.sleep(0.03); log('end')"
    callers = [
        subprocess.Popen(
            arena.argv("run", "--seconds", str(AMPLE_SECONDS), "--", *python(code)),
            cwd=arena.workdir(f"agent{i}"),
            env=arena.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for i in range(8)
    ]
    assert [caller.wait(timeout=DEADLINE) for caller in callers] == [0] * 8
    assert arena.log() == ["start", "end"] * 8


def test_command_goes_on_after_the_submitter_is_gone(arena: Arena) -> None:
    number = arena.submit("a", "touch('up'); wait_for('go'); log('done')")
    arena.await_file("up")
    arena.touch("go")
    code, result = arena.wait(number)
    assert (code, arena.log()) == (0, ["done"])
    assert result["id"] == number


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #


def test_submit_prints_only_the_number(arena: Arena) -> None:
    done = arena.call("submit", "--seconds", "5", "--", *python("pass"), agent="a")
    assert len(done.stdout) == 9 and done.stdout.endswith("\n"), done.stdout
    assert set(done.stdout.strip()) <= set("0123456789abcdef")


def test_result_reports_the_run_and_points_to_the_output(arena: Arena) -> None:
    arena.env["TEST_VALUE"] = "from the environment"
    number = arena.submit(
        "a",
        "print(os.environ['TEST_VALUE'], flush=True);"
        " print(os.path.basename(os.getcwd()), file=sys.stderr); time.sleep(0.1)",
    )
    code, result = arena.wait(number)
    assert code == 0
    assert set(result) == {"id", "state", "exit_code", "seconds", "disturbed", "output"}
    assert (result["state"], result["exit_code"], result["disturbed"]) == ("finished", 0, False)
    assert 0.1 <= float(str(result["seconds"])) < AMPLE_SECONDS
    output = Path(str(result["output"]))
    assert output.parent == arena.place / RESULTS_DIRNAME / number
    assert output.read_text(encoding="utf-8").splitlines() == [
        "from the environment",
        f"{WORKDIR_MARK} a",
    ]


@pytest.mark.parametrize(
    ("code", "expected_exit", "expected_code"),
    [
        ("sys.exit(0)", 0, 0),
        ("sys.exit(7)", 1, 7),
        pytest.param(
            "os.kill(os.getpid(), signal.SIGKILL)", 1, 137, marks=posix_only, id="killed by signal"
        ),
    ],
)
def test_wait_maps_the_exit_code_of_the_command(
    arena: Arena, code: str, expected_exit: int, expected_code: int
) -> None:
    exit_code, result = arena.wait(arena.submit("a", code))
    assert (exit_code, result["state"], result["exit_code"]) == (
        expected_exit,
        "finished",
        expected_code,
    )


def test_missing_command_is_a_result_with_the_reason_in_the_output(arena: Arena) -> None:
    done = arena.call("submit", "--seconds", "5", "--", "no-such-command-anywhere", agent="a")
    assert done.returncode == 0, done.stderr
    code, result = arena.wait(done.stdout.strip())
    assert (code, result["state"], result["exit_code"]) == (1, "finished", 127)
    assert "could not be started" in Path(str(result["output"])).read_text(encoding="utf-8")
    assert arena.wait(arena.submit("a", "pass"))[0] == 0


def test_wait_gives_up_with_75_and_can_be_called_again(arena: Arena) -> None:
    number = arena.submit("a", "wait_for('go')")
    for _ in range(2):
        done = arena.call("wait", number, "--for", "0.05")
        assert (done.returncode, done.stdout) == (75, "")
    arena.touch("go")
    assert arena.wait(number)[0] == 0
    assert arena.wait(number)[0] == 0


# --------------------------------------------------------------------------- #
# Time limit and descendants
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("code", "members"),
    [
        ("ignore_stop_request(); hold('body'); linger()", ["body"]),
        ("spawn(\"hold('child'); linger()\"); hold('body'); linger()", ["body", "child"]),
        (
            "spawn(\"ignore_stop_request(); hold('child'); linger()\"); hold('body'); linger()",
            ["body", "child"],
        ),
    ],
    ids=["ignores the request", "stops with its child", "child ignores the request"],
)
def test_time_limit_stops_the_whole_tree(arena: Arena, code: str, members: list[str]) -> None:
    number = arena.submit("a", code, seconds=SHORT_SECONDS)
    follower = arena.submit("b", "log('follower')")
    exit_code, result = arena.wait(number)
    assert (exit_code, result["state"], result["exit_code"]) == (124, "timed_out", None)
    assert [arena.exists(f"{name}.started") for name in members] == [True] * len(members)
    assert [arena.is_running(name) for name in members] == [False] * len(members)
    exit_code, result = arena.wait(follower)
    assert (exit_code, result["disturbed"], arena.log()) == (0, False, ["follower"])


@pytest.mark.parametrize("prefix", ["", "ignore_stop_request(); "], ids=["plain", "stubborn"])
def test_processes_left_behind_by_a_finished_command_are_stopped(arena: Arena, prefix: str) -> None:
    child = f"{prefix}hold('child'); linger()"
    number = arena.submit("a", f"spawn({child!r}); wait_for('child.started')")
    exit_code, result = arena.wait(number)
    assert (exit_code, result["state"]) == (0, "finished")
    assert not arena.is_running("child")


# --------------------------------------------------------------------------- #
# Runners that die
# --------------------------------------------------------------------------- #


def _kill_hard(pid: int) -> None:
    """Kill a process this test started without giving it a chance to clean up."""
    os.kill(pid, signal.SIGTERM if IS_WINDOWS else signal.SIGKILL)


@pytest.mark.parametrize("prefix", ["", "ignore_stop_request(); "], ids=["plain", "stubborn"])
def test_queue_moves_on_when_the_running_runner_is_killed(arena: Arena, prefix: str) -> None:
    number = arena.submit("a", f"{prefix}log(str(os.getppid())); hold('body'); linger()")
    follower = arena.submit("b", "log('follower')")
    arena.await_file("body.started")
    runner = int(arena.log()[0])
    assert runner not in (1, os.getpid())
    _kill_hard(runner)
    exit_code, result = arena.wait(follower)
    assert (exit_code, result["disturbed"], arena.log()[1:]) == (0, False, ["follower"])
    assert not arena.is_running("body")
    exit_code, result = arena.wait(number)
    assert (exit_code, result["state"], result["exit_code"]) == (3, "lost", None)


def test_waiting_runner_that_is_killed_is_skipped(arena: Arena) -> None:
    arena.submit("first", "touch('up'); wait_for('go')")
    arena.await_file("up")
    process, number = arena.start_foreground("second", "log('second')")
    third = arena.submit("third", "log('third')")
    assert arena.status()["waiting"] == 2
    process.kill()
    process.wait(timeout=DEADLINE)
    assert arena.status()["waiting"] == 1
    arena.touch("go")
    assert arena.wait(third)[0] == 0
    assert arena.log() == ["third"]
    assert arena.wait(number)[0] == 3


@posix_only
def test_runner_that_is_asked_to_stop_stops_its_command_and_reports(arena: Arena) -> None:
    process, number = arena.start_foreground("a", "hold('body'); linger()")
    arena.await_file("body.started")
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=DEADLINE) == 4
    assert not arena.is_running("body")
    assert arena.wait(number)[1]["state"] == "cancelled"


@posix_only
def test_leftover_that_cannot_be_stopped_marks_later_results(arena: Arena) -> None:
    # A new session leaves the process group; an inherited lock is what gives it away.
    escape = "spawn(\"hold('escaped'); linger()\", start_new_session=True, close_fds=False)"
    first = arena.submit("a", f"{escape}; wait_for('escaped.started')")
    assert arena.wait(first)[1]["disturbed"] is False
    for _ in range(2):
        code, result = arena.wait(arena.submit("b", "pass"))
        assert (code, result["disturbed"]) == (0, True)
    assert arena.is_running("escaped")
    arena.touch("stop")
    _eventually(lambda: not arena.is_running("escaped"), "the escaped process ends")
    assert arena.wait(arena.submit("b", "pass"))[1]["disturbed"] is False


@posix_only
def test_reused_group_number_never_stops_an_unrelated_process(arena: Arena) -> None:
    arena.submit("a", "log(str(os.getppid())); hold('body'); wait_for('go')")
    arena.await_file("body.started")
    _kill_hard(int(arena.log()[0]))
    arena.touch("go")
    _eventually(lambda: not arena.is_running("body"), "the orphaned command ends")
    bystander = subprocess.Popen(
        python("hold('bystander'); linger()"), env=arena.env, start_new_session=True
    )
    try:
        arena.await_file("bystander.started")
        records = list(arena.place.rglob("*.group"))
        assert len(records) == 1
        records[0].write_text(str(bystander.pid), encoding="ascii")
        code, result = arena.wait(arena.submit("b", "pass"))
        assert (code, result["disturbed"]) == (0, False)
        assert arena.is_running("bystander")
    finally:
        arena.touch("stop")
        bystander.wait(timeout=DEADLINE)


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


def test_second_reservation_from_one_worktree_is_refused(arena: Arena) -> None:
    number = arena.submit("a", "wait_for('go')")
    nested = arena.workdir("a") / "sub" / "folder"
    nested.mkdir(parents=True)
    done = arena.call("submit", "--seconds", "5", "--", *python("log('no')"), cwd=nested)
    assert (done.returncode, done.stdout) == (2, "")
    assert "wait" in done.stderr and "cancel" in done.stderr
    arena.touch("go")
    # The slot is free as soon as the result can be read, however often this is repeated.
    for _ in range(3):
        assert arena.wait(number)[0] == 0
        number = arena.submit("a", "pass")
    assert arena.wait(number)[0] == 0
    assert arena.log() == []


def test_worktree_is_free_once_the_result_is_stored(arena: Arena) -> None:
    number = arena.submit("a", "wait_for('go')")
    entry = next((arena.place / "state" / "queue").iterdir())
    arena.touch("go")
    assert arena.wait(number)[0] == 0
    # Bring back the moment in which the runner has stored the result but still exists.
    _eventually(lambda: not entry.exists(), "the runner cleans up")
    entry.touch()
    fd = os.open(arena.place / "state" / "alive" / number, os.O_RDWR | os.O_CREAT)
    try:
        os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        _lock(fd)
        assert arena.status()["waiting"] == 0
        assert arena.wait(arena.submit("a", "pass"))[0] == 0
    finally:
        os.close(fd)


def test_only_one_of_simultaneous_reservations_from_one_worktree_is_accepted(arena: Arena) -> None:
    callers = [
        subprocess.Popen(
            arena.argv("submit", "--seconds", "5", "--", *python("wait_for('go')")),
            cwd=arena.workdir("a"),
            env=arena.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(4)
    ]
    assert sorted(caller.wait(timeout=DEADLINE) for caller in callers) == [0, 2, 2, 2]


def test_reservation_is_withdrawn_when_the_submitter_dies_before_confirming(arena: Arena) -> None:
    # Plays the submitter's side of the handshake, up to the point where it is killed.
    number = "0badc0de"
    request = {
        "ticket": 1,
        "number": number,
        "slot": "0" * 16,
        "seconds": 5,
        "command": python("log('no')"),
    }
    with subprocess.Popen(
        arena.argv("_runner"), env=arena.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as runner:
        assert runner.stdin is not None and runner.stdout is not None
        runner.stdin.write(json.dumps(request).encode("ascii") + b"\n")
        runner.stdin.flush()
        assert runner.stdout.readline() == b"ready\n"
        assert arena.status()["waiting"] == 1
        runner.stdin.close()
        assert runner.stdout.read() == b""
    assert arena.status()["waiting"] == 0
    assert arena.call("wait", number).returncode == 2
    assert arena.log() == []


def test_reservation_from_inside_a_running_command_is_refused(arena: Arena) -> None:
    inner = arena.argv("submit", "--seconds", "1", "--", "anything")
    code = f"log(str(subprocess.run({inner!r}, cwd=SHARED).returncode))"
    assert arena.wait(arena.submit("a", code))[0] == 0
    assert arena.log() == ["2"]


@pytest.mark.parametrize("seconds", ["60.5", "0", "-1", "nan", "inf", "soon"])
def test_seconds_outside_the_limit_are_refused(arena: Arena, seconds: str) -> None:
    done = arena.call("submit", f"--seconds={seconds}", "--", *python("log('no')"))
    assert (done.returncode, done.stdout) == (2, "")
    assert "seconds" in done.stderr
    assert arena.status()["waiting"] == 0


@pytest.mark.parametrize(
    "args",
    [("submit", "--seconds", "5"), ("submit", "--seconds", "5", "--"), ("status", "--", "x")],
    ids=["no separator", "empty command", "command for a command that takes none"],
)
def test_malformed_command_lines_are_refused(arena: Arena, args: tuple[str, ...]) -> None:
    done = arena.call(*args)
    assert (done.returncode, done.stdout) == (2, "")
    assert "--" in done.stderr


@pytest.mark.parametrize("command", ["wait", "cancel"])
@pytest.mark.parametrize("number", ["00000000", "../state", "ABCDEF12"])
def test_unknown_numbers_are_refused(arena: Arena, command: str, number: str) -> None:
    done = arena.call(command, number)
    assert (done.returncode, done.stdout) == (2, "")
    assert "reservation" in done.stderr


@pytest.mark.parametrize(
    "args",
    [
        ("submit", "--seconds", "5", "--", "anything"),
        ("run", "--seconds", "5", "--foreground", "--", "anything"),
        ("status",),
        ("wait", "00000000"),
        ("cancel", "00000000"),
    ],
    ids=lambda args: args[0],
)
def test_uninitialized_folder_is_refused_without_creating_it(
    bare: Arena, args: tuple[str, ...]
) -> None:
    done = bare.call(*args)
    assert (done.returncode, done.stdout) == (2, "")
    assert "init" in done.stderr
    assert not bare.place.exists()


# --------------------------------------------------------------------------- #
# init, cancel, run and status
# --------------------------------------------------------------------------- #


def test_init_copies_the_script_and_the_copy_works_on_its_own(arena: Arena) -> None:
    copy = arena.place / "exclusive.py"
    assert copy.read_bytes() == SCRIPT.read_bytes()
    for args in (["init", "--max-seconds", "60"], ["run", "--seconds", "5", "--", *python("pass")]):
        done = subprocess.run(
            [PYTHON, str(copy), *args],
            cwd=arena.workdir("a"),
            env=arena.env,
            capture_output=True,
            encoding="utf-8",
            timeout=DEADLINE,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    assert copy.read_bytes() == SCRIPT.read_bytes()


def test_init_changes_the_settings_only_while_nothing_is_reserved(arena: Arena) -> None:
    number = arena.submit("a", "wait_for('go')")
    refused = arena.call("init", "--max-seconds", "1")
    assert refused.returncode == 2 and refused.stderr
    arena.touch("go")
    arena.wait(number)
    assert arena.call("init", "--max-seconds", "1").returncode == 0
    assert arena.call("submit", "--seconds", "2", "--", *python("pass")).returncode == 2


def test_cancel_removes_a_waiting_reservation(arena: Arena) -> None:
    arena.submit("a", "touch('up'); wait_for('go')")
    arena.await_file("up")
    number = arena.submit("b", "log('no')")
    assert arena.call("cancel", number).returncode == 0
    assert arena.status()["waiting"] == 0
    exit_code, result = arena.wait(number)
    assert (exit_code, result["state"], result["exit_code"]) == (4, "cancelled", None)
    arena.touch("go")
    assert arena.wait(arena.submit("b", "log('yes')"))[0] == 0
    assert arena.log() == ["yes"]


def test_cancel_stops_a_running_command_and_its_child(arena: Arena) -> None:
    number = arena.submit("a", "spawn(\"hold('child'); linger()\"); hold('body'); linger()")
    arena.await_file("body.started")
    arena.await_file("child.started")
    assert arena.call("cancel", number).returncode == 0
    assert (arena.is_running("body"), arena.is_running("child")) == (False, False)
    assert arena.wait(number)[0] == 4


def test_cancel_of_a_finished_reservation_keeps_its_result(arena: Arena) -> None:
    number = arena.submit("a", "pass")
    assert arena.wait(number)[0] == 0
    assert arena.call("cancel", number).returncode == 0
    assert arena.wait(number)[1]["state"] == "finished"


@pytest.mark.parametrize("mode", [(), ("--foreground",)], ids=["detached", "foreground"])
def test_run_waits_and_returns_the_outcome(arena: Arena, mode: tuple[str, ...]) -> None:
    outcomes = []
    for code, seconds in (("pass", 5), ("sys.exit(3)", 5), ("linger()", 0.2)):
        done = arena.call("run", "--seconds", str(seconds), *mode, "--", *python(code))
        result = json.loads(done.stdout)
        assert result["id"] in done.stderr
        outcomes.append((done.returncode, result["state"], result["exit_code"]))
    assert outcomes == [(0, "finished", 0), (1, "finished", 3), (124, "timed_out", None)]


def test_foreground_run_takes_its_turn(arena: Arena) -> None:
    arena.submit("a", "touch('up'); wait_for('go'); log('first')")
    arena.await_file("up")
    process, _ = arena.start_foreground("b", "log('second')")
    assert arena.log() == []
    arena.touch("go")
    assert process.wait(timeout=DEADLINE) == 0
    assert arena.log() == ["first", "second"]


def test_status_counts_and_nothing_else(arena: Arena) -> None:
    assert arena.status() == {"running": False, "remaining_seconds": None, "waiting": 0}
    arena.submit("a", "touch('up'); wait_for('go')")
    arena.await_file("up")
    arena.submit("b", "pass")
    status = arena.status()
    assert set(status) == {"running", "remaining_seconds", "waiting"}
    assert (status["running"], status["waiting"]) == (True, 1)
    assert 0 < float(str(status["remaining_seconds"])) <= AMPLE_SECONDS


def test_records_hold_neither_the_command_nor_the_work_folder(arena: Arena) -> None:
    finished = arena.submit("a", "pass", COMMAND_MARK)
    arena.wait(finished)
    killed = arena.submit("b", "log(str(os.getppid())); touch('up'); linger()", COMMAND_MARK)
    arena.await_file("up")
    _kill_hard(int(arena.log()[0]))
    arena.wait(killed)
    arena.submit("c", "touch('up2'); wait_for('go')", COMMAND_MARK)
    arena.submit("d", "pass", COMMAND_MARK)
    arena.await_file("up2")

    status = arena.call("status").stdout
    for secret in (COMMAND_MARK, WORKDIR_MARK, finished, killed, str(arena.root)):
        assert secret not in status
    files = [path for path in arena.place.rglob("*") if path.is_file()]
    assert len(files) > 5
    for path in files:
        inside = str(path.relative_to(arena.place))
        try:
            content = path.read_bytes() if path.suffix != ".log" else b""
        except PermissionError:  # Windows refuses to read a locked byte.
            content = b""
        for secret in (COMMAND_MARK, WORKDIR_MARK, str(arena.root)):
            assert secret not in inside and secret.encode() not in content, inside


@posix_only
def test_runner_does_not_show_the_command_in_its_arguments(arena: Arena) -> None:
    arena.submit("a", "log(str(os.getppid())); touch('up'); wait_for('go')", COMMAND_MARK)
    arena.await_file("up")
    ps = shutil.which("ps")
    if ps is None:
        pytest.skip("ps is not installed")
    listed = subprocess.run(
        [ps, "-ww", "-o", "args=", "-p", arena.log()[0]],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    if listed.returncode != 0:
        pytest.skip("ps is not allowed here")
    assert "exclusive.py" in listed.stdout
    assert COMMAND_MARK not in listed.stdout and WORKDIR_MARK not in listed.stdout


def test_help_lists_the_exit_codes(bare: Arena) -> None:
    done = bare.call("--help")
    assert done.returncode == 0
    for code in ("0", "1", "2", "3", "4", "75", "124"):
        assert any(line.split()[:1] == [code] for line in done.stdout.splitlines()), code


# --------------------------------------------------------------------------- #
# Files that Windows refuses to open for a moment
# --------------------------------------------------------------------------- #


@pytest.fixture
def module() -> ModuleType:
    """The script as a module. These tests need a moment that no process can time."""
    spec = importlib.util.spec_from_file_location("exclusive_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = loaded  # Dataclasses look their module up by name.
    spec.loader.exec_module(loaded)
    return loaded


@pytest.mark.parametrize("reader", ["is_locked", "try_acquire", "read_json"])
def test_file_refused_for_a_moment_is_read_again(
    module: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    path = tmp_path / "file"
    path.write_text('{"a": 1}', encoding="ascii")
    refusals = [PermissionError(13, "Permission denied")] * 3
    real_open, real_read = os.open, Path.read_bytes

    def refuse_first(real: Callable[..., object]) -> Callable[..., object]:
        def call(*args: object, **options: object) -> object:
            if refusals:
                raise refusals.pop()
            return real(*args, **options)

        return call

    monkeypatch.setattr(module, "IS_WINDOWS", True)
    if reader == "read_json":
        monkeypatch.setattr(Path, "read_bytes", refuse_first(real_read))
        assert module.read_json(path) == {"a": 1}
    else:
        monkeypatch.setattr(module.os, "open", refuse_first(real_open))
        if reader == "is_locked":
            assert module.is_locked(path) is False
        else:
            lock = module.FileLock.try_acquire(path)
            assert lock is not None
            lock.release()
    assert refusals == []


@pytest.mark.skipif(not IS_WINDOWS, reason="only Windows refuses a file that is being deleted")
def test_lock_can_be_probed_while_its_file_is_being_deleted(
    module: ModuleType, tmp_path: Path
) -> None:
    path = tmp_path / "alive"
    done = threading.Event()

    def come_and_go() -> None:
        while not done.is_set():
            with contextlib.suppress(PermissionError):
                path.touch()
                path.unlink()

    def is_refused() -> bool:
        try:
            os.close(os.open(path, os.O_RDONLY))
        except FileNotFoundError:
            return False
        except PermissionError:
            return True
        return False

    thread = threading.Thread(target=come_and_go)
    thread.start()
    try:
        limit = time.monotonic() + 5
        while not is_refused():
            if time.monotonic() > limit:
                pytest.skip("Windows refused nothing here, so there is nothing to test")
        for _ in range(200):
            assert module.is_locked(path) is False
    finally:
        done.set()
        thread.join()
