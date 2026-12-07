"""The adapter protocol, and the line rules both adapters share."""

from __future__ import annotations

import json
import re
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


class DecodeError(ValueError):
    """The bytes of a session file cannot be decoded, for example a corrupt zstd frame."""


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
      So does a line that is nested too deeply to parse.
    - A blank line gives ``obj=None`` and ``blank=True``; it is not a bad line.
    - Lines are decoded as UTF-8 with invalid bytes replaced, and a lone surrogate from a
      JSON escape is replaced too, so every string of ``obj`` can be encoded as UTF-8.
    """
    end = data.rfind(b"\n")
    if end < 0:
        return
    for seq, raw in enumerate(data[:end].split(b"\n")):
        obj: dict[str, Any] | None = None
        stripped = raw.strip()
        if stripped:
            value = parse_json(stripped.decode("utf-8", errors="replace"))
            if isinstance(value, dict):
                obj = value
        yield Line(seq=seq, obj=obj, blank=not stripped)


def iter_records(data: bytes, raw: RawSession) -> Iterator[tuple[int, dict[str, Any]]]:
    """The records of a file: each line that is a JSON object, with its line number.

    Counts the records and the bad lines on ``raw`` as it goes.
    """
    for line in iter_lines(data):
        if line.obj is not None:
            raw.n_records += 1
            yield line.seq, line.obj
        elif not line.blank:
            raw.n_bad_lines += 1


_LONE_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def parse_json(text: str) -> Any:
    """The value of a JSON text from a session file, or None when it cannot be parsed.

    A text that is not valid JSON, or is nested too deeply, gives None. A ``\\ud83d``
    escape with no pair parses to a lone surrogate, which no UTF-8 encoder accepts, so
    the store would refuse the whole session; each one is replaced by U+FFFD here.
    """
    try:
        value = json.loads(text)
        # The parser joins a valid pair into one character, so a surrogate that is left
        # is alone. Only a text with such an escape needs the walk.
        if "\\ud" in text or "\\uD" in text:
            value = _replace_lone_surrogates(value)
    except (ValueError, RecursionError):
        return None
    return value


def _replace_lone_surrogates(value: Any) -> Any:
    if isinstance(value, str):
        return _LONE_SURROGATE_RE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {
            _replace_lone_surrogates(key): _replace_lone_surrogates(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_replace_lone_surrogates(item) for item in value]
    return value


def read_raw_lines(data: bytes, first: int, last: int) -> list[tuple[int, str]]:
    """Lines ``first``..``last`` (inclusive) of a file, as text, for ``read --raw``.

    Only complete lines count, as in :func:`iter_lines`. The file is walked from one newline
    to the next and the walk stops after ``last``, so the cost is the lines that are read,
    not a copy of the whole file.
    """
    out: list[tuple[int, str]] = []
    pos = 0
    seq = 0
    while seq <= last:
        end = data.find(b"\n", pos)
        if end < 0:
            break  # what is left has no newline yet: a record still being written
        if seq >= first:
            out.append((seq, data[pos:end].decode("utf-8", errors="replace")))
        pos = end + 1
        seq += 1
    return out
