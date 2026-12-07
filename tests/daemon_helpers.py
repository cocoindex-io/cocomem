"""Helpers for tests that start a real daemon process.

Every daemon that a test starts runs this command line, which ends with the test's own
``COCOMEM_DIR``. So the daemons of one test can be counted, and killed in teardown, by
their command line.

Most tests run the daemon with :class:`FakePipeline` in place of the CocoIndex app. The
daemon process imports this module for it, through ``COCOMEM_TEST_PIPELINE``.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from cocomem.daemon import client, protocol, server
from cocomem.paths import Paths
from cocomem.settings import (
    DaemonSettings,
    Settings,
    Source,
    SourceSpec,
    save_settings,
)

TESTS_DIR = Path(__file__).resolve().parent
DAEMON_CODE = "from cocomem.daemon.server import run_daemon; run_daemon()"

# Read by FakePipeline, in the daemon process.
ENV_SCAN_S = "COCOMEM_TEST_SCAN_S"  # how long the first scan takes
ENV_FACTORY_S = "COCOMEM_TEST_FACTORY_S"  # how long creating the pipeline takes
ENV_CRASH_AFTER_S = "COCOMEM_TEST_CRASH_AFTER_S"  # die this long after the pipeline started
ENV_STOP_HANGS = "COCOMEM_TEST_STOP_HANGS"  # stop() never returns

# Written by FakePipeline.stop(): whether the rebuild marker was there at that moment.
STOP_RECORD = "test_stop_record"
MARKER_PRESENT = "marker present"
MARKER_ABSENT = "marker absent"


# --- the pipeline the test daemons run -----------------------------------------------------


class FakePipeline:
    """Stands in for ``cocomem.pipeline.Pipeline``: a first scan that only takes time."""

    def __init__(self, paths: Paths, settings: Settings) -> None:
        self._paths = paths
        self._sources = settings.enabled_specs()
        self._scan_s = float(os.environ.get(ENV_SCAN_S, "0.05"))
        self._ready = asyncio.Event()
        self._tasks: list[asyncio.Future[None]] = []

    @property
    def sources(self) -> tuple[SourceSpec, ...]:
        return self._sources

    @property
    def phase(self) -> str:
        return protocol.PHASE_LIVE if self._ready.is_set() else protocol.PHASE_SCANNING

    async def start(self) -> None:
        print("fake pipeline: printed to stdout", flush=True)
        self._tasks.append(asyncio.ensure_future(self._scan()))
        crash_after = os.environ.get(ENV_CRASH_AFTER_S)
        if crash_after:
            self._tasks.append(asyncio.ensure_future(self._crash(float(crash_after))))

    async def _scan(self) -> None:
        await asyncio.sleep(self._scan_s)
        self._ready.set()

    async def _crash(self, delay_s: float) -> None:
        await asyncio.sleep(delay_s)
        os._exit(1)

    async def wait_ready(self, timeout_s: float) -> bool:
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=timeout_s)
            return True
        except TimeoutError:
            return False

    async def stop(self) -> None:
        seen = MARKER_PRESENT if self._paths.rebuild_marker.exists() else MARKER_ABSENT
        (self._paths.home / STOP_RECORD).write_text(seen)
        for task in self._tasks:
            task.cancel()
        if os.environ.get(ENV_STOP_HANGS):
            await asyncio.sleep(3600)

    def recent_errors(self) -> list[str]:
        return []

    def source_errors(self) -> dict[str, str]:
        return {
            s.name: f"{s.root} is not a directory"
            for s in self._sources
            if not Path(s.root).is_dir()
        }

    def stats(self) -> dict[str, Any]:
        return {"fake": True}


def fake_pipeline(paths: Paths, settings: Settings) -> FakePipeline:
    time.sleep(float(os.environ.get(ENV_FACTORY_S, "0")))
    return FakePipeline(paths, settings)


# --- settings ------------------------------------------------------------------------------


def write_settings(
    paths: Paths,
    *,
    disabled: tuple[str, ...] = (),
    idle_timeout_s: float = 180 * 60,
    supervised: bool = False,
) -> dict[str, Path]:
    """Write settings.yml with two sources, ``alpha`` and ``beta``. Returns their roots."""
    roots = {name: paths.home.parent / "sources" / name for name in ("alpha", "beta")}
    for root in roots.values():
        root.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        sources=[
            Source(name=name, agent="claude-code", root=str(root), enabled=name not in disabled)
            for name, root in roots.items()
        ],
        daemon=DaemonSettings(idle_timeout_minutes=idle_timeout_s / 60, supervised=supervised),
    )
    before = paths.settings.stat().st_mtime_ns if paths.settings.exists() else None
    save_settings(paths, settings)
    # A daemon tells a change by the file's mtime, to the microsecond.
    while paths.settings.stat().st_mtime_ns // 1000 == (before or 0) // 1000:
        time.sleep(0.001)
        os.utime(paths.settings)
    return roots


# --- processes -----------------------------------------------------------------------------


def daemon_command_for(paths: Paths) -> list[str]:
    return [sys.executable, "-c", DAEMON_CODE, str(paths.home)]


def wait_until(condition: Callable[[], object], timeout_s: float, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(f"not true after {timeout_s} s: {what}")
        time.sleep(0.02)


def process_gone(pid: int) -> bool:
    """True when the process has ended. A zombie has ended; ``os.kill(pid, 0)`` cannot tell."""
    result = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    state = result.stdout.strip()
    return state == "" or state.startswith("Z")


def daemon_pids(paths: Paths) -> list[int]:
    """The daemon processes of this test that are running."""
    pattern = re.escape(f"run_daemon() {paths.home}") + "$"
    result = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True, check=False)
    return sorted(int(pid) for pid in result.stdout.split() if not process_gone(int(pid)))


def daemon_starts(paths: Paths) -> int:
    """How many daemons took the lock and started, by the log."""
    try:
        return paths.daemon_log.read_text(errors="replace").count(" starting: pid=")
    except FileNotFoundError:
        return 0


def lock_is_free(paths: Paths) -> bool:
    return client._daemon_lock_is_free(paths)


def read_pid_file(paths: Paths) -> tuple[int, str] | None:
    try:
        pid, instance_id = paths.daemon_pid.read_text().split()
    except (OSError, ValueError):
        return None
    return int(pid), instance_id


_direct: list[subprocess.Popen[bytes]] = []


def spawn_daemon(paths: Paths, **env: str) -> subprocess.Popen[bytes]:
    """Start a daemon without the client, as a supervisor or another program would."""
    with open(paths.daemon_log, "ab") as log:
        child = subprocess.Popen(
            daemon_command_for(paths),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            env={**os.environ, **env},
        )
    _direct.append(child)
    return child


def spawn_silent_daemon(paths: Paths, instance_id: str) -> subprocess.Popen[bytes]:
    """A process that holds ``daemon.lock`` and the pid file like a daemon, and answers nothing."""
    code = (
        "import fcntl, os, sys, time\n"
        "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "open(sys.argv[2], 'w').write(f'{os.getpid()} {sys.argv[3]}\\n')\n"
        "print('ready', flush=True)\n"
        "time.sleep(600)\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(paths.daemon_lock), str(paths.daemon_pid), instance_id],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    _direct.append(child)
    assert child.stdout is not None
    assert child.stdout.readline().strip() == b"ready"
    return child


def raw_request(paths: Paths, message: protocol.Request) -> protocol.Response | None:
    """One request to whatever daemon answers. Starts nothing and replaces nothing."""
    outcome = client._try_connect(paths)
    if not isinstance(outcome, client._Reached):
        return None
    try:
        outcome.conn.send_bytes(protocol.encode(message))
        return protocol.decode_response(outcome.conn.recv_bytes())
    finally:
        outcome.conn.close()


def raw_status(paths: Paths) -> protocol.StatusOk:
    reply = raw_request(paths, protocol.Status())
    assert isinstance(reply, protocol.StatusOk), reply
    return reply


def wait_for_daemon(
    paths: Paths, timeout_s: float = 10.0, *, other_than: str | None = None
) -> protocol.HandshakeOk:
    """Wait until a daemon answers, without starting one."""
    found: list[protocol.HandshakeOk] = []

    def answered() -> bool:
        handshake = client.probe(paths)
        if handshake is None or handshake.instance_id == other_than:
            return False
        found.append(handshake)
        return True

    wait_until(answered, timeout_s, "a daemon answers")
    return found[-1]


def wait_live(paths: Paths, timeout_s: float = 10.0) -> protocol.StatusOk:
    wait_until(
        lambda: raw_status(paths).phase == protocol.PHASE_LIVE, timeout_s, "the daemon is live"
    )
    return raw_status(paths)


@dataclass
class ClientResult:
    returncode: int
    result: dict[str, Any]
    stderr: str


_CLIENT_PRELUDE = """
import json, os, sys, time
from pathlib import Path
from cocomem.daemon import client, protocol
from cocomem.paths import get_paths

paths = get_paths()
gate = Path(sys.argv[2])
(gate.parent / f"ready-{sys.argv[3]}").touch()
while not gate.exists():
    time.sleep(0.001)
result = {}
"""


def run_clients(paths: Paths, count: int, body: str, timeout_s: float = 60.0) -> list[ClientResult]:
    """Run ``body`` in ``count`` client processes that all begin at the same moment.

    ``body`` is Python that uses ``client``, ``protocol`` and ``paths`` and fills ``result``.
    The processes start, import everything, and then wait for one gate to open.
    """
    gate_dir = paths.home.parent / f"gate-{time.monotonic_ns()}"
    gate_dir.mkdir()
    gate = gate_dir / "go"
    code = _CLIENT_PRELUDE + body + "\nprint(json.dumps(result))\n"
    children = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(paths.home), str(gate), str(i)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(count)
    ]
    try:
        wait_until(lambda: len(list(gate_dir.glob("ready-*"))) == count, 30.0, "clients are ready")
        gate.touch()
        results = []
        for child in children:
            out, err = child.communicate(timeout=timeout_s)
            lines = out.strip().splitlines()
            result = json.loads(lines[-1]) if child.returncode == 0 and lines else {}
            results.append(ClientResult(child.returncode, result, err))
        return results
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()


class Supervisor:
    """Starts the daemon again whenever it exits, as launchd or systemd would."""

    def __init__(self, paths: Paths, delay_s: float = 0.0) -> None:
        self._paths = paths
        self._delay_s = delay_s
        self._env = dict(os.environ)
        self._stopping = threading.Event()
        self._guard = threading.Lock()
        self._child: subprocess.Popen[bytes] | None = None
        self._thread = threading.Thread(target=self._run, name="test-supervisor", daemon=True)
        self.starts = 0

    def start(self) -> Supervisor:
        self._thread.start()
        return self

    def _run(self) -> None:
        while True:
            with self._guard:
                if self._stopping.is_set():
                    return
                with open(self._paths.daemon_log, "ab") as log:
                    self._child = subprocess.Popen(
                        daemon_command_for(self._paths),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        start_new_session=True,
                        env=self._env,
                    )
                self.starts += 1
            self._child.wait()
            if self._stopping.wait(self._delay_s):
                return

    def stop(self) -> None:
        with self._guard:
            self._stopping.set()
            child = self._child
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        self._thread.join(timeout=5)


# --- fixtures ------------------------------------------------------------------------------


def configure_daemon_env(paths: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make this process, and every process it starts, run the test daemon for ``paths``."""
    monkeypatch.setenv(client.ENV_TEST_DAEMON_CMD, json.dumps(daemon_command_for(paths)))
    monkeypatch.setenv(server.ENV_TEST_PIPELINE, "daemon_helpers:fake_pipeline")
    python_path = [str(TESTS_DIR), os.environ.get("PYTHONPATH", "")]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(p for p in python_path if p))
    for name in (
        ENV_SCAN_S,
        ENV_FACTORY_S,
        ENV_CRASH_AFTER_S,
        ENV_STOP_HANGS,
        server.ENV_TEST_VERSION,
        client.ENV_NO_DAEMON,
    ):
        monkeypatch.delenv(name, raising=False)


def leave_no_process(paths: Paths) -> None:
    """Teardown: stop the daemon by its pid file, then kill whatever is left for this test."""
    entry = read_pid_file(paths)
    with contextlib.suppress(Exception):
        client.stop_daemon(paths=paths)
    if entry is not None and not lock_is_free(paths):
        # A daemon is still alive. It is the leader of its own process group.
        with contextlib.suppress(OSError):
            os.killpg(entry[0], signal.SIGKILL)
    subprocess.run(["pkill", "-KILL", "-f", re.escape(str(paths.home))], check=False)
    state = client._states.pop(paths.home, None)
    children = [*_direct, *(state.children if state is not None else [])]
    _direct.clear()
    for child in children:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)
        if child.stdout is not None:
            child.stdout.close()
    with contextlib.suppress(OSError):
        os.unlink(paths.daemon_socket)


@pytest.fixture
def daemon_env(cocomem_home: Paths, monkeypatch: pytest.MonkeyPatch) -> Iterator[Paths]:
    """A set-up COCOMEM_DIR whose daemon is the test daemon. Leaves no process behind."""
    configure_daemon_env(cocomem_home, monkeypatch)
    write_settings(cocomem_home)
    try:
        yield cocomem_home
    finally:
        leave_no_process(cocomem_home)


@dataclass
class RunningDaemon:
    paths: Paths
    handshake: protocol.HandshakeOk

    @property
    def pid(self) -> int:
        return self.handshake.pid

    @property
    def instance_id(self) -> str:
        return self.handshake.instance_id


@pytest.fixture
def daemon(daemon_env: Paths) -> Iterator[RunningDaemon]:
    """A daemon that is live. Teardown stops whichever daemon runs then, and checks it."""
    paths = daemon_env
    with client.connect_and_handshake(paths) as connection:
        handshake = connection.handshake
    wait_live(paths)
    yield RunningDaemon(paths, handshake)
    # A daemon that lost the start lock may still be on its way out. If it were there when
    # the running one stops, it would take the lock and stay.
    wait_until(lambda: len(daemon_pids(paths)) <= 1, 5.0, "at most one daemon process")
    client.stop_daemon(paths=paths)
    try:
        wait_until(
            lambda: not paths.daemon_pid.exists() and not paths.daemon_socket.exists(),
            3.0,
            "daemon.pid and daemon.sock are gone",
        )
    except AssertionError as e:
        log = paths.daemon_log.read_text(errors="replace")[-3000:]
        raise AssertionError(f"{e}\npid file: {read_pid_file(paths)}\n{log}") from None


@pytest.fixture
def supervisor(daemon_env: Paths) -> Iterator[Callable[..., Supervisor]]:
    """Start supervisors that are stopped in teardown."""
    started: list[Supervisor] = []

    def start(delay_s: float = 0.0) -> Supervisor:
        sup = Supervisor(daemon_env, delay_s).start()
        started.append(sup)
        return sup

    try:
        yield start
    finally:
        for sup in started:
            sup.stop()


@contextlib.contextmanager
def held_daemon_lock(paths: Paths) -> Iterator[None]:
    """Hold ``daemon.lock`` as a running daemon would."""
    fd = os.open(paths.daemon_lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)
