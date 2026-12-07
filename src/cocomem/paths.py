"""Locations of cocomem's files, and the permission rules for them.

Everything lives under one directory: ``~/.cocomem`` by default, or ``$COCOMEM_DIR``.
The store holds private text from every indexed session, so the directory is ``0700``
and files in it are ``0600``.
"""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ENV_DIR = "COCOMEM_DIR"
DIR_MODE = 0o700
FILE_MODE = 0o600

# sun_path is 104 bytes on macOS and 108 on Linux, including the trailing NUL.
_MAX_SOCKET_PATH = 100 if sys.platform == "darwin" else 104


class PermissionsError(RuntimeError):
    """The state directory is not safe to use."""


@dataclass(frozen=True)
class Paths:
    home: Path

    @property
    def settings(self) -> Path:
        return self.home / "settings.yml"

    @property
    def store_db(self) -> Path:
        return self.home / "store.db"

    @property
    def cocoindex_db(self) -> Path:
        return self.home / "cocoindex.db"

    @property
    def cocoindex_store_id(self) -> Path:
        return self.cocoindex_db / "store_id"

    @property
    def identity_db(self) -> Path:
        return self.home / "identity.db"

    @property
    def daemon_pid(self) -> Path:
        return self.home / "daemon.pid"

    @property
    def daemon_lock(self) -> Path:
        return self.home / "daemon.lock"

    @property
    def client_lock(self) -> Path:
        return self.home / "client.lock"

    @property
    def daemon_log(self) -> Path:
        return self.home / "daemon.log"

    @property
    def last_exit(self) -> Path:
        return self.home / "last_exit"

    @property
    def rebuild_marker(self) -> Path:
        return self.home / "rebuild"

    @property
    def daemon_socket(self) -> Path:
        """The socket path. Falls back to a short path when the normal one is too long."""
        normal = self.home / "daemon.sock"
        if len(os.fsencode(normal)) <= _MAX_SOCKET_PATH:
            return normal
        digest = hashlib.sha256(os.fsencode(self.home.resolve())).hexdigest()[:16]
        return self.runtime_dir / f"{digest}.sock"

    @property
    def runtime_dir(self) -> Path:
        """A private directory for a socket whose normal path is too long."""
        return Path(tempfile.gettempdir()) / f"cocomem-{os.getuid()}"

    def ensure(self) -> None:
        """Create the state directory with safe permissions, or check an existing one."""
        _ensure_private_dir(self.home)
        if self.daemon_socket.parent != self.home:
            _ensure_private_dir(self.runtime_dir)


def get_paths() -> Paths:
    raw = os.environ.get(ENV_DIR)
    home = Path(raw).expanduser() if raw else Path.home() / ".cocomem"
    return Paths(home=home)


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    st = path.stat()
    if st.st_uid != os.getuid():
        raise PermissionsError(f"{path} is owned by another user; refusing to use it")
    if stat.S_IMODE(st.st_mode) & 0o077:
        path.chmod(DIR_MODE)


def write_private(path: Path, text: str) -> None:
    """Write a small text file with mode 0600, replacing it atomically."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def secure_file(path: Path) -> None:
    """Restrict an existing file to its owner."""
    try:
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            path.chmod(FILE_MODE)
    except FileNotFoundError:
        pass
