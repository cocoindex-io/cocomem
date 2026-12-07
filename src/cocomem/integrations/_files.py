"""Reading and writing an agent's configuration files, which belong to the user."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from pathlib import Path


class IntegrationError(Exception):
    """An agent's configuration cannot be changed safely. The message is for the user."""


def read_text(path: Path) -> str | None:
    """The file's text with its line endings as they are, or None when there is no file."""
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as e:
        raise IntegrationError(f"{path} is not UTF-8 text ({e}); nothing was changed") from e


def write_text(path: Path, text: str) -> None:
    """Replace the file in one step: a reader, or a crash, sees the old text or the new.

    A file that exists keeps its mode, and a symbolic link stays a link to the file that
    is replaced. A new file is private to the user.
    """
    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
        with contextlib.suppress(FileNotFoundError):
            shutil.copymode(target, tmp)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
