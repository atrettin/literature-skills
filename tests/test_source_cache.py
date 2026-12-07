"""The source cache: a second download of one paper reads the disk, not arXiv."""

from __future__ import annotations

import gzip
import io
import os
import tarfile
from pathlib import Path

import pytest

from lit import arxiv_fetch, http, source_cache

DATA = Path(__file__).parent / "data"


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "cache"
    monkeypatch.setenv("LITERATURE_SOURCE_CACHE", str(root))
    monkeypatch.delenv("LITERATURE_SOURCE_CACHE_MB", raising=False)
    return root


def serve(monkeypatch: pytest.MonkeyPatch, payload: bytes) -> list[str]:
    calls: list[str] = []

    def get(url: str, host: str, timeout: float) -> bytes:
        calls.append(url)
        return payload

    monkeypatch.setattr(http, "get", get)
    return calls


def test_second_download_reads_the_cache(cache: Path, tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    calls = serve(monkeypatch, (DATA / "small_paper.tar.gz").read_bytes())
    first = arxiv_fetch.download_source("hep-ph/0101001", tmp_path / "a")
    second = arxiv_fetch.download_source("hep-ph/0101001", tmp_path / "b")
    assert len(calls) == 1
    assert (cache / "arxiv" / "hep-ph_0101001.tar.gz").is_file()
    names = sorted(path.name for path in first.rglob("*"))
    assert names and names == sorted(path.name for path in second.rglob("*"))


def test_a_pdf_is_kept_for_a_later_conversion(cache: Path, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, b"%PDF-1.5 not tex")
    with pytest.raises(arxiv_fetch.NoSource):
        arxiv_fetch.download_source("2101.00001", tmp_path)
    assert source_cache.load("arxiv", "2101.00001") == b"%PDF-1.5 not tex"
    assert (cache / "arxiv" / "2101.00001.pdf").is_file()


def test_the_suffix_says_what_the_bytes_are() -> None:
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w") as archive:
        info = tarfile.TarInfo("main.tex")
        info.size = 4
        archive.addfile(info, io.BytesIO(b"\\x{}"[:4]))
    tex = b"\\documentclass{article}"
    assert source_cache.suffix(tar.getvalue()) == ".tar"
    assert source_cache.suffix(gzip.compress(tar.getvalue())) == ".tar.gz"
    assert source_cache.suffix(gzip.compress(tex)) == ".tex.gz"
    assert source_cache.suffix(tex) == ".tex"
    assert source_cache.suffix(b"%PDF-1.5") == ".pdf"


def test_the_oldest_file_is_evicted(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source_cache, "limit_bytes", lambda: 25)
    for age, name in enumerate(("old", "mid", "new")):
        source_cache.store("arxiv", name, b"x" * 10)
        os.utime(cache / "arxiv" / (name + ".tex"), (1000 + age, 1000 + age))
    source_cache.store("arxiv", "newest", b"x" * 10)
    assert sorted(path.name for path in (cache / "arxiv").iterdir()) == ["new.tex", "newest.tex"]


def test_a_limit_of_zero_turns_the_cache_off(cache: Path, tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITERATURE_SOURCE_CACHE_MB", "0")
    calls = serve(monkeypatch, (DATA / "small_paper.tar.gz").read_bytes())
    arxiv_fetch.download_source("2101.00002", tmp_path / "a")
    arxiv_fetch.download_source("2101.00002", tmp_path / "b")
    assert len(calls) == 2
    assert not cache.exists()
