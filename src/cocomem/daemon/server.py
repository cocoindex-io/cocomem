"""The cocomem daemon: the one process that writes ``store.db``.

It holds ``daemon.lock`` for its whole life, answers clients on a Unix socket, and runs the
pipeline. One connection carries a handshake, one request and its response.

The asyncio loop runs on the main thread, so signal handlers can be registered on it. A
separate thread accepts connections and hands each to the loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import fcntl
import importlib
import logging
import os
import secrets
import selectors
import signal
import socket
import sqlite3
import struct
import sys
import sysconfig
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import msgspec

from cocomem import __version__, schema
from cocomem.daemon import protocol
from cocomem.paths import FILE_MODE, Paths, get_paths, secure_file, write_private
from cocomem.settings import (
    NotSetUpError,
    Settings,
    SettingsError,
    SourceSpec,
    is_supervised,
    load_settings,
    settings_mtime_us,
)

log = logging.getLogger("cocomem.daemon")

# Set only by tests: "<module>:<factory>" replaces the pipeline, and a version string
# replaces the version this daemon reports.
ENV_TEST_PIPELINE = "COCOMEM_TEST_PIPELINE"
ENV_TEST_VERSION = "COCOMEM_TEST_VERSION"

LOG_ROTATE_BYTES = 5 * 1024 * 1024
DEFAULT_IDLE_TIMEOUT_MINUTES = 180.0

# A client holds daemon.lock for an instant when it checks whether a daemon is alive. That
# is not another daemon, so try a few times before giving up. Kept short: a daemon that
# waits here would take over when the running one is stopped.
_LOCK_RETRY_S = 0.05
_CLIENT_TIMEOUT_S = 30.0  # for a client to send its handshake, and then its request
_MAX_WAIT_READY_S = 3600.0
_MAX_FRAME_BYTES = 1 << 20
_PIPELINE_STOP_S = 2.5
_ACCEPT_JOIN_S = 2.0

FREE_THREADED_WARNING = (
    "This Python is a free-threaded build, on which indexing is about 30 times slower "
    "(cocoindex issue #2898). Install cocomem on a standard Python build."
)


class PipelineLike(Protocol):
    """What the daemon needs from the pipeline."""

    @property
    def sources(self) -> tuple[SourceSpec, ...]: ...

    @property
    def phase(self) -> str: ...

    async def start(self) -> None: ...

    async def wait_ready(self, timeout_s: float) -> bool: ...

    async def stop(self) -> None: ...

    def recent_errors(self) -> list[str]: ...

    def source_errors(self) -> dict[str, str]: ...

    def stats(self) -> dict[str, Any]: ...


PipelineFactory = Callable[[Paths, Settings], PipelineLike]


def default_pipeline_factory(paths: Paths, settings: Settings) -> PipelineLike:
    # Imported here: cocoindex is slow to import, and the socket is bound before this runs.
    from cocomem.pipeline import Pipeline

    pipeline: PipelineLike = Pipeline(paths, settings)
    return pipeline


def _configured_pipeline_factory(paths: Paths, settings: Settings) -> PipelineLike:
    spec = os.environ.get(ENV_TEST_PIPELINE)
    if not spec:
        return default_pipeline_factory(paths, settings)
    module_name, _, attr = spec.partition(":")
    factory: PipelineFactory = getattr(importlib.import_module(module_name), attr)
    return factory(paths, settings)


def daemon_version() -> str:
    return os.environ.get(ENV_TEST_VERSION) or __version__


def run_daemon(paths: Paths | None = None, pipeline_factory: PipelineFactory | None = None) -> None:
    """Run the daemon until it is stopped. The body of ``cocomem run-daemon``.

    Returns at once, for exit status 0, when another daemon holds ``daemon.lock``. On the
    main thread it otherwise never returns: it ends the process when the daemon stops.
    """
    os.umask(0o077)
    paths = paths or get_paths()
    paths.ensure()
    lock_fd = _take_daemon_lock(paths)
    if lock_fd is None:
        _append_log_line(paths, "another daemon holds daemon.lock; this one exits")
        return

    on_main_thread = threading.current_thread() is threading.main_thread()
    code = 1
    try:
        # The pid file comes right after the lock, so the two always name the same daemon.
        instance_id = secrets.token_hex(8)
        write_private(paths.daemon_pid, _pid_text(instance_id))
        _set_up_logging(paths, redirect_output=on_main_thread)
        factory = pipeline_factory or _configured_pipeline_factory
        code = _Daemon(paths, factory, instance_id).run()
    except Exception:
        log.exception("the daemon failed")
    finally:
        logging.shutdown()
        _flush_output()
        if on_main_thread:
            # Interpreter shutdown can wait for ever on a worker thread that is stuck.
            # Everything is already cleaned up, and the exit releases daemon.lock.
            os._exit(code)
        os.close(lock_fd)


def _flush_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:  # None when the descriptor was closed at start
            with contextlib.suppress(OSError, ValueError):
                stream.flush()


def _pid_text(instance_id: str) -> str:
    return f"{os.getpid()} {instance_id}\n"


def _take_daemon_lock(paths: Paths) -> int | None:
    """Take the exclusive lock that a daemon holds for its whole life. None when it is held."""
    fd = os.open(paths.daemon_lock, os.O_RDWR | os.O_CREAT, FILE_MODE)
    deadline = time.monotonic() + _LOCK_RETRY_S
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.01)


def _append_log_line(paths: Paths, message: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"{stamp} INFO cocomem.daemon: [pid {os.getpid()}] {message}\n"
    with contextlib.suppress(OSError):
        fd = os.open(paths.daemon_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)


def _set_up_logging(paths: Paths, *, redirect_output: bool) -> None:
    """Send the log, and everything the process prints, to ``daemon.log``.

    Called only by the daemon that holds the lock, so a daemon that loses the start race
    never rotates the log of the one that runs.
    """
    log_path = paths.daemon_log
    with contextlib.suppress(FileNotFoundError):
        if log_path.stat().st_size > LOG_ROTATE_BYTES:
            os.replace(log_path, log_path.with_name(log_path.name + ".1"))
    fd = os.open(log_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
    try:
        secure_file(log_path)
        if redirect_output:
            # The file descriptors given at start may point at a terminal, or at the log
            # file that was just rotated away.
            _flush_output()
            os.dup2(fd, 1)
            os.dup2(fd, 2)
    finally:
        os.close(fd)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_path, mode="a", encoding="utf-8")],
        force=True,
    )
    if redirect_output:
        faulthandler.enable()


async def _read_frame(reader: asyncio.StreamReader) -> bytes:
    """Read one message in the framing of ``multiprocessing.connection``."""
    (size,) = struct.unpack("!i", await reader.readexactly(4))
    if size == -1:
        (size,) = struct.unpack("!Q", await reader.readexactly(8))
    if not 0 <= size <= _MAX_FRAME_BYTES:
        raise ValueError(f"a message of {size} bytes is not accepted")
    return await reader.readexactly(size)


def _frame(data: bytes) -> bytes:
    return struct.pack("!i", len(data)) + data


def _read_counts(store_db: Path) -> dict[str, int]:
    """Rows in each table, read through a read-only connection. Empty when unreadable."""
    counts: dict[str, int] = {}
    try:
        conn = sqlite3.connect(f"file:{quote(str(store_db))}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return counts
    try:
        existing = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        for table in schema.TABLES:
            # A table that the pipeline has not created yet holds nothing.
            counts[table.name] = (
                conn.execute(f"SELECT count(*) FROM {table.name}").fetchone()[0]
                if table.name in existing
                else 0
            )
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return counts


def _read_store_id(store_db: Path) -> str:
    try:
        conn = sqlite3.connect(f"file:{quote(str(store_db))}?mode=ro", uri=True, timeout=1.0)
    except sqlite3.Error:
        return ""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'store_id'").fetchone()
        return str(row[0]) if row else ""
    except sqlite3.Error:
        return ""
    finally:
        conn.close()


class _Daemon:
    def __init__(self, paths: Paths, pipeline_factory: PipelineFactory, instance_id: str) -> None:
        self._paths = paths
        self._pipeline_factory = pipeline_factory
        self._instance_id = instance_id
        self._pid_text = _pid_text(instance_id)
        self._version = daemon_version()
        self._warnings: list[str] = []

        self._settings: Settings | None = None
        self._settings_problem: str | None = None
        self._settings_mtime_us: int | None = None
        self._supervised = False
        self._idle_timeout_s = DEFAULT_IDLE_TIMEOUT_MINUTES * 60
        self._store_state: schema.StoreState | None = None
        self._store_id = ""

        self._pipeline: PipelineLike | None = None
        self._pipeline_started = False

        self._listener: socket.socket | None = None
        self._socket_identity: tuple[int, int] | None = None
        self._wake_r = -1
        self._wake_w = -1
        self._accept_thread: threading.Thread | None = None
        # Read by the accept thread, so it is a threading.Event.
        self._closing = threading.Event()

        # The rest is touched only on the loop.
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = asyncio.Event()
        self._live = asyncio.Event()
        self._stop_reason: str | None = None
        self._exit_marked = False
        self._exit_code = 0
        self._handlers: set[asyncio.Task[None]] = set()
        self._background: list[asyncio.Task[None]] = []
        self._last_activity = time.monotonic()

    # --- life ----------------------------------------------------------------------------

    def run(self) -> int:
        log.info(
            "cocomem daemon %s starting: pid=%d instance=%s home=%s",
            self._version,
            os.getpid(),
            self._instance_id,
            self._paths.home,
        )
        if sysconfig.get_config_var("Py_GIL_DISABLED"):
            self._warnings.append(FREE_THREADED_WARNING)
            log.warning(FREE_THREADED_WARNING)
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(self._main())
        finally:
            loop.close()

    async def _main(self) -> int:
        loop = asyncio.get_running_loop()
        self._loop = loop
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            # Not possible off the main thread, which is how a test may run the daemon.
            with contextlib.suppress(RuntimeError, ValueError, NotImplementedError):
                loop.add_signal_handler(sig, self._request_stop, f"signal {sig.name}")
        try:
            self._load_settings()
            self._check_store()
            self._listen()
            self._background.append(loop.create_task(self._start_pipeline()))
            self._background.append(loop.create_task(self._idle_loop()))
            await self._stop.wait()
        except Exception:
            log.exception("the daemon could not start")
            self._exit_code = 1
        try:
            await self._shut_down()
        except Exception:
            log.exception("the stop sequence failed")
            self._exit_code = 1
            self._remove_own_files()
        return self._exit_code

    def _load_settings(self) -> None:
        # The mtime is read first: a change that lands while the file is being read is then
        # still seen by the next client as a difference.
        self._settings_mtime_us = settings_mtime_us(self._paths)
        try:
            self._settings = load_settings(self._paths)
        except NotSetUpError as e:
            self._settings_problem = str(e)
        except SettingsError as e:
            self._settings_problem = f"settings.yml is not valid, so nothing is indexed: {e}"
        if self._settings is not None:
            self._idle_timeout_s = self._settings.daemon.idle_timeout_minutes * 60
        else:
            # Stay up and index nothing: the next client sees the settings change and
            # restarts this daemon. Exiting would make a supervisor start it in a loop.
            log.warning("%s", self._settings_problem)
            self._warnings.append(str(self._settings_problem))
        self._supervised = is_supervised(self._settings)
        log.info(
            "settings loaded: sources=%s supervised=%s idle_timeout_s=%s",
            [s.name for s in self._settings.enabled_specs()] if self._settings else [],
            self._supervised,
            self._idle_timeout_s,
        )

    def _check_store(self) -> None:
        if self._settings is None:
            self._store_id = _read_store_id(self._paths.store_db)
            return
        self._store_state = schema.ensure_store(self._paths)
        self._store_id = self._store_state.store_id
        if self._store_state.rebuilt:
            reason = ""
            with contextlib.suppress(OSError):
                reason = self._paths.rebuild_marker.read_text(encoding="utf-8").strip()
            log.info("the index is rebuilt from the session files: %s", reason or "no reason given")

    def _listen(self) -> None:
        path = str(self._paths.daemon_socket)
        # This daemon holds the lock, so a socket file here is left over from a dead one.
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(path)
            listener.listen(128)
            listener.setblocking(False)
            st = os.stat(path)
        except OSError:
            listener.close()
            raise
        self._listener = listener
        self._socket_identity = (st.st_dev, st.st_ino)
        self._wake_r, self._wake_w = os.pipe()
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name="cocomem-accept", daemon=True
        )
        self._accept_thread.start()
        log.info("listening on %s", path)

    async def _start_pipeline(self) -> None:
        try:
            if self._settings is None or self._store_state is None:
                self._live.set()
                return
            loop = asyncio.get_running_loop()
            self._pipeline = await loop.run_in_executor(
                None, self._pipeline_factory, self._paths, self._settings
            )
            await self._pipeline.start()
            schema.finish_store(self._paths, self._store_state)
            self._pipeline_started = True
            log.info("the first scan started")
            while not await self._pipeline.wait_ready(_MAX_WAIT_READY_S):
                pass
            # The idle clock starts when the scan ends, not when the last client left.
            self._touch()
            self._live.set()
            log.info("the first scan is done; the index is live")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the pipeline could not start")
            self._exit_code = 1
            self._stop.set()

    async def _idle_loop(self) -> None:
        if self._supervised or self._idle_timeout_s <= 0:
            return
        await self._live.wait()
        while True:
            remaining = self._idle_timeout_s - (time.monotonic() - self._last_activity)
            if remaining <= 0 and not self._handlers:
                log.info("no client request for %.0f s", self._idle_timeout_s)
                self._request_stop("idle")
                return
            await asyncio.sleep(max(remaining, 0.05) if remaining > 0 else 0.2)

    def _touch(self) -> None:
        self._last_activity = time.monotonic()

    # --- stopping ------------------------------------------------------------------------

    def _mark_exit(self) -> None:
        """Record that this exit is intended. Its absence is how a client sees a crash."""
        if self._exit_marked:
            return
        self._exit_marked = True
        try:
            write_private(self._paths.last_exit, self._instance_id + "\n")
        except OSError:
            log.exception("could not write %s", self._paths.last_exit)

    def _request_stop(self, reason: str) -> None:
        if self._stop_reason is not None:
            return
        self._stop_reason = reason
        log.info("stopping: %s", reason)
        self._mark_exit()
        self._stop.set()

    async def _shut_down(self) -> None:
        # The exit marker is already written when the stop was asked for. From here: stop
        # accepting, join the accept thread, cancel everything on the loop, stop the
        # pipeline, then remove the socket and, last, the pid file.
        self._closing.set()
        if self._listener is not None:
            os.write(self._wake_w, b"x")
            # shutdown() wakes a blocked accept on Linux; macOS refuses it on a listener.
            with contextlib.suppress(OSError):
                self._listener.shutdown(socket.SHUT_RDWR)
            self._listener.close()
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=_ACCEPT_JOIN_S)
            if self._accept_thread.is_alive():
                log.warning("the accept thread did not stop")
            else:
                os.close(self._wake_r)
                os.close(self._wake_w)

        tasks = [*self._handlers, *self._background]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        if self._pipeline is not None:
            stopping = asyncio.ensure_future(self._pipeline.stop())
            _done, pending = await asyncio.wait({stopping}, timeout=_PIPELINE_STOP_S)
            if pending:
                log.warning("the pipeline did not stop in %.1f s", _PIPELINE_STOP_S)
            elif not stopping.cancelled() and stopping.exception() is not None:
                log.error("the pipeline failed to stop: %r", stopping.exception())

        self._remove_own_files()
        log.info("stopped (%s)", self._stop_reason or "failure")

    def _remove_own_files(self) -> None:
        """Remove the socket, then the pid file, and only while they are this daemon's."""
        if self._socket_identity is not None:
            sock_path = self._paths.daemon_socket
            with contextlib.suppress(OSError):
                st = os.stat(sock_path)
                if (st.st_dev, st.st_ino) == self._socket_identity:
                    os.unlink(sock_path)
        with contextlib.suppress(OSError):
            if self._paths.daemon_pid.read_text(encoding="utf-8") == self._pid_text:
                self._paths.daemon_pid.unlink()

    # --- connections ---------------------------------------------------------------------

    def _accept_loop(self) -> None:
        listener, loop = self._listener, self._loop
        assert listener is not None and loop is not None
        selector = selectors.DefaultSelector()
        try:
            selector.register(listener, selectors.EVENT_READ)
            selector.register(self._wake_r, selectors.EVENT_READ)
            while not self._closing.is_set():
                selector.select()
                if self._closing.is_set():
                    break
                try:
                    conn, _addr = listener.accept()
                except (BlockingIOError, InterruptedError):
                    continue
                try:
                    loop.call_soon_threadsafe(self._spawn_handler, conn)
                except RuntimeError:  # the loop is closed
                    conn.close()
                    break
        except (OSError, ValueError):
            if not self._closing.is_set():
                log.exception("the accept thread failed")
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._accept_failed)
        finally:
            selector.close()

    def _accept_failed(self) -> None:
        # A daemon that cannot accept is of no use; exit without the marker, as a crash.
        self._exit_code = 1
        self._stop.set()

    def _spawn_handler(self, conn: socket.socket) -> None:
        if self._closing.is_set() or self._loop is None:
            conn.close()
            return
        self._touch()
        task = self._loop.create_task(self._handle(conn))
        self._handlers.add(task)
        task.add_done_callback(self._handler_done)

    def _handler_done(self, task: asyncio.Task[None]) -> None:
        self._handlers.discard(task)
        self._touch()

    async def _handle(self, conn: socket.socket) -> None:
        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.open_unix_connection(sock=conn)
            hello = await self._read_request(reader)
            if not isinstance(hello, protocol.Handshake):
                await self._send(writer, protocol.Error("the first message must be a handshake"))
                return
            await self._send(
                writer,
                protocol.HandshakeOk(
                    version=self._version,
                    pid=os.getpid(),
                    instance_id=self._instance_id,
                    store_id=self._store_id,
                    settings_mtime_us=self._settings_mtime_us,
                    supervised=self._supervised,
                    warnings=list(self._warnings),
                ),
            )
            request = await self._read_request(reader)
            if isinstance(request, protocol.Stop) and request.instance_id == self._instance_id:
                self._mark_exit()
                try:
                    await self._send(writer, protocol.Ok())
                finally:
                    self._request_stop("stop request")
                return
            await self._send(writer, await self._respond(request))
        except (asyncio.IncompleteReadError, TimeoutError, OSError):
            pass  # the client went away, or sent nothing
        except (msgspec.DecodeError, ValueError) as e:
            if writer is not None:
                with contextlib.suppress(OSError):
                    await self._send(writer, protocol.Error(f"the request was not understood: {e}"))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("a request failed")
            if writer is not None:
                with contextlib.suppress(OSError):
                    await self._send(writer, protocol.Error(f"{type(e).__name__}: {e}"))
        finally:
            if writer is not None:
                writer.close()
            else:
                conn.close()

    async def _read_request(self, reader: asyncio.StreamReader) -> protocol.Request:
        data = await asyncio.wait_for(_read_frame(reader), _CLIENT_TIMEOUT_S)
        return protocol.decode_request(data)

    async def _send(self, writer: asyncio.StreamWriter, message: protocol.Response) -> None:
        writer.write(_frame(protocol.encode(message)))
        await writer.drain()

    async def _respond(self, request: protocol.Request) -> protocol.Response:
        if isinstance(request, protocol.Status):
            return await self._status()
        if isinstance(request, protocol.WaitReady):
            timeout_s = min(max(request.timeout_s, 0.0), _MAX_WAIT_READY_S)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._live.wait(), timeout_s)
            return await self._status()
        if isinstance(request, protocol.Heartbeat):
            return protocol.Ok()
        if isinstance(request, protocol.Stop):
            return protocol.WrongInstance(instance_id=self._instance_id)
        return protocol.Error("only one handshake is expected on a connection")

    def _phase(self) -> str:
        if self._settings is None:
            return str(protocol.PHASE_LIVE)  # nothing to scan
        if self._pipeline is None or not self._pipeline_started:
            return str(protocol.PHASE_STARTING)
        return self._pipeline.phase

    async def _status(self) -> protocol.StatusOk:
        loop = asyncio.get_running_loop()
        counts = await loop.run_in_executor(None, _read_counts, self._paths.store_db)
        pipeline = self._pipeline if self._pipeline_started else None
        errors: list[str] = [self._settings_problem] if self._settings_problem else []
        source_errors: dict[str, str] = {}
        stats: dict[str, Any] = {}
        specs: tuple[SourceSpec, ...] = ()
        if pipeline is not None:
            specs = pipeline.sources
            source_errors = pipeline.source_errors()
            errors.extend(pipeline.recent_errors())
            stats = pipeline.stats()
        elif self._settings is not None:
            specs = self._settings.enabled_specs()
        return protocol.StatusOk(
            phase=self._phase(),
            instance_id=self._instance_id,
            store_id=self._store_id,
            sources=[
                protocol.SourceStatus(
                    name=s.name, agent=s.agent, root=s.root, error=source_errors.get(s.name)
                )
                for s in specs
            ],
            counts=counts,
            errors=errors,
            stats=stats,
        )
