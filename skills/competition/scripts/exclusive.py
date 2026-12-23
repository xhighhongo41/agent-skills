#!/usr/bin/env python3
"""Run commands from several agents one at a time on one machine.

Agents that work side by side share one GPU and one set of cores, so a timing or a
GPU job is only meaningful while nothing else runs. An agent *reserves* a command
here instead of running it. A detached runner process waits for the command's turn,
runs it, enforces its time limit and stores the result, so the queue keeps moving
even when the agent that made the reservation is stopped for hours::

    python3 exclusive.py --dir DIR init --max-seconds 600
    python3 DIR/exclusive.py submit --seconds 120 -- python bench.py
    python3 DIR/exclusive.py wait 1f2e3d4c --for 60

How it holds together:

* Every claim is an OS file lock, never the mere presence of a file. The OS drops a
  lock when its holder dies, so a killed runner cannot block the queue.
* A runner holds its *alive* lock from before its reservation becomes visible until
  its result is stored. A visible reservation whose lock is free is therefore dead.
* The *turn* lock is what excludes: only its holder runs a command. Tickets merely
  decide who tries to take it.
* Each run has a *busy* lock whose descriptor the command inherits. It outlives a
  killed runner for as long as a descendant keeps it, which is the evidence needed
  before stopping processes by a recorded, possibly reused, group number. Only the
  holder of the turn lock may touch these locks.

The command is handed to the runner through a pipe. Neither the command nor the
folder it runs in is written to disk or shown in a process list by this script.

The parts that depend on the operating system are the three sections marked
"Platform part"; everything else is common.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import errno
import hashlib
import json
import math
import os
import re
import secrets
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import IO, Any, TypeVar

IS_WINDOWS = os.name == "nt"

_T = TypeVar("_T")

if IS_WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes
else:
    import fcntl

# --------------------------------------------------------------------------- #
# Conventions
# --------------------------------------------------------------------------- #

EXIT_OK = 0
EXIT_COMMAND_FAILED = 1
EXIT_REFUSED = 2
EXIT_LOST = 3
EXIT_CANCELLED = 4
EXIT_NOT_FINISHED = 75
EXIT_TIMED_OUT = 124

EXIT_CODE_HELP = f"""\
exit codes of wait and run:
  {EXIT_OK:<4} the command succeeded
  {EXIT_COMMAND_FAILED:<4} the command ended with a non-zero code, or could not be started
  {EXIT_REFUSED:<4} wrong usage, or the reservation was refused
  {EXIT_LOST:<4} the runner died without leaving a result
  {EXIT_CANCELLED:<4} the reservation was cancelled
  {EXIT_NOT_FINISHED:<4} not finished yet; call wait again
  {EXIT_TIMED_OUT:<4} the command was stopped at its time limit
"""

#: States a result can report.
FINISHED = "finished"
TIMED_OUT = "timed_out"
CANCELLED = "cancelled"
LOST = "lost"

#: Codes a shell reports for a command it cannot find or cannot execute.
CODE_NOT_FOUND = 127
CODE_NOT_EXECUTABLE = 126

DEFAULT_GRACE_SECONDS = 5.0

#: How often waiting processes look again. Short intervals would disturb the very
#: measurements this script protects; the variable exists for the tests.
DEFAULT_POLL_SECONDS = 0.5
POLL_VARIABLE = "EXCLUSIVE_POLL_SECONDS"

#: Set for commands run by this script, so that they cannot queue behind themselves.
INSIDE_VARIABLE = "EXCLUSIVE_INSIDE"

#: How often to look while processes are being stopped or a short lock is awaited.
BRISK_POLL_SECONDS = 0.02

#: How long killed processes may take to disappear.
KILL_SETTLE_SECONDS = 2.0

#: How long a new runner may take to report that it holds its reservation.
HANDSHAKE_SECONDS = 30.0

#: How long to queue for the lock that serializes submissions.
ADMISSION_SECONDS = 60.0

SCRIPT_NAME = "exclusive.py"
RESULTS_DIRNAME = "結果"
OUTPUT_NAME = "output.log"
NUMBER_PATTERN = re.compile(r"[0-9a-f]{8}")
ENTRY_PATTERN = re.compile(r"(\d{12})-([0-9a-f]{8})-([0-9a-f]{16})")

#: Hidden subcommand under which the script starts itself as a runner.
RUNNER_COMMAND = "_runner"

#: Messages of the handshake between ``submit`` and the runner.
READY = b"ready\n"
GO = b"go\n"

#: Contents of a run's group record besides a number.
GROUP_UNKNOWN = ""
GROUP_GONE = "gone"
GROUP_GIVEN_UP = "given-up"


class RefusedError(Exception):
    """A request that cannot be served; the message says what to do instead."""


# --------------------------------------------------------------------------- #
# Platform part 1 of 3: file locks
# --------------------------------------------------------------------------- #

if IS_WINDOWS:

    def _lock_fd(fd: int) -> None:
        """Lock the first byte, raising ``OSError`` when another handle holds it."""
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock_fd(fd: int) -> None:
        """Unlock explicitly: the system may take its time after a mere close."""
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

    def _probe_fd(fd: int) -> None:
        """Raise ``OSError`` when the byte is locked: locks are mandatory, reads fail."""
        os.read(fd, 1)

else:

    def _lock_fd(fd: int) -> None:
        """Take the lock, raising ``OSError`` when another open file holds it."""
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_fd(fd: int) -> None:
        """Do nothing: closing suffices, and ``LOCK_UN`` would drop inherited holds too."""

    def _probe_fd(fd: int) -> None:
        """Raise ``OSError`` when the lock is held; probes never exclude each other."""
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)


#: Error numbers that mean "held by someone else" rather than "broken".
_HELD_ERRNOS = frozenset({errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK})


def settled(action: Callable[[], _T]) -> _T:  # noqa: UP047 - Python 3.9 has no such syntax.
    """Do something to a file, trying again while Windows refuses it for a moment.

    Windows refuses to open a file that another process is just deleting or renaming,
    and to replace one that is being read. Without the retries, a runner that looked at
    the queue at the moment another one left it would die and lose its reservation.
    """
    for _ in range(50):
        try:
            return action()
        except PermissionError:
            if not IS_WINDOWS:
                raise
            time.sleep(BRISK_POLL_SECONDS)
    return action()


class FileLock:
    """An exclusive OS lock on a file; the OS drops it when its last holder dies.

    Attributes:
        fd: Descriptor that carries the lock. A child that inherits it holds the lock
            as well, on POSIX.
    """

    def __init__(self, fd: int) -> None:
        self.fd = fd

    @classmethod
    def try_acquire(cls, path: Path) -> FileLock | None:
        """Take the lock without blocking, or return ``None`` when it is held.

        Raises:
            OSError: The file cannot be opened, or the file system has no locks.
        """
        fd = settled(lambda: os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        try:
            _lock_fd(fd)
        except OSError as error:
            os.close(fd)
            if error.errno in _HELD_ERRNOS:
                return None
            raise
        return cls(fd)

    def release(self) -> None:
        """Close this process's hold on the lock."""
        try:
            _unlock_fd(self.fd)
        finally:
            os.close(self.fd)


def is_locked(path: Path) -> bool:
    """Tell whether a live process holds the lock, without disturbing other observers."""
    try:
        fd = settled(lambda: os.open(path, os.O_RDONLY))
    except FileNotFoundError:
        return False
    try:
        _probe_fd(fd)
    except OSError as error:
        if error.errno in _HELD_ERRNOS:
            return True
        raise
    finally:
        os.close(fd)
    return False


# --------------------------------------------------------------------------- #
# Platform part 2 of 3: detached start
# --------------------------------------------------------------------------- #

if IS_WINDOWS:

    def start_detached(arguments: Sequence[str]) -> subprocess.Popen[bytes]:
        """Start a process that outlives the caller, with pipes on stdin and stdout.

        The process gets a console of its own without a window rather than none at all:
        only processes that share a console can be sent ``CTRL_BREAK_EVENT``.
        """
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            return _popen_piped(
                arguments, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB
            )
        except OSError:  # The surrounding job does not let its members leave.
            return _popen_piped(arguments, creationflags=flags)

    def leave_parent() -> None:
        """Do nothing: Windows does not tie a process to the one that started it."""

    def let_go(process: subprocess.Popen[bytes]) -> None:
        """Do nothing: the runner is the started process itself and keeps running."""

    def kill_detached(process: subprocess.Popen[bytes]) -> None:
        """Kill a process from :func:`start_detached`."""
        process.kill()
        process.wait()

else:

    def start_detached(arguments: Sequence[str]) -> subprocess.Popen[bytes]:
        """Start a process that outlives the caller, with pipes on stdin and stdout."""
        return _popen_piped(arguments, start_new_session=True)

    def leave_parent() -> None:
        """Continue in a child whose parent exits at once.

        Tools that time out an agent's command often kill all its descendants, which
        would include the runner while ``run`` is still waiting for it.
        """
        if os.fork():
            os._exit(0)

    def let_go(process: subprocess.Popen[bytes]) -> None:
        """Reap the intermediate process that :func:`leave_parent` ended."""
        process.wait()

    def kill_detached(process: subprocess.Popen[bytes]) -> None:
        """Kill a process from :func:`start_detached` and the child it continued in."""
        with contextlib.suppress(OSError):  # Already gone, or only a zombie is left.
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _popen_piped(arguments: Sequence[str], **options: object) -> subprocess.Popen[bytes]:
    """Start a process with pipes on stdin and stdout and nothing on stderr."""
    return subprocess.Popen(
        list(arguments),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **options,
    )


# --------------------------------------------------------------------------- #
# Platform part 3 of 3: a command and its descendants
# --------------------------------------------------------------------------- #

if IS_WINDOWS:
    _CREATE_SUSPENDED = 0x4
    _JOB_BASIC_ACCOUNTING = 1
    _JOB_EXTENDED_LIMITS = 9
    _JOB_KILL_ON_CLOSE = 0x2000

    class _BasicLimits(ctypes.Structure):
        """``JOBOBJECT_BASIC_LIMIT_INFORMATION``."""

        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""

        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _Accounting(ctypes.Structure):
        """``JOBOBJECT_BASIC_ACCOUNTING_INFORMATION``."""

        _fields_ = [
            ("Times", ctypes.c_int64 * 4),
            ("TotalPageFaultCount", wintypes.DWORD),
            ("TotalProcesses", wintypes.DWORD),
            ("ActiveProcesses", wintypes.DWORD),
            ("TotalTerminatedProcesses", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    _kernel32.QueryInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
    )
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)

    def _check(succeeded: int) -> int:
        """Return a Win32 result, raising ``OSError`` when it reports failure."""
        if not succeeded:
            raise ctypes.WinError(ctypes.get_last_error())
        return succeeded

    def open_wakeup() -> int | None:
        """Return ``None``: waiting for a process is efficient without a wakeup pipe."""
        return None

    def recorded_tree(record: str) -> ProcessTree | None:
        """Return ``None``: a dead runner's job object already took its processes along."""
        return None

    class ProcessTree:
        """A command and everything it started, held together by a job object.

        The only handle of the job belongs to this process, so that the system ends the
        whole tree when the runner dies. The busy lock is not needed and not passed on.
        """

        def __init__(
            self,
            command: Sequence[str],
            env: dict[str, str],
            output: IO[bytes],
            busy: FileLock,
            group_fd: int,
            signals: StopSignals,
        ) -> None:
            self._job = _check(_kernel32.CreateJobObjectW(None, None))
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _JOB_KILL_ON_CLOSE
            _check(
                _kernel32.SetInformationJobObject(
                    self._job, _JOB_EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)
                )
            )
            # Suspended until it is in the job, so that no child can escape before that.
            self._process = subprocess.Popen(
                list(command),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED,
            )
            handle = int(self._process._handle)
            try:
                _check(_kernel32.AssignProcessToJobObject(self._job, handle))
                if _ntdll.NtResumeProcess(handle) != 0:  # An NTSTATUS, where 0 is success.
                    raise OSError(errno.EIO, "the new process could not be resumed")
            except OSError:
                self._process.kill()
                raise

        def wait(self, timeout: float) -> int | None:
            """Return the command's exit code, or ``None`` when ``timeout`` passes first."""
            try:
                return self._process.wait(timeout)
            except subprocess.TimeoutExpired:
                return None

        def is_alive(self) -> bool:
            """Tell whether any member of the tree is left."""
            usage = _Accounting()
            _check(
                _kernel32.QueryInformationJobObject(
                    self._job,
                    _JOB_BASIC_ACCOUNTING,
                    ctypes.byref(usage),
                    ctypes.sizeof(usage),
                    None,
                )
            )
            return usage.ActiveProcesses > 0

        def ask_to_stop(self) -> bool:
            """Send ``CTRL_BREAK_EVENT``. Returns ``False`` when it cannot be delivered.

            Once the command itself has ended its group number may mean nothing to the
            console, which could then pass the event on to the agent's own shell.
            """
            if self._process.poll() is not None:
                return False
            try:
                os.kill(self._process.pid, signal.CTRL_BREAK_EVENT)
            except OSError:
                return False
            return True

        def kill(self) -> None:
            """Terminate every member of the job."""
            _kernel32.TerminateJobObject(self._job, 1)

else:

    def open_wakeup() -> int | None:
        """Return a pipe that becomes readable on any signal, including a child's end."""
        reader, writer = os.pipe()
        os.set_blocking(writer, False)
        signal.set_wakeup_fd(writer, warn_on_full_buffer=False)
        # Only signals with a Python handler reach the pipe.
        signal.signal(signal.SIGCHLD, lambda number, frame: None)
        return reader

    def recorded_tree(record: str) -> ProcessGroup | None:
        """Return the process group a dead runner recorded, if it can still be that one."""
        if not record.isdigit() or int(record) <= 1:
            return None
        group = int(record)
        try:
            # The first process led its own session. A process with this number in another
            # session is a stranger that was given the number later.
            if os.getsid(group) != group:
                return None
        except OSError:
            pass  # The first process is gone, but its descendants keep the group.
        return ProcessGroup(group)

    class ProcessGroup:
        """A process group that can be watched and stopped as one unit."""

        def __init__(self, group: int) -> None:
            self._group = group
            self._gone = False

        def _signal(self, number: int) -> None:
            """Signal the group unless it was seen empty: its number may be reused by then."""
            if self._gone:
                return
            try:
                os.killpg(self._group, number)
            except ProcessLookupError:
                self._gone = True
            except PermissionError:
                pass  # Not ours to signal; macOS also says this when only zombies are left.

        def is_alive(self) -> bool:
            """Tell whether any member of the group is left."""
            self._signal(0)
            return not self._gone

        def ask_to_stop(self) -> bool:
            """Send ``SIGTERM`` to every member."""
            self._signal(signal.SIGTERM)
            return True

        def kill(self) -> None:
            """Send ``SIGKILL`` to every member."""
            self._signal(signal.SIGKILL)

    class ProcessTree(ProcessGroup):
        """A command and everything it started, held together by a process group."""

        def __init__(
            self,
            command: Sequence[str],
            env: dict[str, str],
            output: IO[bytes],
            busy: FileLock,
            group_fd: int,
            signals: StopSignals,
        ) -> None:
            def record_group() -> None:
                # Runs in the child before the command does, so that no command ever
                # runs unrecorded, even if the runner is killed at this very moment.
                os.write(group_fd, str(os.getpid()).encode("ascii"))

            self._signals = signals
            self._process = subprocess.Popen(
                list(command),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                pass_fds=(busy.fd,),
                start_new_session=True,
                preexec_fn=record_group,  # noqa: PLW1509 - this process has one thread.
            )
            super().__init__(self._process.pid)

        def wait(self, timeout: float) -> int | None:
            """Return the command's exit code, or ``None`` when ``timeout`` passes first.

            May return ``None`` early. Death by a signal is reported as 128 plus its
            number, as a shell does.
            """
            code = self._process.poll()
            if code is None:
                self._signals.pause(timeout)
                code = self._process.poll()
            return 128 - code if code is not None and code < 0 else code

        def is_alive(self) -> bool:
            """Tell whether any member of the group is left."""
            self._process.poll()  # An unreaped command would count as a member.
            return super().is_alive()


# --------------------------------------------------------------------------- #
# Stopping and waiting
# --------------------------------------------------------------------------- #


class StopSignals:
    """Turn requests to end this process into a flag, and let them cut a pause short.

    Attributes:
        received: Whether this process was asked to end.
    """

    def __init__(self) -> None:
        self.received = False
        for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
            number = getattr(signal, name, None)
            # What the caller chose to ignore, as nohup does, stays ignored.
            if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
                signal.signal(number, self._receive)
        self._wakeup = open_wakeup()

    def _receive(self, number: int, frame: object) -> None:
        self.received = True

    def pause(self, seconds: float) -> None:
        """Sleep for ``seconds``, or less when a signal arrives."""
        if self._wakeup is None:
            time.sleep(seconds)
        elif select.select([self._wakeup], [], [], seconds)[0]:
            os.read(self._wakeup, 4096)


def wait_until(condition: Callable[[], bool], seconds: float) -> bool:
    """Look repeatedly until ``condition`` holds; return ``False`` when time runs out."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(BRISK_POLL_SECONDS)
    return True


def stop_tree(
    tree: ProcessTree | ProcessGroup, grace: float, is_gone: Callable[[], bool] | None = None
) -> bool:
    """Ask a tree to stop, and kill what is left after ``grace`` seconds.

    Args:
        tree: The processes to stop.
        grace: Seconds between the request and the kill.
        is_gone: Condition to reach. Defaults to the tree having no members.

    Returns:
        Whether the condition was reached.
    """
    if is_gone is None:

        def is_gone() -> bool:
            return not tree.is_alive()

    if is_gone():
        return True
    if tree.ask_to_stop() and wait_until(is_gone, grace):
        return True
    if not tree.is_alive():  # What is left is outside the tree; killing cannot help.
        return is_gone()
    tree.kill()
    return wait_until(is_gone, KILL_SETTLE_SECONDS)


def poll_seconds() -> float:
    """Return the interval at which waiting processes look again."""
    try:
        value = float(os.environ.get(POLL_VARIABLE, ""))
    except ValueError:
        return DEFAULT_POLL_SECONDS
    return value if math.isfinite(value) and value > 0 else DEFAULT_POLL_SECONDS


# --------------------------------------------------------------------------- #
# Files of a competition
# --------------------------------------------------------------------------- #


@dataclasses.dataclass(frozen=True)
class Config:
    """Settings of one competition folder.

    Attributes:
        max_seconds: Longest time limit a reservation may ask for.
        grace: Seconds between asking a command to stop and killing it.
        salt: Random text that keeps slot digests from being looked up.
    """

    max_seconds: float
    grace: float
    salt: str


@dataclasses.dataclass(frozen=True)
class Reservation:
    """One place in the queue; everything known about it is in its file name.

    Attributes:
        ticket: Position; smaller runs first.
        number: Random number the agent knows the reservation by.
        slot: Digest of the worktree it was made from.
    """

    ticket: int
    number: str
    slot: str

    @property
    def entry_name(self) -> str:
        """Name of the queue entry."""
        return f"{self.ticket:012d}-{self.number}-{self.slot}"


@dataclasses.dataclass(frozen=True)
class Result:
    """How a reservation ended.

    Attributes:
        state: ``finished``, ``timed_out``, ``cancelled`` or ``lost``.
        exit_code: Exit code of the command, only when it ended by itself.
        seconds: Time the command ran, or ``None`` when unknown.
        disturbed: Whether leftovers of an earlier command ran at the same time.
    """

    state: str
    exit_code: int | None = None
    seconds: float | None = 0.0
    disturbed: bool = False


@dataclasses.dataclass(frozen=True)
class Place:
    """Paths inside a competition folder.

    Attributes:
        root: Absolute path of the folder.
    """

    root: Path

    @property
    def state(self) -> Path:
        """Folder of everything that is not a result."""
        return self.root / "state"

    @property
    def config(self) -> Path:
        """Settings written by ``init``."""
        return self.state / "config.json"

    @property
    def queue(self) -> Path:
        """Folder of queue entries, empty files named by :class:`Reservation`."""
        return self.state / "queue"

    @property
    def alive(self) -> Path:
        """Folder of the locks held by runners, one per reservation number."""
        return self.state / "alive"

    @property
    def cancel(self) -> Path:
        """Folder of cancellation requests, one empty file per reservation number."""
        return self.state / "cancel"

    @property
    def runs(self) -> Path:
        """Folder of :class:`Trace` files."""
        return self.state / "runs"

    def results(self, number: str) -> Path:
        """Folder of one reservation's output and result."""
        return self.root / RESULTS_DIRNAME / number

    def output(self, number: str) -> Path:
        """File that receives a command's standard output and standard error."""
        return self.results(number) / OUTPUT_NAME


def write_whole(path: Path, content: bytes) -> None:
    """Write a file so that readers see the old content or all of the new one."""
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        temporary.write_bytes(content)
        settled(lambda: os.replace(temporary, path))
    except OSError:
        remove(temporary)
        raise


def write_json(path: Path, value: object) -> None:
    """Write a JSON file with :func:`write_whole`."""
    write_whole(path, json.dumps(value).encode("ascii"))


def read_json(path: Path) -> dict[str, Any] | None:
    """Return the object in a JSON file, or ``None`` when there is no such file.

    The values are ``Any`` because only the caller knows which file it asked for.
    """
    try:
        value = json.loads(settled(path.read_bytes))
    except FileNotFoundError:
        return None
    return value if isinstance(value, dict) else None


def remove(path: Path) -> None:
    """Delete a file if possible. What another process keeps open is swept up later."""
    with contextlib.suppress(FileNotFoundError, PermissionError):
        path.unlink()


def load_config(place: Place) -> Config:
    """Read the settings.

    Raises:
        RefusedError: The folder was not initialized.
    """
    try:
        stored = read_json(place.config) or {}
        return Config(float(stored["max_seconds"]), float(stored["grace"]), str(stored["salt"]))
    except (KeyError, TypeError, ValueError) as error:
        raise RefusedError(
            "this folder is not initialized; run `init --max-seconds N` first, "
            "or point --dir at the competition's folder."
        ) from error


def read_result(place: Place, number: str) -> Result | None:
    """Return the stored result, or ``None`` when there is none yet."""
    stored = read_json(place.results(number) / "result.json")
    if stored is None:
        return None
    return Result(**{field.name: stored[field.name] for field in dataclasses.fields(Result)})


def write_result(place: Place, number: str, result: Result) -> None:
    """Store the result, which is what makes a reservation finished."""
    content = {"id": number, **dataclasses.asdict(result)}
    write_json(place.results(number) / "result.json", content)


def live_reservations(place: Place) -> list[Reservation]:
    """Return the reservations that have a runner and no result, in order of ticket."""
    live = []
    for name in os.listdir(place.queue):
        match = ENTRY_PATTERN.fullmatch(name)
        if match is None:
            continue
        reservation = Reservation(int(match[1]), match[2], match[3])
        if is_locked(place.alive / reservation.number) and not read_result(
            place, reservation.number
        ):
            live.append(reservation)
    return sorted(live, key=lambda reservation: reservation.ticket)


def sweep(place: Place) -> None:
    """Delete what dead runners left in the queue. Needs the admission lock.

    Without that lock a reservation being set up could be mistaken for a dead one.
    """
    for name in os.listdir(place.queue):
        match = ENTRY_PATTERN.fullmatch(name)
        if match is not None and not is_locked(place.alive / match[2]):
            remove(place.queue / name)
    for folder in (place.cancel, place.alive):
        for name in os.listdir(folder):
            if not is_locked(place.alive / name):
                remove(folder / name)


# --------------------------------------------------------------------------- #
# Leftovers of earlier runs
# --------------------------------------------------------------------------- #


class Trace:
    """Files that let the next runner find what a run may have left behind.

    ``.busy`` is the lock the command inherits, ``.group`` its process group, and
    ``.ends`` the time of its limit, for ``status``.
    """

    def __init__(self, place: Place, number: str) -> None:
        self._busy = place.runs / f"{number}.busy"
        self._group = place.runs / f"{number}.group"
        self._ends = place.runs / f"{number}.ends"

    def create(self, ends_at: float) -> FileLock:
        """Write the files and return the held busy lock."""
        self.record_group(GROUP_UNKNOWN)
        write_json(self._ends, {"ends_at": ends_at})
        busy = FileLock.try_acquire(self._busy)
        if busy is None:
            raise OSError(errno.EBUSY, os.strerror(errno.EBUSY))
        return busy

    def open_group(self) -> int:
        """Return a descriptor through which the command records its process group."""
        return os.open(self._group, os.O_WRONLY)

    def record_group(self, record: str) -> None:
        """Replace the group record."""
        self._group.write_text(record, encoding="ascii")

    def read_group(self) -> str:
        """Return the group record, or :data:`GROUP_UNKNOWN` when it is missing."""
        try:
            return self._group.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            return GROUP_UNKNOWN

    def remaining_seconds(self) -> float | None:
        """Return the time left until the limit, or ``None`` when nothing was started."""
        stored = read_json(self._ends)
        if stored is None:
            return None
        return max(0.0, stored["ends_at"] - time.time())

    def is_free(self) -> bool:
        """Tell whether no process holds the busy lock. Needs the turn lock."""
        lock = FileLock.try_acquire(self._busy)
        if lock is None:
            return False
        lock.release()
        return True

    def discard_if_free(self) -> bool:
        """Delete the files unless a process still holds the busy lock."""
        if not self.is_free():
            return False
        # The busy file goes last: it is what makes the next runner look at the others.
        for path in (self._ends, self._group, self._busy):
            remove(path)
        return True


def clear_leftovers(place: Place, grace: float) -> bool:
    """Stop what earlier commands left running. Needs the turn lock.

    Processes are only signalled while the busy lock proves that descendants exist.

    Returns:
        Whether something is left that could not be stopped.
    """
    disturbed = False
    for path in sorted(place.runs.glob("*.busy")):
        trace = Trace(place, path.stem)
        if trace.discard_if_free():
            continue
        record = trace.read_group()
        stopped = False
        if record != GROUP_GIVEN_UP:  # Waiting out the grace period once is enough.
            tree = recorded_tree(record)
            if tree is None:
                stopped = wait_until(trace.is_free, grace)
            else:
                stopped = stop_tree(
                    tree,
                    grace,
                    lambda trace=trace, tree=tree: trace.is_free() and not tree.is_alive(),
                )
        disturbed = disturbed or not stopped
        if not trace.discard_if_free():
            trace.record_group(GROUP_GIVEN_UP)
    return disturbed


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #


class Runner:
    """The process that waits for a reservation's turn and runs its command."""

    def __init__(
        self,
        place: Place,
        config: Config,
        reservation: Reservation,
        seconds: float,
        command: Sequence[str],
    ) -> None:
        self._place = place
        self._config = config
        self._reservation = reservation
        self._number = reservation.number
        self._seconds = seconds
        self._command = command
        self._signals = StopSignals()
        self._alive: FileLock | None = None
        self._turn: FileLock | None = None

    def publish(self) -> None:
        """Make the reservation visible, holding its alive lock from before that."""
        self._place.results(self._number).mkdir(parents=True)
        self._place.output(self._number).touch()
        self._alive = FileLock.try_acquire(self._place.alive / self._number)
        if self._alive is None:
            raise OSError(errno.EBUSY, os.strerror(errno.EBUSY))
        (self._place.queue / self._reservation.entry_name).touch()

    def withdraw(self) -> None:
        """Undo :meth:`publish`, however far it got."""
        remove_reservation(self._place, self._reservation)
        self._release()

    def run(self) -> None:
        """Wait for the turn, run the command and store the result."""
        result = Result(LOST, seconds=None)
        try:
            result = self._perform()
        except Exception as error:  # noqa: BLE001 - nobody else is left to report it.
            self._note(f"the runner failed: {describe(error)}")
        finally:
            try:
                write_result(self._place, self._number, result)
            finally:
                remove(self._place.queue / self._reservation.entry_name)
                remove(self._place.cancel / self._number)
                self._release()

    def _release(self) -> None:
        if self._turn is not None:
            self._turn.release()
        if self._alive is not None:
            self._alive.release()
            remove(self._place.alive / self._number)

    def _note(self, message: str) -> None:
        """Append a remark of this script to the command's output."""
        path = self._place.output(self._number)
        with contextlib.suppress(OSError), path.open("a", encoding="utf-8") as stream:
            stream.write(f"exclusive: {message}\n")

    def _is_stop_requested(self) -> bool:
        return self._signals.received or (self._place.cancel / self._number).exists()

    def _perform(self) -> Result:
        while not self._try_take_turn():
            if self._is_stop_requested():
                return Result(CANCELLED)
            self._signals.pause(poll_seconds())
        disturbed = clear_leftovers(self._place, self._config.grace)
        if self._is_stop_requested():
            return Result(CANCELLED, disturbed=disturbed)
        return self._execute(disturbed)

    def _try_take_turn(self) -> bool:
        """Take the turn lock if no live reservation has a smaller ticket."""
        live = live_reservations(self._place)
        if any(other.ticket < self._reservation.ticket for other in live):
            return False
        self._turn = FileLock.try_acquire(self._place.state / "turn.lock")
        return self._turn is not None

    def _execute(self, disturbed: bool) -> Result:
        """Run the command and make sure nothing of it is left. Needs the turn lock."""
        trace = Trace(self._place, self._number)
        busy = trace.create(time.time() + self._seconds)
        started = time.monotonic()
        try:
            tree = self._start(trace, busy)
        except OSError as error:
            trace.discard_if_free()
            self._note(f"the command could not be started: {describe(error)}")
            is_missing = isinstance(error, FileNotFoundError)
            return Result(
                FINISHED,
                CODE_NOT_FOUND if is_missing else CODE_NOT_EXECUTABLE,
                disturbed=disturbed,
            )
        try:
            state, code = self._watch(tree, started + self._seconds)
            seconds = round(time.monotonic() - started, 3)
        finally:
            stop_tree(tree, self._config.grace)
            if not tree.is_alive():
                trace.record_group(GROUP_GONE)
            trace.discard_if_free()
        return Result(state, code, seconds, disturbed)

    def _start(self, trace: Trace, busy: FileLock) -> ProcessTree:
        """Start the command and leave it as the only holder of the busy lock."""
        group_fd = trace.open_group()
        env = {**os.environ, INSIDE_VARIABLE: "1"}
        try:
            with self._place.output(self._number).open("ab") as output:
                return ProcessTree(self._command, env, output, busy, group_fd, self._signals)
        finally:
            busy.release()
            os.close(group_fd)

    def _watch(self, tree: ProcessTree, deadline: float) -> tuple[str, int | None]:
        """Wait for the command to end, its limit to pass, or a request to stop."""
        while True:
            left = deadline - time.monotonic()
            code = tree.wait(max(0.0, min(left, poll_seconds())))
            if code is not None:
                return FINISHED, code
            if self._is_stop_requested():
                return CANCELLED, None
            if time.monotonic() >= deadline:
                return TIMED_OUT, None


def describe(error: Exception) -> str:
    """Name an error without the paths its full text may contain."""
    return getattr(error, "strerror", None) or type(error).__name__


def remove_reservation(place: Place, reservation: Reservation) -> None:
    """Delete the visible files of a reservation that never came into force."""
    remove(place.queue / reservation.entry_name)
    remove(place.output(reservation.number))
    with contextlib.suppress(OSError):
        place.results(reservation.number).rmdir()


def serve(place: Place) -> int:
    """Be the detached runner of the reservation described on standard input.

    The reservation comes into force only when ``submit`` answers :data:`GO`. If
    ``submit`` dies before that, the pipe closes and the reservation is withdrawn.
    """
    leave_parent()
    request = json.loads(sys.stdin.buffer.readline())
    runner = Runner(
        place,
        load_config(place),
        Reservation(request["ticket"], request["number"], request["slot"]),
        request["seconds"],
        request["command"],
    )
    try:
        runner.publish()
        sys.stdout.buffer.write(READY)
        sys.stdout.buffer.flush()
        in_force = sys.stdin.buffer.readline() == GO
    except OSError:
        in_force = False
    if not in_force:
        runner.withdraw()
        return EXIT_REFUSED

    # Nothing may keep the pipes of the agent's tool call open.
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1):
        os.dup2(null, fd)
    os.close(null)
    runner.run()
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Reserving
# --------------------------------------------------------------------------- #


@contextlib.contextmanager
def admission(place: Place) -> Iterator[None]:
    """Hold the lock under which reservations are made and settings are changed.

    Raises:
        RefusedError: Another submission did not finish in time.
    """
    deadline = time.monotonic() + ADMISSION_SECONDS
    path = place.state / "admission.lock"
    lock = FileLock.try_acquire(path)
    while lock is None:
        if time.monotonic() >= deadline:
            raise RefusedError("other reservations are still being made; try again in a minute.")
        time.sleep(BRISK_POLL_SECONDS)
        lock = FileLock.try_acquire(path)
    try:
        yield
    finally:
        lock.release()


def slot_digest(salt: str) -> str:
    """Identify the worktree the caller is in without revealing its path."""
    here = Path(os.path.realpath(Path.cwd()))
    slot = here
    for folder in (here, *here.parents):
        if os.path.lexists(folder / ".git"):
            slot = folder
            break
    text = salt + os.path.normcase(slot)
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def next_reservation(place: Place, config: Config) -> Reservation:
    """Draw a ticket and a number for the caller's worktree. Needs the admission lock.

    Raises:
        RefusedError: The worktree already has a reservation.
    """
    sweep(place)
    slot = slot_digest(config.salt)
    live = live_reservations(place)
    if any(reservation.slot == slot for reservation in live):
        raise RefusedError(
            "this worktree already has a reservation; `wait` until it ends or `cancel` it, "
            "then reserve again."
        )
    counter = place.state / "ticket.json"
    last = (read_json(counter) or {}).get("last", 0)
    ticket = max([last, *(reservation.ticket for reservation in live)]) + 1
    write_json(counter, {"last": ticket})
    number = secrets.token_hex(4)
    while place.results(number).exists():
        number = secrets.token_hex(4)
    return Reservation(ticket, number, slot)


def check_request(place: Place, seconds: float) -> Config:
    """Return the settings if a reservation of ``seconds`` may be made at all.

    Raises:
        RefusedError: It may not.
    """
    if os.environ.get(INSIDE_VARIABLE):
        raise RefusedError(
            "this command is itself running under a reservation and would wait for itself; "
            "run the work directly, or reserve it after this command ends."
        )
    config = load_config(place)
    if seconds > config.max_seconds:
        raise RefusedError(
            f"--seconds may be at most {config.max_seconds:g} here; "
            "ask for less, or split the work into shorter commands."
        )
    return config


def submit(place: Place, seconds: float, command: Sequence[str]) -> str:
    """Reserve a command, start its detached runner and return the number.

    Raises:
        RefusedError: The reservation is not allowed, or no runner could be started.
    """
    config = check_request(place, seconds)
    with admission(place):
        reservation = next_reservation(place, config)
        request = {**dataclasses.asdict(reservation), "seconds": seconds, "command": list(command)}
        process = start_detached(
            [
                sys.executable,
                "-I",  # The agent's PYTHON* variables are meant for its command.
                os.path.abspath(__file__),
                "--dir",
                str(place.root),
                RUNNER_COMMAND,
            ]
        )
        if not _hand_over(process, request):
            kill_detached(process)
            remove_reservation(place, reservation)
            remove(place.alive / reservation.number)
            raise RefusedError(
                "the background runner did not start, so nothing was reserved; try again, "
                "or use `run --foreground` where background processes are not allowed."
            )
        let_go(process)
    return reservation.number


def _hand_over(process: subprocess.Popen[bytes], request: dict[str, object]) -> bool:
    """Give a new runner its command, and put the reservation in force once it is ready."""
    replies: list[bytes] = []

    def talk() -> None:
        with contextlib.suppress(OSError, ValueError):
            process.stdin.write(json.dumps(request).encode("ascii") + b"\n")
            process.stdin.flush()
            replies.append(process.stdout.readline())

    # A thread, because pipes cannot be read with a timeout on every platform.
    thread = threading.Thread(target=talk, daemon=True)
    thread.start()
    thread.join(HANDSHAKE_SECONDS)
    if replies != [READY]:
        return False
    try:
        process.stdin.write(GO)
        process.stdin.close()
        process.stdout.close()
    except OSError:
        return False
    return True


def run_in_foreground(place: Place, seconds: float, command: Sequence[str]) -> str:
    """Reserve a command and run it from this process. Returns the number.

    Raises:
        RefusedError: The reservation is not allowed.
    """
    config = check_request(place, seconds)
    with admission(place):
        reservation = next_reservation(place, config)
        runner = Runner(place, config, reservation, seconds, command)
        try:
            runner.publish()
        except OSError:
            runner.withdraw()
            raise
    announce(reservation.number)
    runner.run()
    return reservation.number


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def initialize(place: Place, max_seconds: float, grace: float) -> None:
    """Create the folder, or change its settings while nothing is reserved.

    Raises:
        RefusedError: Reservations exist, or the file system has no working locks.
    """
    for folder in (place.queue, place.alive, place.cancel, place.runs):
        folder.mkdir(parents=True, exist_ok=True)
    (place.root / RESULTS_DIRNAME).mkdir(exist_ok=True)
    with admission(place):
        second = FileLock.try_acquire(place.state / "admission.lock")
        if second is not None:
            second.release()
            raise RefusedError(
                "file locks have no effect in this folder; choose one on a local disk."
            )
        sweep(place)
        if live_reservations(place):
            raise RefusedError(
                "the settings cannot change while something is reserved; "
                "wait until `status` shows an empty queue, then run init again."
            )
        try:
            salt = load_config(place).salt
        except RefusedError:
            salt = secrets.token_hex(16)
        write_json(place.config, {"max_seconds": max_seconds, "grace": grace, "salt": salt})
        copy = place.root / SCRIPT_NAME
        if not (copy.exists() and os.path.samefile(copy, __file__)):
            write_whole(copy, Path(__file__).read_bytes())


def require_reservation(place: Place, number: str) -> None:
    """Check that a number belongs to a reservation made here.

    Raises:
        RefusedError: It does not.
    """
    load_config(place)
    if not NUMBER_PATTERN.fullmatch(number) or not place.results(number).is_dir():
        raise RefusedError("no reservation has this number; use the one that `submit` printed.")


def await_result(place: Place, number: str, limit: float | None) -> Result | None:
    """Wait for a reservation to end.

    Args:
        place: Folder of the competition.
        number: Reservation number.
        limit: Seconds to wait at most, or ``None`` for no limit.

    Returns:
        The result, or ``None`` when the limit passed first.
    """
    deadline = math.inf if limit is None else time.monotonic() + limit
    while True:
        is_served = is_locked(place.alive / number)
        # Read after the lock was seen: a runner stores the result before letting go.
        result = read_result(place, number)
        if result is not None:
            return result
        if not is_served:
            return Result(LOST, seconds=None)
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        time.sleep(min(left, poll_seconds()))


def cancel(place: Place, number: str) -> Result | None:
    """Withdraw a waiting reservation or stop a running one, and wait for its end.

    Returns:
        The result, which is an earlier one if the reservation had ended before, or
        ``None`` when the command could not be stopped in time.
    """
    if is_locked(place.alive / number) and read_result(place, number) is None:
        (place.cancel / number).touch()
    # The runner may be clearing leftovers first, which takes as long as stopping.
    stopping = load_config(place).grace + KILL_SETTLE_SECONDS
    return await_result(place, number, 2 * stopping + 10)


def summarize(place: Place) -> dict[str, object]:
    """Return what ``status`` prints, which names no reservation, command or worktree."""
    remaining = None
    waiting = 0
    for reservation in live_reservations(place):
        seconds = Trace(place, reservation.number).remaining_seconds()
        if seconds is None:
            waiting += 1
        else:
            remaining = round(seconds, 1)
    return {
        "running": remaining is not None,
        "remaining_seconds": remaining,
        "waiting": waiting,
    }


def announce(number: str) -> None:
    """Tell the caller of ``run`` the number, in case the call is cut off."""
    print(f"exclusive: reservation {number}", file=sys.stderr, flush=True)


def print_result(place: Place, number: str, result: Result) -> None:
    """Print a result with the path of the output, which the stored one leaves out."""
    shown = {"id": number, **dataclasses.asdict(result), "output": str(place.output(number))}
    print(json.dumps(shown, ensure_ascii=False), flush=True)


def report(place: Place, number: str, limit: float | None) -> int:
    """Wait for a reservation, print its result and return the matching exit code."""
    result = await_result(place, number, limit)
    if result is None:
        return EXIT_NOT_FINISHED
    print_result(place, number, result)
    if result.state == FINISHED:
        return EXIT_OK if result.exit_code == 0 else EXIT_COMMAND_FAILED
    return {TIMED_OUT: EXIT_TIMED_OUT, CANCELLED: EXIT_CANCELLED}.get(result.state, EXIT_LOST)


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #


def _seconds(text: str) -> float:
    """Parse a finite number of seconds that is not negative."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError("give a number of seconds, zero or more")
    return value


def _positive_seconds(text: str) -> float:
    """Parse a finite number of seconds above zero."""
    value = _seconds(text)
    if value == 0:
        raise argparse.ArgumentTypeError("give a number of seconds above zero")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser, which never sees what follows ``--``."""
    parser = argparse.ArgumentParser(
        prog=SCRIPT_NAME,
        description="Run commands from several agents one at a time on one machine.",
        epilog=EXIT_CODE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Folder of the queue. Defaults to the folder this script is in.",
    )
    commands = parser.add_subparsers(dest="name", metavar="COMMAND", required=True)

    init = commands.add_parser("init", help="prepare the folder and copy this script into it")
    init.add_argument("--max-seconds", type=_positive_seconds, required=True, metavar="N")
    init.add_argument("--grace", type=_seconds, default=DEFAULT_GRACE_SECONDS, metavar="S")

    reserve = commands.add_parser("submit", help="reserve `-- COMMAND...` and print its number")
    run = commands.add_parser("run", help="reserve `-- COMMAND...` and wait for its result")
    for subparser in (reserve, run):
        subparser.usage = (
            f"%(prog)s --seconds N{' [--foreground]' * (subparser is run)} -- COMMAND..."
        )
        subparser.add_argument(
            "--seconds", type=_positive_seconds, required=True, metavar="N", help="time limit"
        )
    run.add_argument(
        "--foreground",
        action="store_true",
        help="run from this process, where background processes are not allowed",
    )

    wait = commands.add_parser("wait", help="wait for a reservation and print its result")
    wait.add_argument("number", metavar="ID")
    wait.add_argument("--for", dest="limit", type=_seconds, metavar="S", help="wait at most S")

    commands.add_parser("status", help="show whether something runs and how many wait")
    stop = commands.add_parser("cancel", help="withdraw or stop a reservation")
    stop.add_argument("number", metavar="ID")
    commands.add_parser(RUNNER_COMMAND)
    return parser


def dispatch(args: argparse.Namespace, command: Sequence[str]) -> int:
    """Carry out one parsed command line and return the exit code."""
    place = Place(Path(os.path.abspath(args.dir)))
    if args.name == RUNNER_COMMAND:
        return serve(place)
    if args.name == "init":
        initialize(place, args.max_seconds, args.grace)
        print("Ready. Reserve with: submit --seconds N -- COMMAND...")
        return EXIT_OK
    if args.name == "submit":
        print(submit(place, args.seconds, command), flush=True)
        return EXIT_OK
    if args.name == "run":
        if args.foreground:
            number = run_in_foreground(place, args.seconds, command)
        else:
            number = submit(place, args.seconds, command)
            announce(number)
        return report(place, number, None)
    if args.name == "status":
        load_config(place)
        print(json.dumps(summarize(place)), flush=True)
        return EXIT_OK

    require_reservation(place, args.number)
    if args.name == "wait":
        return report(place, args.number, args.limit)
    result = cancel(place, args.number)
    if result is None:
        print(
            "exclusive: the command has not stopped yet; call `wait` to see when it does.",
            file=sys.stderr,
        )
        return EXIT_NOT_FINISHED
    print_result(place, args.number, result)
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point.

    Args:
        argv: Command-line arguments, defaulting to ``sys.argv[1:]``.

    Returns:
        One of the ``EXIT_*`` codes.
    """
    for stream in (sys.stdout, sys.stderr):
        # What cannot be encoded comes out as an escape that JSON understands as well.
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    arguments = list(sys.argv[1:] if argv is None else argv)
    split = arguments.index("--") if "--" in arguments else len(arguments)
    command = arguments[split + 1 :]
    parser = build_parser()
    args = parser.parse_args(arguments[:split])
    if args.name in ("submit", "run"):
        if not command:
            parser.error(f"put the command after `--`: {args.name} --seconds N -- COMMAND...")
    elif command:
        parser.error(f"{args.name} takes no command after `--`")

    try:
        return dispatch(args, command)
    except RefusedError as error:
        print(f"exclusive: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except OSError as error:
        print(
            f"exclusive: the folder of the queue cannot be used ({describe(error)}); "
            "check that it exists and that you may write to it.",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    except KeyboardInterrupt:
        print("exclusive: interrupted; a reservation made earlier goes on.", file=sys.stderr)
        return EXIT_NOT_FINISHED


if __name__ == "__main__":
    raise SystemExit(main())
