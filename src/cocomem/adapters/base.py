"""The adapter protocol, and the line rules both adapters share."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Protocol

from cocomem.model import RawSession


class Adapter(Protocol):
    """Turns one session file of one agent into a ``RawSession``.

    ``parse`` is a pure function of the path and the bytes. Its source is covered by the
    pipeline's ingest fingerprint, so a change here runs every session again.
    """

    agent: str

    def default_roots(self) -> list[Path]:
        """Source roots that exist on this machine. Used by discovery."""
        ...

    def is_dir_included(self, rel_dir: PurePath) -> bool:
        """Whether to walk into a folder under a source root."""
        ...

    def session_id(self, rel_path: PurePath) -> str | None:
        """The session id of a file under a source root, or None if it is not a session file.

        A function of the path alone. Two forms of one session have the same id.
        """
        ...

    def preference(self, rel_path: PurePath) -> tuple[Any, ...]:
        """Sort key among files with the same session id. The smallest is indexed."""
        ...

    def decode(self, rel_path: PurePath, data: bytes) -> bytes:
        """The text bytes of a session file, given the bytes on disk (decompression)."""
        ...

    def parse(self, rel_path: PurePath, data: bytes) -> RawSession:
        """Parse one session file. ``data`` is the bytes on disk; ``parse`` decodes them."""
        ...


@dataclass(frozen=True)
class Line:
    seq: int  # physical line number, from 0
    obj: dict[str, Any] | None  # None when the line is not a JSON object
    blank: bool = False  # an empty line; not counted as a bad line


def iter_lines(data: bytes) -> Iterator[Line]:
    """Split a JSONL file into complete lines.

    - ``seq`` counts every newline-terminated line, whether or not it parses.
    - Bytes after the last newline are a record still being written; they are ignored.
    - Invalid JSON, or a JSON value that is not an object, gives ``obj=None``: a bad line.
    - A blank line gives ``obj=None`` and ``blank=True``; it is not a bad line.
    - Lines are decoded as UTF-8 with invalid bytes replaced.
    """
    end = data.rfind(b"\n")
    if end < 0:
        return
    for seq, raw in enumerate(data[:end].split(b"\n")):
        obj: dict[str, Any] | None = None
        stripped = raw.strip()
        if stripped:
            try:
                value = json.loads(stripped.decode("utf-8", errors="replace"))
            except ValueError:
                value = None
            if isinstance(value, dict):
                obj = value
        yield Line(seq=seq, obj=obj, blank=not stripped)


def read_raw_lines(data: bytes, first: int, last: int) -> list[tuple[int, str]]:
    """Lines ``first``..``last`` (inclusive) of a file, as text, for ``read --raw``."""
    end = data.rfind(b"\n")
    if end < 0:
        return []
    out: list[tuple[int, str]] = []
    for seq, raw in enumerate(data[:end].split(b"\n")):
        if seq > last:
            break
        if seq >= first:
            out.append((seq, raw.decode("utf-8", errors="replace")))
    return out
