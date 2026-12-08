"""Convert every paper of the local collection again, and compare with what it stores.

A fix for one paper's conversion can break another paper's. This check runs the
current conversion over the papers the collection holds and reports each paper
whose chapters, labels or figures changed. It is slow, and it reads the
collection under `LITERATURE_ROOT` rather than a fixture, so it runs only when
asked:

    .venv/bin/python -m pytest -m reingest                       # every paper
    .venv/bin/python -m pytest -m reingest -k "smith_2019 or doe_2021"

The source comes through `download_source`, so from the source cache once a
paper was downloaded. The metadata comes from the stored `paper.json` and the
bibliography is not resolved: its stored tags are put in place of the keys, and
a citation is compared by how many works it cites, since the reference merge can
retag a work after `paper.json` is written. A warm cache makes the check send no request,
and the autouse `offline` fixture refuses any arXiv or INSPIRE API call.

The baseline is the stored collection. A paper that an older conversion
ingested can differ for reasons this change did not cause; read the diff and
decide whether the new text is better or worse. A paper ingested before
`paper.json` recorded `arxiv_version` is downloaded at arXiv's latest version,
which differs from the stored text once arXiv has a newer one; ingest such a
paper again (`litdb add-paper --auto <id> --force`) to pin it.
"""

from __future__ import annotations

import difflib
import json
from argparse import Namespace
from pathlib import Path

import pytest

from lit import arxiv_fetch, paths, pdf_mineru, reference_store, references

ROOT = paths.default_root()
DIFF_LINES = 60
# The manifest fields a conversion produces. The rest comes from APIs or the clock.
COMPARED_FIELDS = ("chapters", "labels", "main_tex", "parser")
# Counted on text whose citations carry tags in the store and keys here. The
# text itself is compared, so they say nothing more.
CHAPTER_COUNTS = ("bytes", "words")


def held() -> list[str]:
    if not ROOT.is_dir():
        return []
    return sorted(entry.parent.name for entry in ROOT.glob("*/%s" % paths.PAPER_NAME))


def key_tags(manifest: dict) -> dict[str, list[str]]:
    """The paper's LaTeX keys and the tags its bibliography gave them."""
    tags: dict[str, list[str]] = {}
    for reference in manifest.get("references") or []:
        if reference.get("key") and reference.get("tag"):
            tags.setdefault(reference["key"], []).append(reference["tag"])
    return tags


def convert_tex(manifest: dict, scratch: Path,
                monkeypatch: pytest.MonkeyPatch) -> tuple[dict, Path]:
    """The arXiv TeX conversion, offline but for the source.

    The bibliography is not resolved again: its stored tags go in place of the
    keys during the conversion, as they did at the ingest. They have to, since a
    block's length decides whether it gets a paragraph anchor, and a key is
    shorter than its tag.

    Returns the new manifest and the paper's directory.
    """
    record = {
        "arxiv_id": manifest["arxiv_id"],
        # The version that was ingested, so the source is that version's.
        "version": manifest.get("arxiv_version", ""),
        "title": manifest.get("title", ""),
        "authors": manifest.get("authors", []),
        "year": manifest.get("submitted_year"),
        "summary": manifest.get("abstract", ""),
        "doi": manifest.get("doi", ""),
        "journal_ref": manifest.get("journal_ref", ""),
        "abs_url": manifest.get("abs_url", ""),
    }
    monkeypatch.setattr(arxiv_fetch, "fetch_metadata_by_id", lambda arxiv_id: record)
    tags = key_tags(manifest)
    monkeypatch.setattr(references, "collect", lambda *args: ([], tags))
    monkeypatch.setattr(references, "collect_from_strings", lambda *args: ([], tags))  # a PDF's
    fresh = arxiv_fetch.convert(Namespace(
        arxiv_id=manifest["arxiv_id"], slug="paper", literature_root=scratch,
        max_chapter_bytes=arxiv_fetch.DEFAULT_MAX_CHAPTER_BYTES, force=True,
        no_inspire=True, no_references=not tags, dry_run=False, keep_source=None,
    ))
    return fresh, scratch / "paper"


# The stored `parser` names the conversion that made the paper. A PDF-only paper
# goes through the same `arxiv_fetch.convert`, which takes the PDF path itself;
# it needs the [pdf] extra.
CONVERTERS = {"texsoup": convert_tex, "fallback": convert_tex, "mineru": convert_tex}


def figure_files(manifest: dict) -> list[str]:
    return sorted(record.get("file") or "" for record in manifest.get("figures") or [])


def comparable(text: str, key_tags: dict[str, list[str]]) -> str:
    """The text, with each citation reduced to the number of works it cites.

    `paper.json` keeps the tags of its bibliography as the ingest assigned them,
    and the reference merge that runs after it can retag a work in the text
    only. So a key maps to the right number of tags, not always to the right
    tags.
    """
    def count(match) -> str:
        return "[cite: %d works]" % len([part for part in match.group(1).split(",") if part.strip()])

    return reference_store.CITE_TAG.sub(count, arxiv_fetch.apply_cite_tags(text, key_tags))


def chapters(manifest: dict) -> list[dict]:
    return [{key: value for key, value in chapter.items() if key not in CHAPTER_COUNTS}
            for chapter in manifest.get("chapters") or []]


def diff(name: str, stored: str, fresh: str) -> str:
    lines = list(difflib.unified_diff(stored.splitlines(), fresh.splitlines(),
                                      "stored/" + name, "fresh/" + name, lineterm=""))
    cut = lines[:DIFF_LINES]
    if len(lines) > DIFF_LINES:
        cut.append("... %d more lines" % (len(lines) - DIFF_LINES))
    return "\n".join(cut)


@pytest.mark.reingest
@pytest.mark.parametrize("slug", held() or [pytest.param("", marks=pytest.mark.skip(
    reason="no collection at %s; set LITERATURE_ROOT" % ROOT))], ids=lambda slug: slug or "none")
def test_reingest(slug: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = paths.read_paper(ROOT, slug)
    converter = CONVERTERS.get(manifest.get("parser", ""))
    if converter is None or not manifest.get("arxiv_id"):
        pytest.skip("no converter for parser %r" % manifest.get("parser"))
    if manifest.get("parser") == "mineru" and not pdf_mineru.available():
        pytest.skip("a PDF-only paper needs the [pdf] extra")

    fresh, fresh_dir = converter(manifest, tmp_path, monkeypatch)

    tags = key_tags(manifest)
    stored_dir = ROOT / slug / "text"
    stored_names = sorted(path.name for path in stored_dir.glob("*.jsonl"))
    fresh_names = sorted(path.name for path in (fresh_dir / "text").glob("*.jsonl"))
    problems = []
    if stored_names != fresh_names:
        problems.append("chapter files differ:\n  stored %s\n  fresh  %s" % (stored_names, fresh_names))
    for name in sorted(set(stored_names) & set(fresh_names)):
        stored_text = comparable((stored_dir / name).read_text(encoding="utf-8"), tags)
        fresh_text = comparable((fresh_dir / "text" / name).read_text(encoding="utf-8"), tags)
        if stored_text != fresh_text:
            problems.append(diff(name, stored_text, fresh_text))
    for field in COMPARED_FIELDS:
        stored_value, fresh_value = (
            (chapters(manifest), chapters(fresh)) if field == "chapters"
            else (manifest.get(field), fresh.get(field)))
        if stored_value != fresh_value:
            problems.append("paper.json %r differs:\n  stored %s\n  fresh  %s" % (
                field, json.dumps(stored_value)[:500], json.dumps(fresh_value)[:500]))
    if figure_files(manifest) != figure_files(fresh):
        problems.append("figure files differ:\n  stored %s\n  fresh  %s" % (
            figure_files(manifest), figure_files(fresh)))

    assert not problems, "%s converts differently now:\n\n%s" % (slug, "\n\n".join(problems))
