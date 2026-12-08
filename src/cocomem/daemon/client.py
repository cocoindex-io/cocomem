"""Reach the daemon: connect, handshake, start it when needed, stop it, restart it.

Every request opens a new connection: handshake, one request, the response, close.
:func:`connect_and_handshake` is the only way in, and it holds the start logic, so every
request starts or replaces the daemon when that is needed.

This module is on the read path. It must not import ``cocoindex`` or ``cocomem.pipeline``.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from multiprocessing.connection import Client, Connection
from pathlib import Path
from typing import NamedTuple

import msgspec

from cocomem import __version__
from cocomem.daemon import files, protocol
from cocomem.paths import ENV_DIR, FILE_MODE, Paths, get_paths, write_private
from cocomem.settings import Settings, SettingsError, is_supervised, load_settings
from cocomem.settings import settings_mtime_us as _settings_mtime_us

ENV_NO_DAEMON = "COCOMEM_NO_DAEMON"
# Set only by tests: a JSON list that replaces the command that starts the daemon.
ENV_TEST_DAEMON_CMD = "COCOMEM_TEST_DAEMON_CMD"

START_TIMEOUT_S = 15.0  # for a daemon this client started to answer
SUPERVISED_TIMEOUT_S = 30.0  # for a supervisor to start one
HANDSHAKE_TIMEOUT_S = 10.0
REQUEST_TIMEOUT_S = 30.0
STOP_GRACE_S = 5.0  # after Stop, before SIGTERM
TERM_GRACE_S = 2.0  # after SIGTERM, before SIGKILL
MAX_CRASHES = 3  # in a row, in one client process

_STOP_REPLY_S = 1.0
_POLL_S = 0.02
_MAX_RESTARTS = 3
_MAX_RESPAWNS = 3
_LOG_TAIL_BYTES = 4000


class DaemonError(RuntimeError):
    """The daemon could not be reached, or it did not do what was asked."""


class DaemonVersionError(DaemonError):
    """The daemon is of another version, and this process may not replace it.

    A first contact with such a daemon replaces it. This is raised when the process had
    already reached a daemon of its own version: cocomem was upgraded while it ran.
    """

    def __init__(self, daemon_version: str | None) -> None:
        self.daemon_version = daemon_version
        super().__init__(
            f"The cocomem daemon is version {daemon_version or 'unknown'} and this program "
            f"is version {__version__}. cocomem was changed while this program was running; "
            "start it again."
        )


class DaemonStartError(DaemonError):
    """The daemon did not start. ``log`` is the end of ``daemon.log``, when there is one."""

    def __init__(self, message: str, log: str | None = None) -> None:
        self.log = log
        super().__init__(f"{message}\n\nEnd of the daemon log:\n{log}" if log else message)


class DaemonCrashLoopError(DaemonError):
    """The daemon failed several times in a row. This process does not start it again."""


class DaemonConnection:
    """An open connection after the handshake. Send one request on it, then close it."""

    def __init__(self, conn: Connection, handshake: protocol.HandshakeOk) -> None:
        self.conn = conn
        self.handshake = handshake

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> DaemonConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


@dataclass(frozen=True)
class Readiness:
    """What :func:`ensure_ready` found. A read command runs whatever this says."""

    reached: bool
    phase: str | None = None  # None when the daemon was not reached
    # To show, whether the daemon was reached or not. With the ``failed`` phase, one of
    # them says why the daemon indexes nothing more.
    warnings: list[str] = field(default_factory=list)
    error: str | None = None  # why the daemon was not reached, in one line
    status: protocol.StatusOk | None = None

    @property
    def live(self) -> bool:
        return bool(self.phase == protocol.PHASE_LIVE)


def daemon_command() -> list[str]:
    """The command that starts the daemon."""
    override = os.environ.get(ENV_TEST_DAEMON_CMD)
    if override:
        return [str(part) for part in json.loads(override)]
    return [sys.executable, "-m", "cocomem", "run-daemon"]


# --- state of this client process ----------------------------------------------------------


@dataclass
class _ClientState:
    lock: threading.RLock = field(default_factory=threading.RLock)
    reached_instance: str | None = None  # the daemon this process last reached
    version_matched: bool = False  # this process has reached a daemon of its own version
    crash_streak: int = 0
    warnings: list[str] = field(default_factory=list)  # not yet taken by the caller
    surfaced: set[str] = field(default_factory=set)  # daemon warnings already passed on
    children: list[subprocess.Popen[bytes]] = field(default_factory=list)
    client_lock_fd: int | None = None
    client_lock_depth: int = 0


_states: dict[Path, _ClientState] = {}
_states_guard = threading.Lock()


def _state_for(paths: Paths) -> _ClientState:
    with _states_guard:
        return _states.setdefault(paths.home, _ClientState())


def take_warnings(paths: Paths | None = None) -> list[str]:
    """Warnings collected since the last call: a crashed daemon, settings that are not valid."""
    state = _state_for(paths or get_paths())
    with state.lock:
        taken, state.warnings = state.warnings, []
    return taken


def _reap(state: _ClientState) -> None:
    """Collect daemons this process started that have exited, so none stays a zombie."""
    state.children = [child for child in state.children if child.poll() is None]


# --- files that tell whether a daemon is alive ---------------------------------------------


class _PidEntry(NamedTuple):
    pid: int
    instance_id: str


def _read_pid_file(paths: Paths) -> _PidEntry | None:
    try:
        pid_text, instance_id = paths.daemon_pid.read_text(encoding="utf-8").split()
        return _PidEntry(int(pid_text), instance_id)
    except (OSError, ValueError):
        return None


def _daemon_lock_is_free(paths: Paths) -> bool:
    """True when no daemon is alive.

    A daemon holds ``daemon.lock`` for its whole life and the kernel releases it when the
    process ends, however it ends. ``os.kill(pid, 0)`` is no test: it succeeds for a zombie.
    """
    try:
        fd = os.open(paths.daemon_lock, os.O_RDWR)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    finally:
        os.close(fd)


def _instance_gone(paths: Paths, instance_id: str) -> bool:
    entry = _read_pid_file(paths)
    if entry is None or entry.instance_id != instance_id:
        return True
    return _daemon_lock_is_free(paths)


def _log_tail(paths: Paths) -> str | None:
    try:
        with open(paths.daemon_log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(f.tell() - _LOG_TAIL_BYTES, 0))
            text = f.read().decode("utf-8", errors="replace").strip()
    except OSError:
        return None
    return text or None


def _supervised(paths: Paths) -> bool:
    settings: Settings | None
    try:
        settings = load_settings(paths)
    except SettingsError:
        settings = None
    return bool(is_supervised(settings))


# --- one connection ------------------------------------------------------------------------


class _Reached(NamedTuple):
    conn: Connection
    handshake: protocol.HandshakeOk


class _Garbled:
    """Something answered, but not with a handshake this version can read."""


_GARBLED = _Garbled()
_VERSION = "version"
_SETTINGS = "settings"


def _try_connect(paths: Paths, timeout_s: float | None = None) -> _Reached | _Garbled | None:
    """Connect and handshake once. None when nothing answers. Never starts a daemon.

    Raises :class:`DaemonError` when something takes the connection and does not answer
    within ``timeout_s`` (``HANDSHAKE_TIMEOUT_S`` when None): a daemon that hangs is not
    one that is gone, and no other can be started beside it.
    """
    if timeout_s is None:
        timeout_s = HANDSHAKE_TIMEOUT_S
    try:
        conn = Client(str(paths.daemon_socket), family="AF_UNIX")
    except OSError:
        return None
    try:
        conn.send_bytes(protocol.encode(protocol.Handshake(version=__version__)))
        if not conn.poll(timeout_s):
            conn.close()
            raise DaemonError(
                f"The cocomem daemon does not answer. See {paths.daemon_log}, "
                "or run: cocomem daemon restart"
            )
        data = conn.recv_bytes()
    except (EOFError, OSError):
        conn.close()
        return None
    try:
        reply = protocol.decode_response(data)
    except msgspec.DecodeError:
        conn.close()
        return _GARBLED
    if not isinstance(reply, protocol.HandshakeOk):
        conn.close()
        return _GARBLED
    return _Reached(conn, reply)


def _problem(handshake: protocol.HandshakeOk, paths: Paths) -> str | None:
    """Why the daemon that answered must be replaced, or None."""
    if handshake.version != __version__:
        return _VERSION
    # The daemon read settings.yml once, at start. Any other mtime now, also a file that
    # was deleted or created since, means it runs with settings that are no longer current.
    if handshake.settings_mtime_us != _settings_mtime_us(paths):
        return _SETTINGS
    return None


def connect_and_handshake(paths: Paths | None = None) -> DaemonConnection:
    """Open a connection to a daemon that is fit to serve this process.

    Starts the daemon when none answers, and replaces one of another version or with
    settings that are no longer current. Under a supervisor it never starts one; it stops
    the old one when needed and waits.
    """
    paths = paths or get_paths()
    paths.ensure()
    state = _state_for(paths)
    with state.lock:
        _reap(state)
        outcome = _try_connect(paths)
        direct = True  # the daemon answered without any action of this call
        restarts = 0
        while True:
            if isinstance(outcome, _Reached):
                problem = _problem(outcome.handshake, paths)
                if problem is None:
                    return _accept(state, outcome, direct)
                outcome.conn.close()
                if problem == _VERSION and (state.version_matched or restarts):
                    raise DaemonVersionError(outcome.handshake.version)
                if restarts >= _MAX_RESTARTS:
                    raise DaemonError(
                        f"{paths.settings} keeps changing; the daemon could not be "
                        "restarted with the current settings."
                    )
            elif isinstance(outcome, _Garbled):
                if state.version_matched or restarts:
                    raise DaemonVersionError(None)
            else:
                _note_vanished(paths, state)
                outcome = _start_or_wait(paths, state)
                direct = False
                continue
            restarts += 1
            direct = False
            outcome = _restart(paths, state)


def _accept(state: _ClientState, reached: _Reached, direct: bool) -> DaemonConnection:
    if direct:
        state.crash_streak = 0
    state.reached_instance = reached.handshake.instance_id
    state.version_matched = True
    for warning in reached.handshake.warnings:
        if warning not in state.surfaced:
            state.surfaced.add(warning)
            state.warnings.append(warning)
    return DaemonConnection(reached.conn, reached.handshake)


def _note_vanished(paths: Paths, state: _ClientState) -> None:
    """Nothing answers. If this process reached a daemon before, decide whether it crashed."""
    instance_id, state.reached_instance = state.reached_instance, None
    if instance_id is None:
        return
    if instance_id in files.read_exits(paths):
        # It stopped on purpose: a stop request, a signal, or the idle stop. Other daemons
        # may have come and gone since this process reached it, so the last exit alone
        # would not tell.
        return
    state.crash_streak += 1
    if state.crash_streak >= MAX_CRASHES:
        raise DaemonCrashLoopError(
            f"The cocomem daemon stopped unexpectedly {state.crash_streak} times in a row. "
            f"It is not started again. See {paths.daemon_log}, or run: cocomem doctor"
        )
    state.warnings.append(
        f"The cocomem daemon stopped unexpectedly and is being restarted. See {paths.daemon_log}"
    )


@contextlib.contextmanager
def _client_lock(paths: Paths, state: _ClientState) -> Iterator[None]:
    """The lock that makes a restart one sequence, so two clients do not both restart."""
    with state.lock:
        if state.client_lock_depth == 0:
            fd = os.open(paths.client_lock, os.O_RDWR | os.O_CREAT, FILE_MODE)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except BaseException:
                os.close(fd)
                raise
            state.client_lock_fd = fd
        state.client_lock_depth += 1
        try:
            yield
        finally:
            state.client_lock_depth -= 1
            if state.client_lock_depth == 0 and state.client_lock_fd is not None:
                os.close(state.client_lock_fd)  # closing releases the lock
                state.client_lock_fd = None


def _restart(paths: Paths, state: _ClientState) -> _Reached | _Garbled:
    """Replace a daemon that is not fit to serve. One sequence under the client lock."""
    with _client_lock(paths, state):
        # Another client may have replaced it while this one waited for the lock.
        current = _try_connect(paths)
        if isinstance(current, _Reached):
            if _problem(current.handshake, paths) is None:
                return current
            current.conn.close()
            _stop_instance(paths, state, current.handshake.instance_id)
        elif isinstance(current, _Garbled):
            entry = _read_pid_file(paths)
            if entry is not None:
                _stop_instance(paths, state, entry.instance_id)
        return _start_or_wait(paths, state)


# --- starting ------------------------------------------------------------------------------


def _spawn(paths: Paths, state: _ClientState) -> subprocess.Popen[bytes]:
    paths.ensure()
    command = daemon_command()
    log_fd = os.open(paths.daemon_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
    try:
        child = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_fd,
            stderr=log_fd,
            start_new_session=True,
            # Not the caller's directory: the daemon outlives it, and Python would look
            # there for modules.
            cwd=str(paths.home),
            # The daemon must serve this state directory, whatever the variable holds here.
            env={**os.environ, ENV_DIR: str(paths.home)},
        )
    except OSError as e:
        raise DaemonStartError(f"The cocomem daemon could not be started ({e}).") from e
    finally:
        os.close(log_fd)
    state.children.append(child)
    return child


def _start_or_wait(paths: Paths, state: _ClientState) -> _Reached | _Garbled:
    if _supervised(paths):
        # The supervisor starts it. Two daemons can never run, but a client that also
        # started one would only race the service.
        return _await_daemon(paths, state, None, SUPERVISED_TIMEOUT_S)
    if state.crash_streak >= MAX_CRASHES:
        raise DaemonCrashLoopError(
            f"The cocomem daemon failed {state.crash_streak} times in a row. "
            f"It is not started again. See {paths.daemon_log}, or run: cocomem doctor"
        )
    child = _spawn(paths, state)
    try:
        return _await_daemon(paths, state, child, START_TIMEOUT_S)
    except DaemonStartError as e:
        state.crash_streak += 1
        if state.crash_streak >= MAX_CRASHES:
            raise DaemonCrashLoopError(
                f"The cocomem daemon failed to start {state.crash_streak} times in a row. "
                f"It is not started again. See {paths.daemon_log}, or run: cocomem doctor\n\n{e}"
            ) from e
        raise


def _await_daemon(
    paths: Paths,
    state: _ClientState,
    child: subprocess.Popen[bytes] | None,
    timeout_s: float,
) -> _Reached | _Garbled:
    """Poll until a daemon answers. ``child`` is the daemon this client started, if any."""
    deadline = time.monotonic() + timeout_s
    respawns = 0
    while True:
        remaining = deadline - time.monotonic()
        outcome = _try_connect(paths, min(HANDSHAKE_TIMEOUT_S, max(remaining, 0.5)))
        if outcome is not None:
            return outcome
        if child is not None:
            code = child.poll()
            if code is not None and code != 0:
                raise DaemonStartError(
                    f"The cocomem daemon exited with status {code} before it was ready.",
                    _log_tail(paths),
                )
            if code == 0 and respawns < _MAX_RESPAWNS and _daemon_lock_is_free(paths):
                # Status 0 means another daemon held the lock. That one is gone now and
                # nothing answers: it was a daemon on its way out. Start again.
                child = _spawn(paths, state)
                respawns += 1
        if remaining <= 0:
            if child is None:
                from cocomem.daemon.service import service_hint

                raise DaemonStartError(
                    f"The cocomem daemon is not running, and it is set to run under a "
                    f"supervisor, so it was not started here. It did not come up in "
                    f"{timeout_s:.0f} s. {service_hint()}",
                    _log_tail(paths),
                )
            if not _daemon_lock_is_free(paths):
                raise DaemonStartError(
                    f"A cocomem daemon is running but does not answer at "
                    f"{paths.daemon_socket}. Run: cocomem daemon restart",
                    _log_tail(paths),
                )
            raise DaemonStartError(
                f"The cocomem daemon did not answer within {timeout_s:.0f} s of its start.",
                _log_tail(paths),
            )
        time.sleep(_POLL_S)


# --- stopping ------------------------------------------------------------------------------


def _send_signal(pid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, sig)


def _signal_instance(paths: Paths, instance_id: str, sig: signal.Signals) -> bool:
    """Signal an instance, by the pid file as it is now. False when it is not that instance.

    The pid file is read again at this moment: a replacement daemon may have written its
    own since the stop began, and it must not be signalled.
    """
    entry = _read_pid_file(paths)
    if entry is None or entry.instance_id != instance_id:
        return False
    if entry.pid <= 1 or entry.pid == os.getpid() or _daemon_lock_is_free(paths):
        return False
    _send_signal(entry.pid, sig)
    return True


def _wait_gone(paths: Paths, state: _ClientState, instance_id: str, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        _reap(state)
        if _instance_gone(paths, instance_id):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_S)


def _stop_instance(paths: Paths, state: _ClientState, instance_id: str) -> None:
    """Stop one known daemon instance, and never another. Removes no file."""
    if state.reached_instance == instance_id:
        state.reached_instance = None  # so its absence is not taken for a crash
    started = time.monotonic()
    try:
        outcome = _try_connect(paths, STOP_GRACE_S)
    except DaemonError:
        outcome = None  # alive but silent: the signals below deal with it
    if isinstance(outcome, _Reached):
        try:
            # Sent whatever instance answered: a replacement refuses it and keeps running.
            outcome.conn.send_bytes(protocol.encode(protocol.Stop(instance_id=instance_id)))
            if outcome.conn.poll(_STOP_REPLY_S):
                reply = protocol.decode_response(outcome.conn.recv_bytes())
                if isinstance(reply, protocol.WrongInstance):
                    return  # the instance to stop is already gone
        except (EOFError, OSError, msgspec.DecodeError):
            pass
        finally:
            outcome.conn.close()

    if _wait_gone(paths, state, instance_id, STOP_GRACE_S - (time.monotonic() - started)):
        return
    _signal_instance(paths, instance_id, signal.SIGTERM)
    if _wait_gone(paths, state, instance_id, TERM_GRACE_S):
        return
    _signal_instance(paths, instance_id, signal.SIGKILL)
    _wait_gone(paths, state, instance_id, TERM_GRACE_S)


def _running_instance(paths: Paths, wait_s: float = 2.0) -> str | None:
    """The daemon instance that is alive now, or None when none is.

    A daemon that holds the lock but does not answer yet is starting: wait a moment for it
    to show itself, so that a stop does not miss it.
    """
    deadline = time.monotonic() + wait_s
    while True:
        silent = False
        try:
            outcome = _try_connect(paths, STOP_GRACE_S)
        except DaemonError:
            outcome, silent = None, True  # connected, but no answer: it hangs
        if isinstance(outcome, _Reached):
            outcome.conn.close()
            return str(outcome.handshake.instance_id)
        if outcome is None and not silent and _daemon_lock_is_free(paths):
            return None  # the files of a dead daemon may be left; nothing runs
        if silent or outcome is not None or time.monotonic() >= deadline:
            entry = _read_pid_file(paths)
            return entry.instance_id if entry is not None else None
        time.sleep(_POLL_S)


def stop_daemon(instance: str | None = None, paths: Paths | None = None) -> None:
    """Stop the daemon instance with this id; with None, whichever daemon runs.

    Returns when that instance is gone, at once when it already is. With an id, another
    instance is never stopped or signalled. No daemon file is removed.
    """
    paths = paths or get_paths()
    if instance is None:
        stop_running_daemon(paths)
        return
    state = _state_for(paths)
    with state.lock:
        _stop_instance(paths, state, instance)


def stop_running_daemon(paths: Paths | None = None) -> bool:
    """Stop whichever daemon runs. False when none was running."""
    paths = paths or get_paths()
    state = _state_for(paths)
    stopped = False
    with state.lock:
        for _ in range(3):  # a daemon may be starting while another is stopped
            running = _running_instance(paths)
            if running is None:
                break
            _stop_instance(paths, state, running)
            stopped = True
            if _daemon_lock_is_free(paths):
                break
    return stopped


def restart_daemon(paths: Paths | None = None) -> protocol.HandshakeOk:
    """Stop the daemon that runs, then start one or wait for the supervisor to do it."""
    paths = paths or get_paths()
    paths.ensure()
    state = _state_for(paths)
    with _client_lock(paths, state):
        instance = _running_instance(paths)
        if instance is not None:
            _stop_instance(paths, state, instance)
        state.crash_streak = 0  # the user asked for it
        with connect_and_handshake(paths) as connection:
            return connection.handshake


def request_rebuild(paths: Paths | None = None, timeout_s: float = 120.0) -> protocol.HandshakeOk:
    """Make the daemon build both derived stores again. For ``cocomem reindex``.

    Returns when a daemon answers with a new ``store_id``. The scan may still be running.
    """
    paths = paths or get_paths()
    paths.ensure()
    state = _state_for(paths)
    deadline = time.monotonic() + timeout_s
    with _client_lock(paths, state):
        try:
            outcome = _try_connect(paths)
        except DaemonError:
            outcome = None
        reported = ""
        if isinstance(outcome, _Reached):
            outcome.conn.close()
            instance: str | None = outcome.handshake.instance_id
            reported = outcome.handshake.store_id
        else:
            entry = _read_pid_file(paths)
            instance = entry.instance_id if entry is not None else None
        # A daemon that still checks its store reports no id yet; the file has it.
        old_store_id = reported or files.read_store_id(paths.store_db)
        # Written before the stop, so a daemon that a supervisor starts at once sees it.
        write_private(paths.rebuild_marker, "requested by reindex\n")
        if instance is not None:
            _stop_instance(paths, state, instance)
        stale_stops = 0
        while True:
            with connect_and_handshake(paths) as connection:
                handshake = connection.handshake
            if handshake.store_id and handshake.store_id != old_store_id:
                return handshake
            # No id yet: this daemon checks or rebuilds the store now. Wait for it.
            if handshake.store_id and paths.rebuild_marker.exists() and stale_stops < 2:
                # This daemon checked the store before the marker was written.
                stale_stops += 1
                _stop_instance(paths, state, handshake.instance_id)
                continue
            if time.monotonic() >= deadline:
                raise DaemonError(
                    f"The daemon did not rebuild the index within {timeout_s:.0f} s. "
                    f"See {paths.daemon_log}"
                )
            time.sleep(0.2)


# --- requests ------------------------------------------------------------------------------


def request(
    message: protocol.Request,
    paths: Paths | None = None,
    *,
    timeout_s: float = REQUEST_TIMEOUT_S,
) -> protocol.Response:
    """Send one request to the daemon, starting it when needed, and return the response."""
    paths = paths or get_paths()
    connection = connect_and_handshake(paths)
    try:
        connection.conn.send_bytes(protocol.encode(message))
        if not connection.conn.poll(timeout_s):
            raise DaemonError(f"The cocomem daemon did not answer within {timeout_s:.0f} s.")
        data = connection.conn.recv_bytes()
    except (EOFError, OSError) as e:
        raise DaemonError(
            f"The connection to the cocomem daemon was lost. See {paths.daemon_log}"
        ) from e
    finally:
        connection.close()
    try:
        reply = protocol.decode_response(data)
    except msgspec.DecodeError as e:
        raise DaemonError(f"The cocomem daemon sent a response that cannot be read: {e}") from e
    if isinstance(reply, protocol.Error):
        raise DaemonError(f"The cocomem daemon reported an error: {reply.message}")
    return reply


def status(paths: Paths | None = None) -> protocol.StatusOk:
    reply = request(protocol.Status(), paths)
    if not isinstance(reply, protocol.StatusOk):
        raise DaemonError(f"unexpected response to Status: {type(reply).__name__}")
    return reply


def probe(paths: Paths | None = None) -> protocol.HandshakeOk | None:
    """The handshake of the daemon that runs now, or None. Starts and replaces nothing."""
    try:
        outcome = _try_connect(paths or get_paths())
    except DaemonError:
        return None
    if not isinstance(outcome, _Reached):
        return None
    outcome.conn.close()
    return outcome.handshake


def send_heartbeat(paths: Paths | None = None) -> bool:
    """Tell a running daemon that a client is still there. Never starts a daemon."""
    paths = paths or get_paths()
    try:
        outcome = _try_connect(paths)
    except DaemonError:
        return False
    if not isinstance(outcome, _Reached):
        return False
    try:
        if _problem(outcome.handshake, paths) is not None:
            return False  # the next real request replaces it
        outcome.conn.send_bytes(protocol.encode(protocol.Heartbeat()))
        if not outcome.conn.poll(HANDSHAKE_TIMEOUT_S):
            return False
        return isinstance(protocol.decode_response(outcome.conn.recv_bytes()), protocol.Ok)
    except (EOFError, OSError, msgspec.DecodeError):
        return False
    finally:
        outcome.conn.close()


def ensure_ready(paths: Paths | None = None, *, timeout_s: float = 10.0) -> Readiness:
    """Before a read command: make sure the daemon runs, and wait for its first scan.

    Never raises because of the daemon. When the daemon cannot be reached, the result says
    so (``reached`` is false, ``error`` says why) and the command reads the store as it is.
    ``COCOMEM_NO_DAEMON=1`` skips the daemon: nothing is started and nothing is reported.
    """
    if os.environ.get(ENV_NO_DAEMON) == "1":
        return Readiness(reached=False)
    try:
        paths = paths or get_paths()
        reply = request(protocol.WaitReady(timeout_s=timeout_s), paths, timeout_s=timeout_s + 10.0)
        if not isinstance(reply, protocol.StatusOk):
            raise DaemonError(f"unexpected response to WaitReady: {type(reply).__name__}")
    except Exception as e:
        error = str(e).split("\n", 1)[0] or type(e).__name__
        warnings = take_warnings(paths) if paths is not None else []
        return Readiness(reached=False, warnings=warnings, error=error)
    warnings = take_warnings(paths)
    if reply.phase == protocol.PHASE_FAILED:
        reason = reply.errors[0] if reply.errors else "no reason given"
        warnings.append(
            f"The cocomem daemon stopped indexing, so results may be out of date: {reason}. "
            f"See {paths.daemon_log}, or run: cocomem daemon restart"
        )
    return Readiness(reached=True, phase=reply.phase, warnings=warnings, status=reply)
