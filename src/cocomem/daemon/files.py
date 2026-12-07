"""Small facts on disk that the daemon writes and its clients read.

This module is on the read path. It must not import ``cocoindex``, ``cocomem.pipeline`` or
``cocomem.schema``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

from cocomem.paths import Paths, write_private

# How many intended exits ``last_exit`` remembers. A client that last reached a daemon
# several restarts ago must still find that daemon's exit there.
MAX_EXITS = 20


def read_store_id(store_db: Path) -> str:
    """``meta.store_id`` of the store, through a read-only connection. Empty when unreadable."""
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


def read_exits(paths: Paths) -> list[str]:
    """The instance ids of the daemons that last stopped on purpose, oldest first."""
    try:
        return paths.last_exit.read_text(encoding="utf-8").split()
    except OSError:
        return []


def record_exit(paths: Paths, instance_id: str) -> None:
    """Add a daemon to ``last_exit``. Only the daemon that holds ``daemon.lock`` calls this."""
    exits = [*read_exits(paths), instance_id][-MAX_EXITS:]
    write_private(paths.last_exit, "".join(f"{entry}\n" for entry in exits))
