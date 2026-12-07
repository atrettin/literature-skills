"""A size-limited cache of the payloads an ingest downloads.

arXiv limits the rate of its e-print service, and a paper converted again — to
fix it, or because the conversion changed for every paper — would otherwise be
downloaded again. The cache keeps the payload exactly as it arrived, whatever it
is: a gzipped tar, a single TeX file, or a PDF. The reader decides what it holds
from the bytes, so a PDF kept today serves a PDF conversion later.

    <cache>/<kind>/<identifier><suffix>

The suffix also comes from the bytes (`.tar.gz`, `.tex.gz`, `.tar`, `.tex`,
`.pdf`), for a person who looks in the cache; the lookup tries each in turn.

`kind` is the prefix of a job's source on the server (`arxiv:<id>`), so a source
of another kind needs no change here. The limit applies to the whole cache, and
the least recently used file goes first.

    LITERATURE_SOURCE_CACHE      the directory; empty turns the cache off
    LITERATURE_SOURCE_CACHE_MB   the limit in MB, default 2048; 0 turns it off

The cache is best-effort: a read or a write that fails is a miss, and never the
failure of an ingest.
"""

from __future__ import annotations

import io
import os
import tarfile
import tempfile
from pathlib import Path

DEFAULT_LIMIT_MB = 2048

SUFFIXES = (".tar.gz", ".tex.gz", ".pdf", ".tar", ".tex")


def directory() -> Path | None:
    """The cache directory, or None when the cache is off."""
    if limit_bytes() <= 0:
        return None
    configured = os.environ.get("LITERATURE_SOURCE_CACHE")
    if configured is not None:
        return Path(configured).expanduser() if configured else None
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "litdb" / "source"


def limit_bytes() -> int:
    try:
        return int(os.environ.get("LITERATURE_SOURCE_CACHE_MB") or DEFAULT_LIMIT_MB) * 1024 * 1024
    except ValueError:
        return DEFAULT_LIMIT_MB * 1024 * 1024


def suffix(payload: bytes) -> str:
    """What the payload is, as a file name says it: arXiv serves all five."""
    if payload.startswith(b"%PDF"):
        return ".pdf"
    gzipped = payload[:2] == b"\x1f\x8b"
    try:
        # Reads the first header only, not the whole archive.
        with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
            is_tar = archive.next() is not None
    except (tarfile.TarError, OSError, EOFError):
        is_tar = False
    return (".tar" if is_tar else ".tex") + (".gz" if gzipped else "")


def stem(kind: str, identifier: str) -> Path | None:
    root = directory()
    # An old arXiv identifier, hep-ph/0101001, holds a slash.
    return root / kind / identifier.replace("/", "_") if root else None


def path(kind: str, identifier: str) -> Path | None:
    """The cached file, or None when the cache does not hold it."""
    base = stem(kind, identifier)
    if base is None:
        return None
    for ending in SUFFIXES:
        candidate = base.with_name(base.name + ending)
        if candidate.is_file():
            return candidate
    return None


def load(kind: str, identifier: str) -> bytes | None:
    """The cached payload, or None. A hit counts as a use for the eviction."""
    target = path(kind, identifier)
    if target is None:
        return None
    try:
        payload = target.read_bytes()
        os.utime(target)
    except OSError:
        return None
    return payload


def store(kind: str, identifier: str, payload: bytes) -> Path | None:
    """Keep the payload, then evict the oldest files down to the limit.

    Returns where it went, or None when the cache did not keep it.
    """
    root, base, limit = directory(), stem(kind, identifier), limit_bytes()
    if root is None or base is None or len(payload) > limit:
        return None
    target = base.with_name(base.name + suffix(payload))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # A temporary file and a rename: two ingests of one paper at a time
        # never leave half a payload behind.
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".partial-")
        with os.fdopen(handle, "wb") as out:
            out.write(payload)
        os.replace(temporary, target)
        evict(root, limit)
    except OSError:
        return None
    return target if target.is_file() else None


def evict(root: Path, limit: int) -> None:
    # ponytail: scans the whole cache after each store, fine for thousands of
    # files; keep an index if it ever holds far more.
    files = []
    for entry in root.rglob("*"):
        try:
            if entry.is_file() and not entry.name.startswith(".partial-"):
                stat = entry.stat()
                files.append((stat.st_mtime, stat.st_size, entry))
        except OSError:
            continue
    total = sum(size for _, size, _ in files)
    for _, size, entry in sorted(files, key=lambda item: item[0]):
        if total <= limit:
            break
        try:
            entry.unlink()
            total -= size
        except OSError:
            continue
