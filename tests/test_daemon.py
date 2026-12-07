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
import sysconfig
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from cocomem import __version__, schema
from cocomem.daemon import client, protocol, server, service
from cocomem.paths import ENV_DIR, Paths, get_paths
from cocomem.settings import load_settings
from daemon_helpers import (
    ENV_CRASH_AFTER_S,
    ENV_FACTORY_S,
    ENV_SCAN_S,
    ENV_STOP_HANGS,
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
    monkeypatch.delenv(server.ENV_TEST_PIPELINE)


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
    short_tmp = Path(tempfile.mkdtemp(prefix="cocomem-test-", dir="/tmp")).resolve()
    monkeypatch.setenv("TMPDIR", str(short_tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(short_tmp))
    monkeypatch.setenv(ENV_DIR, str(tmp_path / ("d" * 60) / ("e" * 60) / "cocomem"))
    paths = get_paths()
    paths.ensure()
    configure_daemon_env(paths, monkeypatch)
    write_settings(paths)
    try:
        assert len(str(paths.home / "daemon.sock")) > 104
        assert (
            paths.daemon_socket.parent == paths.runtime_dir == short_tmp / f"cocomem-{os.getuid()}"
        )

        handshake = start(paths)

        assert stat.S_ISSOCK(paths.daemon_socket.stat().st_mode)
        assert not (paths.home / "daemon.sock").exists()
        assert stat.S_IMODE(paths.runtime_dir.stat().st_mode) == 0o700
        assert client.status(paths).instance_id == handshake.instance_id

        client.stop_daemon(paths=paths)
        assert not paths.daemon_socket.exists()
    finally:
        leave_no_process(paths)
        for leftover in sorted(short_tmp.rglob("*"), reverse=True):
            leftover.rmdir() if leftover.is_dir() else leftover.unlink()
        short_tmp.rmdir()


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
    assert paths.last_exit.read_text().strip() == handshake.instance_id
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
    assert paths.last_exit.read_text().strip() == handshake.instance_id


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
    assert paths.last_exit.read_text().strip() == daemon.instance_id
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
    monkeypatch.setattr(client, "STOP_GRACE_S", 3.0)
    # A holds the lock and the pid file, and does not answer a Stop.
    a = spawn_silent_daemon(paths, "instance-a")
    assert client._instance_gone(paths, "instance-a") is False
    stopper = threading.Thread(target=client.stop_daemon, args=("instance-a", paths))
    stopper.start()
    time.sleep(0.3)
    assert stopper.is_alive()

    # B replaces A while the client waits for A to go.
    a.kill()
    a.wait()
    spawn_daemon(paths)
    b = wait_for_daemon(paths)
    stopper.join(timeout=5)

    assert not stopper.is_alive()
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
    spawn_daemon(paths, **{server.ENV_TEST_VERSION: "0.0.0+other"})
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
    spawn_daemon(paths, **{server.ENV_TEST_VERSION: "0.0.0+other"})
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
    assert paths.last_exit.read_text().strip() == handshake.instance_id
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
    assert paths.last_exit.read_text().strip() == handshake.instance_id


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


def test_free_threaded_python_is_reported(daemon: RunningDaemon) -> None:
    free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    assert (server.FREE_THREADED_WARNING in daemon.handshake.warnings) == free_threaded
    assert (server.FREE_THREADED_WARNING in paths_log(daemon.paths)) == free_threaded
    assert (server.FREE_THREADED_WARNING in client.take_warnings(daemon.paths)) == free_threaded


def paths_log(paths: Paths) -> str:
    return paths.daemon_log.read_text()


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
    assert "EnvironmentVariables" not in plistlib.loads(
        service.launchd_plist(["x"], {}, daemon_env).encode()
    )


def test_systemd_unit_text(daemon_env: Paths) -> None:
    text = service.systemd_unit(
        ["/opt/py 3/bin/python", "-m", "cocomem", "run-daemon"],
        {"COCOMEM_DIR": "/data/co mem"},
        daemon_env,
    )

    lines = text.splitlines()
    assert 'ExecStart="/opt/py 3/bin/python" "-m" "cocomem" "run-daemon"' in lines
    assert "Restart=always" in lines
    assert 'Environment="COCOMEM_DIR=/data/co mem"' in lines
    assert "WantedBy=default.target" in lines
    assert lines.index("[Unit]") < lines.index("[Service]") < lines.index("[Install]")
    assert "Environment=" not in service.systemd_unit(["x"], {}, daemon_env)


def test_service_environment(monkeypatch: pytest.MonkeyPatch, daemon_env: Paths) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert service.service_environment() == {
        "COCOMEM_DIR": str(daemon_env.home),
        "PATH": "/usr/bin:/bin",
    }
    monkeypatch.delenv(ENV_DIR)
    assert service.service_environment() == {"PATH": "/usr/bin:/bin"}
    assert service.service_command() == [sys.executable, "-m", "cocomem", "run-daemon"]


@pytest.fixture
def service_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record the launchctl and systemctl calls, and run none."""
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        failed = any("fail-to-load" in part for part in command)
        return subprocess.CompletedProcess(command, 5 if failed else 0, "", "it failed")

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    return calls


def test_install_and_uninstall_launchd_service(
    daemon: RunningDaemon, monkeypatch: pytest.MonkeyPatch, service_calls: list[list[str]]
) -> None:
    paths = daemon.paths
    monkeypatch.setattr(service, "_platform", lambda: "darwin")
    domain = f"gui/{os.getuid()}"
    assert service.service_installed() is False

    lines = service.install_service(paths)

    unit = Path.home() / "Library/LaunchAgents/io.cocoindex.cocomem.plist"
    assert lines[0] == f"Wrote {unit}" and "io.cocoindex.cocomem" in lines[1]
    assert service.service_installed() is True
    job = plistlib.loads(unit.read_bytes())
    assert job["ProgramArguments"] == [sys.executable, "-m", "cocomem", "run-daemon"]
    assert job["EnvironmentVariables"]["COCOMEM_DIR"] == str(paths.home)
    assert service_calls == [
        ["launchctl", "bootout", f"{domain}/io.cocoindex.cocomem"],
        ["launchctl", "bootstrap", domain, str(unit)],
    ]
    assert load_settings(paths).daemon.supervised is True
    # The running daemon was stopped, for the service to start its own.
    assert lock_is_free(paths) and not paths.daemon_pid.exists()

    service_calls.clear()
    assert service.uninstall_service(paths)[0] == f"Removed {unit}"

    assert service_calls == [["launchctl", "bootout", f"{domain}/io.cocoindex.cocomem"]]
    assert not unit.exists() and service.service_installed() is False
    assert load_settings(paths).daemon.supervised is False
    assert service.uninstall_service(paths) == ["The login service was not installed."]


def test_install_and_uninstall_systemd_service(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, service_calls: list[list[str]]
) -> None:
    paths = daemon_env
    monkeypatch.setattr(service, "_platform", lambda: "linux")

    lines = service.install_service(paths)

    unit = Path.home() / ".config/systemd/user/cocomem.service"
    assert lines[0] == f"Wrote {unit}" and "cocomem.service" in lines[1]
    assert "Restart=always" in unit.read_text()
    assert service_calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "cocomem.service"],
    ]
    assert load_settings(paths).daemon.supervised is True

    service_calls.clear()
    assert service.uninstall_service(paths)[0] == f"Removed {unit}"

    assert service_calls == [
        ["systemctl", "--user", "disable", "--now", "cocomem.service"],
        ["systemctl", "--user", "daemon-reload"],
    ]
    assert not unit.exists()
    assert load_settings(paths).daemon.supervised is False


def test_install_that_fails_to_load_leaves_nothing(
    daemon_env: Paths, monkeypatch: pytest.MonkeyPatch, service_calls: list[list[str]]
) -> None:
    paths = daemon_env
    monkeypatch.setattr(service, "_platform", lambda: "darwin")
    monkeypatch.setattr(
        service, "launchd_plist_path", lambda: Path.home() / "fail-to-load" / "agent.plist"
    )

    with pytest.raises(service.ServiceError, match="it failed"):
        service.install_service(paths)

    # Supervised with no service would leave every client waiting for a daemon.
    assert load_settings(paths).daemon.supervised is False
    assert service.service_installed() is False
