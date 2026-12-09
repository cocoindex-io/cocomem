"""The daemon and its client, against real daemon processes.

Each test has its own ``COCOMEM_DIR`` and leaves no process behind (``daemon_env``). Most
run the daemon with a fake pipeline; the few that need rows in the store run the real one.
"""

# Fixtures imported from daemon_helpers are requested by name, as parameters.
# ruff: noqa: F811

from __future__ import annotations

import json
import os
import plistlib
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from cocomem import __version__, schema, telemetry
from cocomem import paths as paths_module
from cocomem.daemon import client, files, protocol, server, service
from cocomem.paths import ENV_DIR, Paths, PermissionsError, get_paths
from cocomem.settings import load_settings, save_settings
from daemon_helpers import (
    ENV_CRASH_AFTER_S,
    ENV_FACTORY_S,
    ENV_FAIL_AFTER_S,
    ENV_HANDSHAKE_S,
    ENV_NOFILE,
    ENV_REAL_PIPELINE,
    ENV_SCAN_S,
    ENV_STOP_HANGS,
    ENV_STORE_CHECK_S,
    ENV_VERSION,
    FAKE_FAILURE,
    MARKER_PRESENT,
    STOP_RECORD,
    RunningDaemon,
    Supervisor,
    configure_daemon_env,
    daemon,  # noqa: F401
    daemon_command_for,
    daemon_env,  # noqa: F401
    daemon_pids,
    daemon_starts,
    held_daemon_lock,
    last_exit,
    leave_no_process,
    lock_is_free,
    process_gone,
    raw_request,
    raw_status,
    read_pid_file,
    run_clients,
    spawn_daemon,
    spawn_silent_daemon,
    supervisor,  # noqa: F401
    wait_for_daemon,
    wait_live,
    wait_until,
    write_settings,
)

pytestmark = [pytest.mark.daemon, pytest.mark.usefixtures("daemon_env")]

SignalLog = list[tuple[int, signal.Signals]]


def start(paths: Paths) -> protocol.HandshakeOk:
    """Reach the daemon through the client, which starts it when none runs."""
    with client.connect_and_handshake(paths) as connection:
        return connection.handshake


def crash_warnings(paths: Paths) -> list[str]:
    return [w for w in client.take_warnings(paths) if "stopped unexpectedly" in w]


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> SignalLog:
    """Record the signals the client would send, and send none."""
    sent: SignalLog = []
    monkeypatch.setattr(client, "_send_signal", lambda pid, sig: sent.append((pid, sig)))
    return sent


def use_real_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip(
        "cocomem.pipeline",
        reason="cocomem.pipeline does not import yet; this test needs real indexing",
        exc_type=ImportError,
    )
    monkeypatch.setenv(ENV_REAL_PIPELINE, "1")


def write_claude_session(root: Path, session_id: str, word: str) -> None:
    import builders

    builders.write_jsonl(
        builders.claude_session_path(root, session_id),
        [
            builders.claude_user(f"What is {word}?", session_id=session_id),
            builders.claude_assistant(f"{word} is a word.", session_id=session_id),
        ],
    )


def sessions_by_source(paths: Paths) -> dict[str, int]:
    conn = sqlite3.connect(f"file:{paths.store_db}?mode=ro", uri=True)
    try:
        return dict(conn.execute("SELECT source, count(*) FROM sessions GROUP BY source"))
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


# --- start ---------------------------------------------------------------------------------


def test_auto_start_and_status(daemon_env: Paths) -> None:
    paths = daemon_env
    assert client.probe(paths) is None

    ready = client.ensure_ready(paths)

    assert ready.reached and ready.live
    # What every read command waits for carries the phase, and no table counts.
    assert ready.status is not None and ready.status.counts == {}
    assert [s.name for s in ready.status.sources] == ["alpha", "beta"]
    handshake = client.probe(paths)
    assert handshake is not None
    assert read_pid_file(paths) == (handshake.pid, handshake.instance_id)
    assert not process_gone(handshake.pid)
    assert handshake.version == __version__
    assert handshake.supervised is False
    assert handshake.settings_mtime_us == paths.settings.stat().st_mtime_ns // 1000

    status = client.status(paths)
    assert status.phase == protocol.PHASE_LIVE
    assert status.instance_id == handshake.instance_id
    assert [(s.name, s.agent, s.error) for s in status.sources] == [
        ("alpha", "claude-code", None),
        ("beta", "claude-code", None),
    ]
    assert status.counts == {table.name: 0 for table in schema.TABLES}
    assert status.stats == {"fake": True}

    # The two derived stores are bound to each other, and no rebuild is pending.
    assert handshake.store_id
    assert status.store_id == handshake.store_id
    assert paths.cocoindex_store_id.read_text().strip() == handshake.store_id
    assert not paths.rebuild_marker.exists()


def test_status_reports_a_missing_source_root(daemon_env: Paths) -> None:
    roots = write_settings(daemon_env)
    roots["beta"].rmdir()

    ready = client.ensure_ready(daemon_env)

    assert ready.status is not None
    errors = {s.name: s.error for s in ready.status.sources}
    assert errors["alpha"] is None
    assert errors["beta"] is not None and "not a directory" in errors["beta"]


def test_socket_answers_before_the_pipeline_exists(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, signals: SignalLog
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_FACTORY_S, "60")  # creating the pipeline blocks a worker thread

    handshake = start(paths)
    status = raw_status(paths)

    assert status.phase == protocol.PHASE_STARTING
    assert status.instance_id == handshake.instance_id
    assert [s.name for s in status.sources] == ["alpha", "beta"]

    # The stuck thread does not hold up the stop.
    started = time.monotonic()
    client.stop_daemon(handshake.instance_id, paths)
    wait_until(lambda: process_gone(handshake.pid), 2.0, "the daemon process is gone")
    assert time.monotonic() - started < 3.0
    assert signals == []
    assert not paths.daemon_pid.exists() and not paths.daemon_socket.exists()


def test_socket_answers_while_the_store_is_checked(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_STORE_CHECK_S, "2.5")  # as for a rebuild of a large store
    monkeypatch.setattr(client, "START_TIMEOUT_S", 1.5)  # less than the check takes
    started = time.monotonic()

    handshake = start(paths)

    # The daemon answers long before the store is ready, so it is not taken for dead.
    assert time.monotonic() - started < 1.5
    assert handshake.store_id == ""
    status = raw_status(paths)
    assert status.phase == protocol.PHASE_STARTING and status.store_id == ""
    assert [s.name for s in status.sources] == ["alpha", "beta"]
    assert not paths.store_db.exists()

    ready = client.ensure_ready(paths, timeout_s=30)

    assert ready.live and ready.status is not None
    assert time.monotonic() - started > 2.4
    assert ready.status.instance_id == handshake.instance_id
    assert ready.status.store_id == files.read_store_id(paths.store_db) != ""
    probed = client.probe(paths)
    assert probed is not None and probed.store_id == ready.status.store_id
    assert client._state_for(paths).crash_streak == 0
    assert crash_warnings(paths) == []
    assert daemon_starts(paths) == 1


def test_stop_while_the_store_is_checked(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, signals: SignalLog
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_STORE_CHECK_S, "60")  # the check holds a worker thread
    handshake = start(paths)
    assert raw_status(paths).phase == protocol.PHASE_STARTING

    started = time.monotonic()
    client.stop_daemon(handshake.instance_id, paths)
    wait_until(lambda: process_gone(handshake.pid), 2.0, "the daemon process is gone")

    assert time.monotonic() - started < 3.0
    assert signals == []
    assert not paths.daemon_pid.exists() and not paths.daemon_socket.exists()
    assert last_exit(paths) == handshake.instance_id


def test_wait_ready_answers_at_the_timeout_during_the_scan(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_SCAN_S, "60")
    start(daemon_env)
    started = time.monotonic()

    ready = client.ensure_ready(daemon_env, timeout_s=0.5)

    assert 0.4 < time.monotonic() - started < 3.0
    assert ready.reached and not ready.live
    assert ready.phase == protocol.PHASE_SCANNING


def test_wait_ready_answers_when_the_scan_ends(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_SCAN_S, "1.0")
    started = time.monotonic()

    ready = client.ensure_ready(daemon_env, timeout_s=30)

    assert ready.live
    assert 0.9 < time.monotonic() - started < 6.0


def test_two_clients_start_one_daemon(daemon_env: Paths) -> None:
    paths = daemon_env

    results = run_clients(
        paths,
        8,
        "with client.connect_and_handshake(paths) as c:\n"
        "    result['instance'] = c.handshake.instance_id\n"
        "    result['pid'] = c.handshake.pid\n",
    )

    assert [(r.returncode, r.stderr) for r in results] == [(0, "")] * 8
    assert len({r.result["instance"] for r in results}) == 1
    pid = results[0].result["pid"]
    # A daemon that lost the start lock exits by itself.
    wait_until(lambda: daemon_pids(paths) == [pid], 5.0, "exactly one daemon runs")
    assert daemon_starts(paths) == 1
    assert read_pid_file(paths) == (pid, results[0].result["instance"])


def test_second_daemon_exits_with_status_0(daemon: RunningDaemon) -> None:
    paths = daemon.paths
    log_inode = paths.daemon_log.stat().st_ino

    second = spawn_daemon(paths)

    assert second.wait(timeout=10) == 0
    assert read_pid_file(paths) == (daemon.pid, daemon.instance_id)
    assert raw_status(paths).instance_id == daemon.instance_id
    assert paths.daemon_log.stat().st_ino == log_inode
    assert daemon_starts(paths) == 1
    assert "holds daemon.lock" in paths.daemon_log.read_text()


def test_client_whose_daemon_lost_the_start_lock_keeps_polling(daemon_env: Paths) -> None:
    paths = daemon_env
    reached: list[protocol.HandshakeOk] = []
    thread = threading.Thread(target=lambda: reached.append(start(paths)))

    with held_daemon_lock(paths):
        thread.start()
        # The daemon this client starts cannot take the lock, and exits with status 0.
        wait_until(
            lambda: (
                paths.daemon_log.exists() and "holds daemon.lock" in paths.daemon_log.read_text()
            ),
            10.0,
            "the started daemon gave up on the lock",
        )
        assert thread.is_alive()
    thread.join(timeout=15)

    assert not thread.is_alive()
    assert len(reached) == 1
    assert read_pid_file(paths) == (reached[0].pid, reached[0].instance_id)


def test_stale_socket_and_pid_files(daemon_env: Paths) -> None:
    paths = daemon_env
    leftover = socket.socket(socket.AF_UNIX)
    leftover.bind(str(paths.daemon_socket))
    leftover.close()  # the file stays, and nothing listens on it
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    paths.daemon_pid.write_text(f"{dead.pid} 0123456789abcdef\n")
    assert paths.daemon_socket.exists()

    started = time.monotonic()
    client.stop_daemon(paths=paths)
    assert time.monotonic() - started < 1.0
    assert paths.daemon_socket.exists() and paths.daemon_pid.exists()

    handshake = start(paths)

    assert read_pid_file(paths) == (handshake.pid, handshake.instance_id)
    assert client.status(paths).instance_id == handshake.instance_id


def test_long_socket_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_DIR, str(tmp_path / ("d" * 60) / ("e" * 60) / "cocomem"))
    paths = get_paths()
    paths.ensure()
    configure_daemon_env(paths, monkeypatch)
    write_settings(paths)
    try:
        assert len(str(paths.home / "daemon.sock")) > 104
        # A fixed place, so that it is the same in every process of this user.
        runtime_dir = Path("/tmp") / f"cocomem-{os.getuid()}"
        assert paths.daemon_socket.parent == paths.runtime_dir == runtime_dir

        # A daemon whose TMPDIR is not the client's listens where the client looks.
        other_tmp = tmp_path / "other-tmp"
        other_tmp.mkdir()
        spawn_daemon(paths, TMPDIR=str(other_tmp))
        handshake = wait_for_daemon(paths)

        assert stat.S_ISSOCK(paths.daemon_socket.stat().st_mode)
        assert not (paths.home / "daemon.sock").exists()
        assert stat.S_ISDIR(runtime_dir.lstat().st_mode)
        assert stat.S_IMODE(runtime_dir.lstat().st_mode) == 0o700
        assert list(other_tmp.iterdir()) == []
        assert client.status(paths).instance_id == handshake.instance_id

        client.stop_daemon(paths=paths)
        assert not paths.daemon_socket.exists()
    finally:
        leave_no_process(paths)


def test_socket_directory_that_is_not_private_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths_module, "_RUNTIME_BASE", tmp_path)
    paths = Paths(home=tmp_path / ("d" * 60) / ("e" * 60) / "cocomem")
    runtime_dir = paths.runtime_dir
    assert paths.daemon_socket.parent == runtime_dir == tmp_path / f"cocomem-{os.getuid()}"

    # A symbolic link, also one to a private directory of this user: whoever made the
    # link decides where it points tomorrow.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    runtime_dir.symlink_to(elsewhere)
    with pytest.raises(PermissionsError, match="not a directory"):
        paths.ensure()
    assert list(elsewhere.iterdir()) == []
    runtime_dir.unlink()

    runtime_dir.write_text("")
    with pytest.raises(PermissionsError, match="not a directory"):
        paths.ensure()
    runtime_dir.unlink()

    # Open to others, as a umask may leave it: corrected, like the state directory.
    runtime_dir.mkdir()
    runtime_dir.chmod(0o755)
    paths.ensure()
    assert stat.S_IMODE(runtime_dir.stat().st_mode) == 0o700

    # Made by another user.
    uid = os.getuid()
    monkeypatch.setattr(paths_module.os, "getuid", lambda: uid + 1)
    with pytest.raises(PermissionsError, match="owned by another user"):
        paths_module._ensure_runtime_dir(runtime_dir)


def test_relative_cocomem_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(ENV_DIR, "rel/state")
    paths = get_paths()
    assert paths.home == Path.cwd() / "rel" / "state"
    paths.ensure()
    configure_daemon_env(paths, monkeypatch)
    write_settings(paths)
    try:
        # The daemon runs in the state directory. It must not look for "rel/state" there.
        handshake = start(paths)

        assert read_pid_file(paths) == (handshake.pid, handshake.instance_id)
        assert daemon_pids(paths) == [handshake.pid]
        assert not (paths.home / "rel").exists()
        monkeypatch.chdir(paths.home)  # a client in another directory finds the same daemon
        assert client.status(paths).instance_id == handshake.instance_id
        assert not (paths.home / "rel").exists()
    finally:
        leave_no_process(paths)


def test_permissions(daemon_env: Paths) -> None:
    paths = daemon_env
    paths.home.chmod(0o755)  # as if created earlier, open to others
    old_umask = os.umask(0o022)
    try:
        handshake = start(paths)
        wait_live(paths)
        client.restart_daemon(paths)
        wait_live(paths)
    finally:
        os.umask(old_umask)

    assert stat.S_IMODE(paths.home.stat().st_mode) == 0o700
    names = {p.name for p in paths.home.iterdir()}
    assert {
        "settings.yml",
        "store.db",
        "cocoindex.db",
        "daemon.log",
        "daemon.pid",
        "daemon.lock",
        "client.lock",
        "last_exit",
    } <= names
    for entry in paths.home.rglob("*"):
        mode = stat.S_IMODE(entry.lstat().st_mode)
        assert mode & 0o077 == 0, f"{entry.name} has mode {mode:o}"
    assert stat.S_IMODE(paths.daemon_socket.stat().st_mode) & 0o077 == 0
    assert handshake.instance_id != client.status(paths).instance_id


# --- stop ----------------------------------------------------------------------------------


@pytest.mark.parametrize("scan_s", ["0.05", "60"], ids=["live", "first-scan"])
def test_stop_is_fast_and_clean(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, signals: SignalLog, scan_s: str
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_SCAN_S, scan_s)
    handshake = start(paths)
    if scan_s == "60":
        wait_until(lambda: raw_status(paths).phase == protocol.PHASE_SCANNING, 5.0, "the scan runs")
    else:
        wait_live(paths)

    started = time.monotonic()
    client.stop_daemon(handshake.instance_id, paths)
    elapsed = time.monotonic() - started

    assert elapsed < 3.0
    assert signals == []
    assert not paths.daemon_pid.exists()
    assert not paths.daemon_socket.exists()
    assert last_exit(paths) == handshake.instance_id
    assert client.stop_running_daemon(paths) is False
    wait_until(lambda: process_gone(handshake.pid), 2.0, "the daemon process is gone")
    wait_until(lambda: lock_is_free(paths), 2.0, "daemon.lock can be taken")
    assert "Traceback" not in paths.daemon_log.read_text()


def test_stop_is_bounded_when_the_pipeline_does_not_stop(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, signals: SignalLog
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_STOP_HANGS, "1")
    handshake = start(paths)
    wait_live(paths)

    started = time.monotonic()
    client.stop_daemon(handshake.instance_id, paths)
    wait_until(lambda: process_gone(handshake.pid), 2.0, "the daemon process is gone")

    assert time.monotonic() - started < 4.0
    assert signals == []
    assert not paths.daemon_pid.exists() and not paths.daemon_socket.exists()
    assert last_exit(paths) == handshake.instance_id


def test_a_client_that_sends_nothing_holds_up_nothing(
    daemon: RunningDaemon, signals: SignalLog
) -> None:
    paths = daemon.paths
    silent = [socket.socket(socket.AF_UNIX) for _ in range(40)]
    try:
        for sock in silent:
            sock.connect(str(paths.daemon_socket))
        garbage = socket.socket(socket.AF_UNIX)
        garbage.connect(str(paths.daemon_socket))
        garbage.sendall(b"\x7f\xff\xff\xff not a message")
        garbage.close()

        assert client.status(paths).instance_id == daemon.instance_id
        assert client.send_heartbeat(paths) is True

        started = time.monotonic()
        client.stop_daemon(daemon.instance_id, paths)
        assert time.monotonic() - started < 3.0
        assert signals == []
        assert not paths.daemon_pid.exists()
    finally:
        for sock in silent:
            sock.close()


def test_descriptor_exhaustion_does_not_stop_the_daemon(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_NOFILE, "40")  # fewer than the connections it may handle at once
    handshake = start(paths)
    wait_live(paths)

    def refusals() -> int:
        return paths.daemon_log.read_text().count("cannot accept connections for now")

    idle = [socket.socket(socket.AF_UNIX) for _ in range(60)]
    try:
        for sock in idle:
            sock.connect(str(paths.daemon_socket))
        wait_until(lambda: refusals() == 1, 4.0, "the daemon ran out of file descriptors")
        time.sleep(0.5)  # ten times the back-off: a run of failures is logged once
        assert refusals() == 1
        assert not lock_is_free(paths)
        assert read_pid_file(paths) == (handshake.pid, handshake.instance_id)
    finally:
        for sock in idle:
            sock.close()

    # With descriptors free again, it serves the next client.
    assert client.status(paths).instance_id == handshake.instance_id
    assert "accepting connections again" in paths.daemon_log.read_text()
    assert files.read_exits(paths) == []
    assert crash_warnings(paths) == []
    assert daemon_starts(paths) == 1


def test_more_connections_than_handlers_wait_their_turn(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, signals: SignalLog
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_HANDSHAKE_S, "1.0")
    handshake = start(paths)
    wait_live(paths)
    silent = [socket.socket(socket.AF_UNIX) for _ in range(server._MAX_HANDLERS + 6)]
    try:
        for sock in silent:
            sock.connect(str(paths.daemon_socket))
        started = time.monotonic()

        # Every handler is taken by a connection that says nothing. This request waits in
        # the listen queue until the daemon gives up on those, and then it is served.
        status = client.status(paths)

        assert 0.7 < time.monotonic() - started < 5.0
        assert status.instance_id == handshake.instance_id
        for sock in silent:  # the daemon closed each of them
            sock.settimeout(5.0)
            assert sock.recv(1) == b""
    finally:
        for sock in silent:
            sock.close()

    client.stop_daemon(handshake.instance_id, paths)
    assert signals == []
    assert crash_warnings(paths) == []
    assert daemon_starts(paths) == 1


def test_daemon_that_takes_connections_and_never_answers(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = daemon_env
    monkeypatch.setattr(client, "HANDSHAKE_TIMEOUT_S", 0.5)
    monkeypatch.setattr(client, "STOP_GRACE_S", 0.5)
    hung = spawn_silent_daemon(paths, "instance-hung", listen=True)

    # Every call fails in a bounded time and says what to do. It is not a crash, however
    # often it happens: no daemon is started beside it, and the client does not give up.
    for _ in range(client.MAX_CRASHES + 1):
        started = time.monotonic()
        with pytest.raises(client.DaemonError, match="does not answer") as failed:
            client.connect_and_handshake(paths)
        assert time.monotonic() - started < 2.0
        assert type(failed.value) is client.DaemonError
        assert "cocomem daemon restart" in str(failed.value)
    assert client._state_for(paths).crash_streak == 0
    assert crash_warnings(paths) == []
    assert daemon_starts(paths) == 0
    assert hung.poll() is None

    started = time.monotonic()
    ready = client.ensure_ready(paths)
    assert time.monotonic() - started < 2.0
    assert not ready.reached and ready.error is not None and "does not answer" in ready.error
    assert client.send_heartbeat(paths) is False
    assert client.probe(paths) is None

    # What the message names gets rid of it.
    replacement = client.restart_daemon(paths)

    assert hung.wait(timeout=5) == -signal.SIGTERM
    assert read_pid_file(paths) == (replacement.pid, replacement.instance_id)
    assert client.status(paths).instance_id == replacement.instance_id
    assert daemon_starts(paths) == 1


def test_stop_with_no_daemon_returns_at_once(daemon_env: Paths, signals: SignalLog) -> None:
    started = time.monotonic()
    client.stop_daemon(paths=daemon_env)
    assert client.stop_running_daemon(daemon_env) is False
    client.stop_daemon("0123456789abcdef", daemon_env)
    assert time.monotonic() - started < 0.5
    assert signals == []
    assert daemon_starts(daemon_env) == 0


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_stops_like_a_stop_request(daemon: RunningDaemon, sig: signal.Signals) -> None:
    paths = daemon.paths

    os.kill(daemon.pid, sig)

    wait_until(lambda: lock_is_free(paths), 3.0, "the daemon exited")
    assert not paths.daemon_pid.exists()
    assert not paths.daemon_socket.exists()
    assert last_exit(paths) == daemon.instance_id
    # It stopped on purpose, so the next client starts one without a word.
    assert start(paths).instance_id != daemon.instance_id
    assert crash_warnings(paths) == []


def test_stop_does_not_touch_a_replacement(daemon: RunningDaemon, signals: SignalLog) -> None:
    paths = daemon.paths

    # A Stop for another instance is refused.
    reply = raw_request(paths, protocol.Stop(instance_id="0123456789abcdef"))
    assert isinstance(reply, protocol.WrongInstance)
    assert reply.instance_id == daemon.instance_id
    client.stop_daemon("0123456789abcdef", paths)
    probed = client.probe(paths)
    assert probed is not None and probed.instance_id == daemon.instance_id

    # Instance A is gone and B runs by the time the Stop for A is sent.
    client.stop_daemon(daemon.instance_id, paths)
    b = start(paths)
    assert b.instance_id != daemon.instance_id
    started = time.monotonic()
    client.stop_daemon(daemon.instance_id, paths)
    assert time.monotonic() - started < 1.0

    probed = client.probe(paths)
    assert probed is not None and probed.instance_id == b.instance_id
    assert read_pid_file(paths) == (b.pid, b.instance_id)
    assert paths.daemon_socket.exists()
    assert signals == []


def test_stop_sends_no_signal_to_a_replacement(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, signals: SignalLog
) -> None:
    paths = daemon_env
    # A holds the lock and the pid file, and does not answer a Stop.
    a = spawn_silent_daemon(paths, "instance-a")
    assert client._instance_gone(paths, "instance-a") is False

    # The first wait for A ends as "still there", and only after B has taken A's place:
    # the moment in which a signal by the pid file would reach B.
    waiting, replaced = threading.Event(), threading.Event()
    wait_gone = client._wait_gone
    waits: list[str] = []

    def wait_gone_once_too_late(
        paths: Paths, state: client._ClientState, instance_id: str, timeout_s: float
    ) -> bool:
        waits.append(instance_id)
        if len(waits) > 1:
            return wait_gone(paths, state, instance_id, timeout_s)
        waiting.set()
        assert replaced.wait(20)
        return False

    monkeypatch.setattr(client, "_wait_gone", wait_gone_once_too_late)
    stopper = threading.Thread(target=client.stop_daemon, args=("instance-a", paths))
    stopper.start()
    assert waiting.wait(10)

    a.kill()
    a.wait()
    spawn_daemon(paths)
    b = wait_for_daemon(paths)
    assert read_pid_file(paths) == (b.pid, b.instance_id)
    replaced.set()
    stopper.join(timeout=10)

    assert not stopper.is_alive()
    assert waits == ["instance-a", "instance-a"]  # it went on to the signal step
    assert signals == []
    assert client._signal_instance(paths, "instance-a", signal.SIGTERM) is False
    assert signals == []
    assert read_pid_file(paths) == (b.pid, b.instance_id)
    assert paths.daemon_socket.exists()
    assert raw_status(paths).instance_id == b.instance_id


def test_stop_escalates_to_signals_for_a_daemon_that_does_not_answer(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = daemon_env
    monkeypatch.setattr(client, "STOP_GRACE_S", 0.5)
    monkeypatch.setattr(client, "TERM_GRACE_S", 2.0)
    a = spawn_silent_daemon(paths, "instance-a")

    started = time.monotonic()
    client.stop_daemon("instance-a", paths)

    assert 0.5 <= time.monotonic() - started < 2.5
    assert a.wait(timeout=5) == -signal.SIGTERM
    assert lock_is_free(paths)
    # The client removes no file, also not the file of a daemon it had to kill.
    assert read_pid_file(paths) == (a.pid, "instance-a")


def test_stop_returns_when_a_killed_daemon_left_stale_files(daemon: RunningDaemon) -> None:
    paths = daemon.paths
    os.kill(daemon.pid, signal.SIGKILL)
    wait_until(lambda: process_gone(daemon.pid), 3.0, "the daemon is dead")
    assert read_pid_file(paths) == (daemon.pid, daemon.instance_id)
    assert paths.daemon_socket.exists()

    started = time.monotonic()
    client.stop_daemon(daemon.instance_id, paths)
    client.stop_daemon(paths=paths)

    assert time.monotonic() - started < 1.0
    assert read_pid_file(paths) == (daemon.pid, daemon.instance_id)
    assert paths.daemon_socket.exists()
    replacement = start(paths)
    assert read_pid_file(paths) == (replacement.pid, replacement.instance_id)


# --- version and settings ------------------------------------------------------------------


def test_version_mismatch_restarts_on_first_contact(daemon_env: Paths) -> None:
    paths = daemon_env
    spawn_daemon(paths, **{ENV_VERSION: "0.0.0+other"})
    old = wait_for_daemon(paths)
    assert old.version == "0.0.0+other"

    new = start(paths)

    assert new.version == __version__
    assert new.instance_id != old.instance_id
    wait_until(lambda: process_gone(old.pid), 3.0, "the old daemon is gone")
    assert crash_warnings(paths) == []

    # This process has now reached a daemon of its own version. Another version later
    # means the program was replaced while it ran: no restart, an error.
    client.stop_daemon(new.instance_id, paths)
    spawn_daemon(paths, **{ENV_VERSION: "0.0.0+other"})
    other = wait_for_daemon(paths)
    with pytest.raises(client.DaemonVersionError, match=r"0\.0\.0\+other"):
        client.connect_and_handshake(paths)
    probed = client.probe(paths)
    assert probed is not None and probed.instance_id == other.instance_id


def test_settings_change_restarts(daemon: RunningDaemon) -> None:
    paths = daemon.paths
    assert [s.name for s in client.status(paths).sources] == ["alpha", "beta"]

    write_settings(paths, disabled=("beta",))
    status = client.status(paths)

    assert status.instance_id != daemon.instance_id
    assert [s.name for s in status.sources] == ["alpha"]
    assert crash_warnings(paths) == []
    wait_until(lambda: process_gone(daemon.pid), 3.0, "the old daemon is gone")

    # Several commands at once after an edit restart it once.
    write_settings(paths)
    results = run_clients(
        paths,
        4,
        "status = client.status(paths)\n"
        "result['instance'] = status.instance_id\n"
        "result['sources'] = [s.name for s in status.sources]\n",
    )
    assert [(r.returncode, r.stderr) for r in results] == [(0, "")] * 4
    instances = {r.result["instance"] for r in results}
    assert len(instances) == 1 and instances.isdisjoint({daemon.instance_id, status.instance_id})
    assert all(r.result["sources"] == ["alpha", "beta"] for r in results)
    assert daemon_starts(paths) == 3
    wait_until(lambda: len(daemon_pids(paths)) == 1, 5.0, "exactly one daemon runs")


def test_settings_created_or_deleted_since_the_daemon_started(daemon_env: Paths) -> None:
    paths = daemon_env
    paths.settings.unlink()
    spawn_daemon(paths)  # as a supervisor may, before cocomem is set up
    unset = wait_for_daemon(paths)
    assert unset.settings_mtime_us is None
    assert any("cocomem init" in w for w in unset.warnings)
    status = raw_status(paths)
    assert status.phase == protocol.PHASE_LIVE and status.sources == []
    assert not paths.store_db.exists()  # nothing is created before setup

    write_settings(paths)
    created = start(paths)
    assert created.instance_id != unset.instance_id
    assert created.settings_mtime_us is not None

    paths.settings.unlink()
    deleted = start(paths)
    assert deleted.instance_id != created.instance_id
    assert deleted.settings_mtime_us is None


def test_settings_that_are_not_valid(daemon_env: Paths) -> None:
    paths = daemon_env
    paths.settings.write_text("sources: [{name: Bad Name, agent: claude-code, root: /tmp/x}]\n")

    handshake = start(paths)

    assert any("not valid" in w for w in handshake.warnings)
    assert any("not valid" in w for w in client.take_warnings(paths))
    status = client.status(paths)
    assert status.phase == protocol.PHASE_LIVE
    assert any("not valid" in e for e in status.errors)

    write_settings(paths)
    fixed = start(paths)
    assert fixed.instance_id != handshake.instance_id
    assert not any("not valid" in w for w in fixed.warnings)


def test_settings_change_removes_the_rows_of_a_disabled_source(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_real_pipeline(monkeypatch)
    paths = daemon_env
    roots = write_settings(paths)
    write_claude_session(roots["alpha"], "aaaaaaaa-1111-4111-8111-111111111111", "alphaword")
    write_claude_session(roots["beta"], "bbbbbbbb-2222-4222-8222-222222222222", "betaword")

    ready = client.ensure_ready(paths, timeout_s=60)
    assert ready.live and ready.status is not None
    first = ready.status.instance_id
    wait_until(lambda: sessions_by_source(paths) == {"alpha": 1, "beta": 1}, 20.0, "both indexed")
    assert client.status(paths).counts["events"] >= 4

    write_settings(paths, disabled=("beta",))
    ready = client.ensure_ready(paths, timeout_s=60)

    assert ready.status is not None and ready.status.instance_id != first
    wait_until(lambda: sessions_by_source(paths) == {"alpha": 1}, 20.0, "beta's rows are gone")
    status = client.status(paths)
    assert status.counts["sessions"] == 1
    assert status.errors == []


# --- crashes -------------------------------------------------------------------------------


def test_crash_detection(daemon: RunningDaemon) -> None:
    paths = daemon.paths
    os.kill(daemon.pid, signal.SIGKILL)
    wait_until(lambda: lock_is_free(paths), 3.0, "the daemon is dead")
    assert not paths.last_exit.exists()

    replacement = start(paths)

    assert replacement.instance_id != daemon.instance_id
    warnings = crash_warnings(paths)
    assert len(warnings) == 1 and str(paths.daemon_log) in warnings[0]
    # The warning is given once.
    start(paths)
    assert crash_warnings(paths) == []


def test_graceful_exits_of_earlier_daemons_are_not_crashes(daemon: RunningDaemon) -> None:
    paths = daemon.paths
    # Another program restarts the daemon and then stops it. This process, which reached
    # only the first one, hears of neither.
    (other,) = run_clients(
        paths,
        1,
        "result['second'] = client.restart_daemon(paths).instance_id\n"
        "result['stopped'] = client.stop_running_daemon(paths)\n",
    )
    assert (other.returncode, other.stderr) == (0, "")
    second = other.result["second"]
    assert other.result["stopped"] is True and second != daemon.instance_id
    assert files.read_exits(paths) == [daemon.instance_id, second]

    third = start(paths)

    assert third.instance_id not in (daemon.instance_id, second)
    assert crash_warnings(paths) == []
    assert client._state_for(paths).crash_streak == 0


def test_last_exit_keeps_the_latest_instances(cocomem_home: Paths) -> None:
    paths = cocomem_home
    assert files.read_exits(paths) == []
    ids = [f"instance-{i:02d}" for i in range(files.MAX_EXITS + 5)]

    for instance_id in ids:
        files.record_exit(paths, instance_id)

    assert files.read_exits(paths) == ids[-files.MAX_EXITS :]
    assert paths.last_exit.read_text() == "".join(f"{i}\n" for i in ids[-files.MAX_EXITS :])
    assert stat.S_IMODE(paths.last_exit.stat().st_mode) == 0o600


def test_daemon_that_fails_at_start_is_not_started_for_ever(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = daemon_env
    attempts = tmp_path / "attempts"
    code = (
        "import sys; open(sys.argv[1], 'a').write('x'); "
        "sys.stderr.write('boom at start\\n'); sys.exit(3)"
    )
    monkeypatch.setenv(
        client.ENV_TEST_DAEMON_CMD, json.dumps([sys.executable, "-c", code, str(attempts)])
    )
    started = time.monotonic()

    for _ in range(2):
        with pytest.raises(client.DaemonStartError, match="status 3") as failed:
            client.connect_and_handshake(paths)
        assert failed.value.log is not None and "boom at start" in failed.value.log
    with pytest.raises(client.DaemonCrashLoopError, match="3 times in a row"):
        client.connect_and_handshake(paths)
    for _ in range(3):
        with pytest.raises(client.DaemonCrashLoopError):
            client.connect_and_handshake(paths)

    assert attempts.read_text() == "xxx"
    # A daemon that exits with an error is reported at once, not after the start timeout.
    assert time.monotonic() - started < 10.0


def test_crash_loop_limit(daemon_env: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_CRASH_AFTER_S, "0.8")
    instances = {start(paths).instance_id}

    for _ in range(2):
        wait_until(lambda: lock_is_free(paths), 5.0, "the daemon crashed")
        instances.add(start(paths).instance_id)
        assert len(crash_warnings(paths)) == 1
    wait_until(lambda: lock_is_free(paths), 5.0, "the daemon crashed")
    for _ in range(2):
        with pytest.raises(client.DaemonCrashLoopError, match="3 times in a row"):
            client.connect_and_handshake(paths)

    assert len(instances) == 3
    assert daemon_starts(paths) == 3


@pytest.mark.parametrize("when", ["first-scan", "live"])
def test_failed_live_update_is_reported_and_the_daemon_stays(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, signals: SignalLog, when: str
) -> None:
    paths = daemon_env
    monkeypatch.setenv(ENV_SCAN_S, "60" if when == "first-scan" else "0.05")
    monkeypatch.setenv(ENV_FAIL_AFTER_S, "0.5")
    handshake = start(paths)

    # A wait for the first scan ends when the update fails; it does not run to its timeout.
    started = time.monotonic()
    ready = client.ensure_ready(paths, timeout_s=30)
    if when == "live":
        assert ready.live  # the scan was done before the failure
        wait_until(
            lambda: raw_status(paths).phase == protocol.PHASE_FAILED, 5.0, "the update failed"
        )
        ready = client.ensure_ready(paths, timeout_s=30)
    assert time.monotonic() - started < 5.0

    assert ready.reached and not ready.live
    assert ready.phase == protocol.PHASE_FAILED
    (warning,) = [w for w in ready.warnings if "stopped indexing" in w]
    assert FAKE_FAILURE in warning and str(paths.daemon_log) in warning
    status = client.status(paths)
    assert status.phase == protocol.PHASE_FAILED
    assert status.errors == [FAKE_FAILURE]  # first, and not a second time
    assert status.counts == {table.name: 0 for table in schema.TABLES}

    # The daemon stays up, so a supervisor does not start it again and again.
    assert status.instance_id == handshake.instance_id
    assert read_pid_file(paths) == (handshake.pid, handshake.instance_id)
    assert not lock_is_free(paths)
    assert crash_warnings(paths) == []
    log = paths.daemon_log.read_text()
    assert ("the index is live" in log) == (when == "live")
    assert (f"nothing more is indexed: {FAKE_FAILURE}" in log) == (when == "first-scan")

    client.stop_daemon(handshake.instance_id, paths)
    assert signals == []
    assert last_exit(paths) == handshake.instance_id


def test_idle_stop_after_a_failed_live_update(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = daemon_env
    write_settings(paths, idle_timeout_s=1.0)
    monkeypatch.setenv(ENV_SCAN_S, "60")
    monkeypatch.setenv(ENV_FAIL_AFTER_S, "0.3")
    handshake = start(paths)

    # As after a scan that ended well: with no request, it exits by itself.
    wait_until(lambda: lock_is_free(paths), 6.0, "the daemon stopped by itself")
    assert last_exit(paths) == handshake.instance_id
    assert not paths.daemon_pid.exists() and not paths.daemon_socket.exists()


def test_reads_work_without_daemon(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    paths = daemon_env
    attempts = tmp_path / "attempts"
    code = "import sys; open(sys.argv[1], 'a').write('x'); sys.exit(1)"
    monkeypatch.setenv(
        client.ENV_TEST_DAEMON_CMD, json.dumps([sys.executable, "-c", code, str(attempts)])
    )

    for _ in range(4):  # also once the client has given up on starting it
        ready = client.ensure_ready(paths)
        assert ready.reached is False and ready.phase is None and ready.status is None
        assert ready.warnings == []
        assert ready.error is not None and "cocomem daemon" in ready.error
        assert "\n" not in ready.error
    assert attempts.read_text() == "xxx"

    monkeypatch.setenv(client.ENV_NO_DAEMON, "1")
    client._states.pop(paths.home)  # a new client process
    ready = client.ensure_ready(paths)
    assert ready == client.Readiness(reached=False)
    assert ready.warnings == [] and ready.error is None
    assert attempts.read_text() == "xxx"


# --- supervised ----------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["setting", "environment"])
def test_supervised_client_never_starts_a_daemon(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    paths = daemon_env
    if how == "setting":
        write_settings(paths, supervised=True)
    else:
        monkeypatch.setenv("COCOMEM_DAEMON_SUPERVISED", "1")
    monkeypatch.setattr(client, "SUPERVISED_TIMEOUT_S", 1.0)

    started = time.monotonic()
    with pytest.raises(client.DaemonStartError) as failed:
        client.connect_and_handshake(paths)

    assert 1.0 <= time.monotonic() - started < 3.0
    message = str(failed.value)
    assert "supervisor" in message and "cocomem daemon uninstall" in message
    assert daemon_starts(paths) == 0
    assert not paths.daemon_pid.exists()

    ready = client.ensure_ready(paths)
    assert not ready.reached and ready.error is not None and "supervisor" in ready.error
    assert daemon_starts(paths) == 0


def test_supervised_mode(daemon_env: Paths, supervisor: Callable[..., Supervisor]) -> None:
    paths = daemon_env
    write_settings(paths, supervised=True, idle_timeout_s=1.0)
    sup = supervisor()

    first = start(paths)
    assert first.supervised is True
    time.sleep(2.5)  # well past the idle timeout
    probed = client.probe(paths)
    assert probed is not None and probed.instance_id == first.instance_id

    # A settings change: the client stops the daemon and waits for the supervisor.
    write_settings(paths, supervised=True, idle_timeout_s=1.0, disabled=("beta",))
    status = client.status(paths)

    assert status.instance_id != first.instance_id
    assert [s.name for s in status.sources] == ["alpha"]
    assert sup.starts == 2
    assert client._state_for(paths).children == []  # the client started none itself
    pid_entry = read_pid_file(paths)
    assert pid_entry is not None and pid_entry[1] == status.instance_id
    assert paths.daemon_socket.exists()
    assert daemon_pids(paths) == [pid_entry[0]]


def test_supervised_reindex_and_restart(
    daemon_env: Paths, supervisor: Callable[..., Supervisor]
) -> None:
    paths = daemon_env
    write_settings(paths, supervised=True)
    sup = supervisor(delay_s=0.0)
    first = start(paths)
    wait_live(paths)

    rebuilt = client.request_rebuild(paths)

    # The marker was written before the old daemon stopped.
    assert (paths.home / STOP_RECORD).read_text() == MARKER_PRESENT
    assert rebuilt.instance_id != first.instance_id
    assert rebuilt.store_id and rebuilt.store_id != first.store_id
    wait_live(paths)
    assert not paths.rebuild_marker.exists()
    assert paths.cocoindex_store_id.read_text().strip() == rebuilt.store_id
    assert sup.starts == 2

    again = client.restart_daemon(paths)

    assert again.instance_id != rebuilt.instance_id
    assert again.store_id == rebuilt.store_id  # a restart alone rebuilds nothing
    assert sup.starts == 3
    assert client._state_for(paths).children == []


def test_reindex_without_a_supervisor(daemon_env: Paths) -> None:
    paths = daemon_env

    # No daemon runs: one is started, and it builds the store.
    built = client.request_rebuild(paths)
    assert built.store_id
    wait_live(paths)
    assert not paths.rebuild_marker.exists()

    rebuilt = client.request_rebuild(paths)

    assert rebuilt.instance_id != built.instance_id
    assert rebuilt.store_id != built.store_id
    wait_live(paths)
    assert not paths.rebuild_marker.exists()
    assert daemon_starts(paths) == 2


def test_reindex_waits_for_a_rebuild_that_takes_long(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = daemon_env
    first = start(paths)
    wait_live(paths)
    old_store_id = raw_status(paths).store_id
    monkeypatch.setenv(ENV_STORE_CHECK_S, "1.5")

    rebuilt = client.request_rebuild(paths)

    # The daemon that rebuilds answers without a store id for a while. It is waited for;
    # it is not taken for one that missed the marker, and stopped.
    assert rebuilt.instance_id != first.instance_id
    assert rebuilt.store_id not in ("", old_store_id)
    assert daemon_starts(paths) == 2
    wait_live(paths)
    assert not paths.rebuild_marker.exists()
    assert raw_status(paths).instance_id == rebuilt.instance_id


def test_reindex_builds_the_rows_again(daemon_env: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    use_real_pipeline(monkeypatch)
    paths = daemon_env
    roots = write_settings(paths)
    write_claude_session(roots["alpha"], "aaaaaaaa-1111-4111-8111-111111111111", "alphaword")
    ready = client.ensure_ready(paths, timeout_s=60)
    assert ready.live and ready.status is not None
    wait_until(lambda: sessions_by_source(paths) == {"alpha": 1}, 20.0, "the session is indexed")
    events = client.status(paths).counts["events"]
    inode = paths.store_db.stat().st_ino

    rebuilt = client.request_rebuild(paths)

    assert rebuilt.store_id != ready.status.store_id
    assert client.ensure_ready(paths, timeout_s=60).live
    wait_until(lambda: sessions_by_source(paths) == {"alpha": 1}, 20.0, "the session is back")
    assert client.status(paths).counts["events"] == events
    assert paths.store_db.stat().st_ino == inode  # readers keep their open file
    assert not paths.rebuild_marker.exists()


# --- idle stop -----------------------------------------------------------------------------


def test_idle_stop_and_heartbeat(daemon_env: Paths) -> None:
    paths = daemon_env
    write_settings(paths, idle_timeout_s=1.5)
    handshake = start(paths)

    # Heartbeats keep it up for well over the timeout.
    for _ in range(8):
        time.sleep(0.5)
        assert client.send_heartbeat(paths) is True
    assert read_pid_file(paths) == (handshake.pid, handshake.instance_id)

    # With no request it exits by itself, in the same way as for a stop request.
    started = time.monotonic()
    wait_until(lambda: lock_is_free(paths), 5.0, "the daemon stopped by itself")
    assert time.monotonic() - started > 1.0
    assert last_exit(paths) == handshake.instance_id
    assert not paths.daemon_pid.exists() and not paths.daemon_socket.exists()

    # A heartbeat never starts a daemon.
    assert client.send_heartbeat(paths) is False
    assert daemon_starts(paths) == 1


def test_no_idle_stop_during_the_first_scan(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = daemon_env
    write_settings(paths, idle_timeout_s=1.0)
    monkeypatch.setenv(ENV_SCAN_S, "3.0")
    started = time.monotonic()
    handshake = start(paths)

    time.sleep(2.2)  # over twice the idle timeout, and the scan still runs
    assert read_pid_file(paths) == (handshake.pid, handshake.instance_id)
    assert not lock_is_free(paths)

    wait_until(lambda: lock_is_free(paths), 6.0, "the daemon stopped by itself")
    # The idle time is counted from the end of the scan.
    assert time.monotonic() - started > 3.9
    assert last_exit(paths) == handshake.instance_id


def test_idle_timeout_zero_disables_the_idle_stop(daemon_env: Paths) -> None:
    write_settings(daemon_env, idle_timeout_s=0)
    handshake = start(daemon_env)
    time.sleep(1.0)
    assert read_pid_file(daemon_env) == (handshake.pid, handshake.instance_id)
    assert not lock_is_free(daemon_env)


# --- log and output ------------------------------------------------------------------------


def test_log_is_rotated_at_start_and_holds_all_output(daemon_env: Paths) -> None:
    paths = daemon_env
    paths.daemon_log.write_bytes(b"old line\n" * (server.LOG_ROTATE_BYTES // 9 + 1))
    old_size = paths.daemon_log.stat().st_size

    handshake = start(paths)
    wait_live(paths)

    rotated = paths.daemon_log.with_name("daemon.log.1")
    assert rotated.stat().st_size == old_size
    log = paths.daemon_log.read_text()
    assert "old line" not in log
    assert f"instance={handshake.instance_id}" in log
    # What the process prints goes to the new file, not the one the client opened for it.
    assert "fake pipeline: printed to stdout" in log
    assert stat.S_IMODE(paths.daemon_log.stat().st_mode) == 0o600


def test_daemon_writes_nothing_to_its_terminal(daemon_env: Paths) -> None:
    paths = daemon_env
    child = subprocess.Popen(
        daemon_command_for(paths),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        handshake = wait_for_daemon(paths)
        wait_live(paths)
        client.stop_daemon(handshake.instance_id, paths)
        out, err = child.communicate(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()

    assert (out, err) == (b"", b"")
    assert child.returncode == 0
    assert "fake pipeline: printed to stdout" in paths.daemon_log.read_text()


def test_client_module_stays_off_the_indexing_imports() -> None:
    code = (
        "import sys\n"
        "import cocomem.daemon.client\n"
        "heavy = ('cocoindex', 'cocomem.pipeline', 'cocomem.schema')\n"
        "bad = [m for m in heavy if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_daemon_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(client.ENV_TEST_DAEMON_CMD)
    assert client.daemon_command() == [sys.executable, "-m", "cocomem", "run-daemon"]


# --- login service -------------------------------------------------------------------------


def test_launchd_plist_text(daemon_env: Paths) -> None:
    text = service.launchd_plist(
        ["/opt/py/bin/python", "-m", "cocomem", "run-daemon"],
        {"COCOMEM_DIR": "/data/co mem", "PATH": "/usr/bin:/bin"},
        daemon_env,
    )

    job = plistlib.loads(text.encode())
    assert job["Label"] == "io.cocoindex.cocomem"
    assert job["ProgramArguments"] == ["/opt/py/bin/python", "-m", "cocomem", "run-daemon"]
    assert job["KeepAlive"] is True and job["RunAtLoad"] is True
    assert job["EnvironmentVariables"] == {"COCOMEM_DIR": "/data/co mem", "PATH": "/usr/bin:/bin"}
    assert job["StandardErrorPath"] == str(daemon_env.daemon_log)
    # "Background" keeps the daemon on the efficiency cores with throttled disk I/O, and a
    # full scan then takes about four times as long. With no type it still runs below
    # ordinary processes.
    assert "ProcessType" not in job
    assert "EnvironmentVariables" not in plistlib.loads(
        service.launchd_plist(["x"], {}, daemon_env).encode()
    )


def test_systemd_unit_text() -> None:
    text = service.systemd_unit(
        ["/opt/py 3/bin/python", "-m", "cocomem", "run-daemon", "100%", "$HOME", 'a"b\\c'],
        {"COCOMEM_DIR": "/data/co mem/50%", "PATH": "/usr/bin:/bin"},
        Paths(home=Path("/data/co mem/50%")),
    )

    lines = text.splitlines()
    unit, svc, install = (lines.index(f"[{name}]") for name in ("Unit", "Service", "Install"))
    assert unit < svc < install
    # Spaces are kept by quotes; % and $ would be expanded by systemd, so they are doubled.
    assert (
        'ExecStart="/opt/py 3/bin/python" "-m" "cocomem" "run-daemon" "100%%" "$$HOME" "a\\"b\\\\c"'
    ) in lines[svc:install]
    assert 'Environment="COCOMEM_DIR=/data/co mem/50%%"' in lines[svc:install]
    assert 'Environment="PATH=/usr/bin:/bin"' in lines[svc:install]
    # This setting takes the rest of the line: no quotes, and % is doubled here too.
    assert "WorkingDirectory=/data/co mem/50%%" in lines[svc:install]
    # A daemon that cannot start is not started every second for ever.
    assert "Restart=always" in lines[svc:install]
    assert "RestartSec=5" in lines[svc:install]
    assert lines[unit:svc].count("StartLimitIntervalSec=300") == 1
    assert lines[unit:svc].count("StartLimitBurst=10") == 1
    assert "WantedBy=default.target" in lines[install:]
    assert "Environment=" not in service.systemd_unit(["x"], {}, Paths(home=Path("/x")))


def test_service_environment(monkeypatch: pytest.MonkeyPatch, daemon_env: Paths) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv(telemetry.ENV_DISABLE, raising=False)
    monkeypatch.delenv(telemetry.ENV_APPLICATION, raising=False)
    assert service.service_environment() == {
        "COCOMEM_DIR": str(daemon_env.home),
        "PATH": "/usr/bin:/bin",
    }
    monkeypatch.delenv(ENV_DIR)
    assert service.service_environment() == {"PATH": "/usr/bin:/bin"}
    assert service.service_command() == [sys.executable, "-m", "cocomem", "run-daemon"]

    # A login service does not get the user's shell environment: the opt-out from
    # CocoIndex's usage events, and a tag the user chose, reach its daemon this way.
    monkeypatch.setenv(telemetry.ENV_DISABLE, "1")
    monkeypatch.setenv(telemetry.ENV_APPLICATION, "my-tag")
    assert service.service_environment() == {
        "PATH": "/usr/bin:/bin",
        "COCOINDEX_DISABLE_USAGE_TRACKING": "1",
        "COCOINDEX_APPLICATION_FOR_TRACKING": "my-tag",
    }
    monkeypatch.setenv(telemetry.ENV_DISABLE, "")  # empty is not set, for CocoIndex too
    assert telemetry.ENV_DISABLE not in service.service_environment()


def test_a_daemon_the_client_starts_gets_the_callers_usage_event_settings(
    cocomem_home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The client starts the daemon with its own environment, so a user's opt-out reaches
    # it from whichever command or agent starts it.
    out = tmp_path / "environ.json"
    dump = f"import json, os; open({str(out)!r}, 'w').write(json.dumps(dict(os.environ)))"
    monkeypatch.setenv(client.ENV_TEST_DAEMON_CMD, json.dumps([sys.executable, "-c", dump]))
    monkeypatch.setenv(telemetry.ENV_DISABLE, "1")
    monkeypatch.setenv(telemetry.ENV_APPLICATION, "my-tag")
    try:
        child = client._spawn(cocomem_home, client._state_for(cocomem_home))
        assert child.wait(timeout=30) == 0
    finally:
        client._states.pop(cocomem_home.home, None)
    environ = json.loads(out.read_text())
    assert environ["COCOINDEX_DISABLE_USAGE_TRACKING"] == "1"
    assert environ["COCOINDEX_APPLICATION_FOR_TRACKING"] == "my-tag"


class FakeServiceManager:
    """Stands in for launchctl and systemctl: records the calls, and runs none.

    It keeps what launchd would: whether the agent is loaded, and for how many more
    ``launchctl print`` calls an agent that was booted out is still found.
    """

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.loaded = False
        self.slow_unload = 0  # print calls that still find the agent after a bootout
        self.refuses = "no plist has this text"  # bootstrap fails for a plist with it
        self.bootstrapped: list[str] = []  # the text of each plist that was loaded
        self._still_found = 0

    def run(self, command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(command)
        code = self._launchctl(command) if command[0] == "launchctl" else 0
        return subprocess.CompletedProcess(command, code, "", "it failed" if code else "")

    def _launchctl(self, command: list[str]) -> int:
        verb = command[1]
        if verb == "bootout":
            was_loaded, self.loaded = self.loaded, False
            if was_loaded:
                self._still_found = self.slow_unload
            return 0 if was_loaded else 3
        if verb == "print":
            if self._still_found > 0:
                self._still_found -= 1
                return 0
            return 0 if self.loaded else 113
        assert verb == "bootstrap", command
        text = Path(command[3]).read_text()
        if self.loaded or self._still_found > 0 or self.refuses in text:
            return 5  # launchd refuses a label that it still knows
        self.loaded = True
        self.bootstrapped.append(text)
        return 0

    def verbs(self) -> list[str]:
        return [c[1] if c[0] == "launchctl" else c[2] for c in self.calls]


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch) -> FakeServiceManager:
    """Replace ``subprocess`` as service.py sees it. Every other module keeps the real one."""
    fake = FakeServiceManager()
    monkeypatch.setattr(
        service,
        "subprocess",
        types.SimpleNamespace(run=fake.run, CompletedProcess=subprocess.CompletedProcess),
    )
    monkeypatch.setattr(service, "_UNLOAD_POLL_S", 0.001)
    return fake


def test_install_and_uninstall_launchd_service(
    daemon: RunningDaemon, monkeypatch: pytest.MonkeyPatch, manager: FakeServiceManager
) -> None:
    paths = daemon.paths
    monkeypatch.setattr(service, "_platform", lambda: "darwin")
    target = f"gui/{os.getuid()}/io.cocoindex.cocomem"
    assert service.service_installed() is False

    lines = service.install_service(paths)

    unit = Path.home() / "Library/LaunchAgents/io.cocoindex.cocomem.plist"
    assert lines[0] == f"Wrote {unit}" and "io.cocoindex.cocomem" in lines[1]
    assert service.service_installed() is True
    job = plistlib.loads(unit.read_bytes())
    assert job["ProgramArguments"] == [sys.executable, "-m", "cocomem", "run-daemon"]
    assert job["EnvironmentVariables"]["COCOMEM_DIR"] == str(paths.home)
    assert manager.calls == [
        ["launchctl", "bootout", target],
        ["launchctl", "print", target],
        ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(unit)],
    ]
    assert manager.loaded
    assert load_settings(paths).daemon.supervised is True
    # The running daemon was stopped, for the service to start its own.
    assert lock_is_free(paths) and not paths.daemon_pid.exists()

    manager.calls.clear()
    assert service.uninstall_service(paths)[0] == f"Removed {unit}"

    assert manager.calls == [["launchctl", "bootout", target]]
    assert not unit.exists() and service.service_installed() is False
    assert load_settings(paths).daemon.supervised is False
    assert service.uninstall_service(paths) == ["The login service was not installed."]


def test_reinstall_waits_until_launchd_has_unloaded_the_agent(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, manager: FakeServiceManager
) -> None:
    paths = daemon_env
    monkeypatch.setattr(service, "_platform", lambda: "darwin")
    service.install_service(paths)
    manager.calls.clear()
    manager.slow_unload = 3  # launchd still knows the agent for a moment after bootout

    service.install_service(paths)

    # A bootstrap right after the bootout would have been refused.
    assert manager.verbs() == ["bootout", "print", "print", "print", "print", "bootstrap"]
    assert manager.loaded and len(manager.bootstrapped) == 2
    assert load_settings(paths).daemon.supervised is True


def test_install_and_uninstall_systemd_service(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, manager: FakeServiceManager
) -> None:
    paths = daemon_env
    monkeypatch.setattr(service, "_platform", lambda: "linux")

    lines = service.install_service(paths)

    unit = Path.home() / ".config/systemd/user/cocomem.service"
    assert lines[0] == f"Wrote {unit}" and "cocomem.service" in lines[1]
    assert "Restart=always" in unit.read_text()
    assert manager.calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "cocomem.service"],
    ]
    assert load_settings(paths).daemon.supervised is True

    manager.calls.clear()
    assert service.uninstall_service(paths)[0] == f"Removed {unit}"

    assert manager.calls == [
        ["systemctl", "--user", "disable", "--now", "cocomem.service"],
        ["systemctl", "--user", "daemon-reload"],
    ]
    assert not unit.exists()
    assert load_settings(paths).daemon.supervised is False


def test_install_that_fails_to_load_leaves_nothing(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, manager: FakeServiceManager
) -> None:
    paths = daemon_env
    monkeypatch.setattr(service, "_platform", lambda: "darwin")
    manager.refuses = "run-daemon"  # every plist that install writes

    with pytest.raises(service.ServiceError, match="it failed") as failed:
        service.install_service(paths)

    assert "No login service is installed." in str(failed.value)
    assert manager.verbs() == ["bootout", "print", "bootstrap", "bootout"]
    # Supervised with no service would leave every client waiting for a daemon.
    assert load_settings(paths).daemon.supervised is False
    assert service.service_installed() is False
    assert not manager.loaded


def test_reinstall_that_fails_puts_the_earlier_service_back(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, manager: FakeServiceManager
) -> None:
    paths = daemon_env
    monkeypatch.setattr(service, "_platform", lambda: "darwin")
    # A service that works, installed by an earlier cocomem at another place.
    unit = service.launchd_plist_path()
    earlier = service.launchd_plist(["/earlier/python", "-m", "cocomem", "old-daemon"], {}, paths)
    unit.parent.mkdir(parents=True)
    unit.write_text(earlier)
    manager.loaded = True
    settings = load_settings(paths)
    settings.daemon.supervised = True
    save_settings(paths, settings)
    manager.refuses = "run-daemon"  # the plist of this install, not the earlier one

    with pytest.raises(service.ServiceError, match="it failed") as failed:
        service.install_service(paths)

    assert "was put back and runs again" in str(failed.value)
    assert unit.read_text() == earlier
    assert manager.loaded and manager.bootstrapped == [earlier]
    assert manager.verbs() == [
        *["bootout", "print", "bootstrap"],  # the new one: refused
        *["bootout", "print", "bootstrap"],  # the earlier one again
    ]
    assert load_settings(paths).daemon.supervised is True


def test_reinstall_fails_when_the_earlier_agent_does_not_unload(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, manager: FakeServiceManager
) -> None:
    paths = daemon_env
    monkeypatch.setattr(service, "_platform", lambda: "darwin")
    monkeypatch.setattr(service, "_UNLOAD_TIMEOUT_S", 0.05)
    service.install_service(paths)
    earlier = service.launchd_plist_path().read_text()
    manager.slow_unload = 10**9  # launchd never lets go of it

    started = time.monotonic()
    with pytest.raises(service.ServiceError, match="did not unload") as failed:
        service.install_service(paths)

    assert time.monotonic() - started < 5.0
    assert "bootstrap" not in manager.verbs()[3:]  # nothing was loaded over it
    assert "was put back, but it could not be loaded again" in str(failed.value)
    assert service.launchd_plist_path().read_text() == earlier
    assert load_settings(paths).daemon.supervised is True
