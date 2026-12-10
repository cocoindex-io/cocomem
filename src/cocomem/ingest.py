"""What one session file gives the store, and the fingerprint of the code that decides it.

The pipeline's session component is a thin shell around :func:`session_rows`, and
``cocomem doctor --file`` calls the same function. This module does not import CocoIndex.
"""

from __future__ import annotations

import fnmatch
import hashlib
from pathlib import Path, PurePath

from cocomem import adapters, normalize
from cocomem.identity import resolve_checkout
from cocomem.model import SessionRows
from cocomem.settings import ExcludeSpec, SourceSpec

# The code that decides a session's rows: these modules, and every module of the
# ``adapters`` package. Paths are relative to the ``cocomem`` package.
FINGERPRINT_MODULES = ("model.py", "normalize.py", "redact.py", "identity.py", "ingest.py")
FINGERPRINT_PACKAGE = "adapters"


def is_excluded(exclude: ExcludeSpec, session_id: str, cwd: str | None, project_id: str) -> bool:
    """Whether the settings keep a session out of the index."""
    if session_id in exclude.sessions or project_id in exclude.projects:
        return True
    if not cwd:
        return False
    return any(_path_matches(cwd, pattern) for pattern in exclude.paths)


def _path_matches(cwd: str, pattern: str) -> bool:
    """A pattern covers the directory it names and everything under it."""
    return fnmatch.fnmatchcase(cwd, pattern) or fnmatch.fnmatchcase(cwd, pattern + "/*")


def session_rows(
    rel: PurePath,
    path: Path,
    data: bytes,
    src: SourceSpec,
    exclude: ExcludeSpec,
    raw_path: str | None = None,
) -> SessionRows | None:
    """The rows of one session, or None when it is excluded or holds no conversation.

    ``rel`` is the file's path under the source root, as the walk of the root gives it:
    the adapter reads the session id and the parent session from it. For a session of a
    database it is the session id. ``path`` is where the bytes came from: the session file,
    or the database. ``raw_path`` is what is stored as the session's ``raw_path``, for
    ``read --raw``; by default ``path``.
    """
    raw = adapters.adapter_for(src.agent).parse(rel, data, path)
    checkout = resolve_checkout(raw.cwd, raw.repo_url)
    if is_excluded(exclude, raw.session_id, raw.cwd, checkout.project_id):
        return None
    compressed = raw_path is None and path.name.endswith(".zst")
    rows = normalize.normalize(raw, checkout, src, raw_path or str(path), compressed)
    if not rows.events:
        return None  # only harness records, for example
    return rows


def fingerprint_files(package_dir: Path) -> list[Path]:
    """The source files the fingerprint covers, in a fixed order."""
    modules = [package_dir / name for name in FINGERPRINT_MODULES]
    return modules + sorted((package_dir / FINGERPRINT_PACKAGE).glob("*.py"))


def fingerprint(package_dir: Path | None = None) -> str:
    """A hash of the source of every module that decides what a session's rows are.

    CocoIndex fingerprints the source of a ``@coco.fn`` function, not the plain functions
    it calls. So this hash is passed to every session component as an argument: a change
    to any covered file runs every session again. ``package_dir`` is the ``cocomem``
    package folder; it is a parameter for tests.
    """
    package_dir = package_dir or Path(__file__).parent
    digest = hashlib.sha256()
    for file in fingerprint_files(package_dir):
        data = file.read_bytes()
        digest.update(f"{file.relative_to(package_dir).as_posix()}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()
