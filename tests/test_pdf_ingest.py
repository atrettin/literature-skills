"""A PDF-only paper: MinerU's content list mapped onto blocks, and written as chapters.

MinerU itself is not needed: the content list is a fixture, and the crop of a
figure is a blank image.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from lit import blocks, pdf_ingest, pdf_mineru, references

DATA = Path(__file__).parent / "data"
ITEMS = json.loads((DATA / "mineru_content_list.json").read_text(encoding="utf-8"))


def test_the_content_list_maps_onto_blocks_and_a_bibliography() -> None:
    result, bibliography = pdf_mineru.to_blocks(ITEMS)

    headings = [(b["level"], b["number"], b["title"]) for b in result if b["kind"] == "heading"]
    assert headings == [(1, "I", "INTRODUCTION"), (2, "A", "Setup")]
    texts = [b["text"] for b in result if b["kind"] == "paragraph"]
    assert "The first claim rests on earlier work [2, 4–5] and on [1] and it continues on the next page." in texts
    assert "The setup cites a number the bibliography lacks [9]." in texts
    assert not any("Phys. Lett. B" in t or t == "1" for t in texts)  # the furniture
    math = next(b for b in result if b["kind"] == "math")
    assert math["numbers"] == ["3"] and "tag" not in math["tex"]
    figure = next(b for b in result if b["kind"] == "figure")
    assert figure["number"] == "1" and figure["file"] == "page1-100-200-900-600.png"
    assert len(bibliography) == 5 and bibliography[0].startswith("[1] A. Einstein")
    assert not any("Einstein" in t for t in texts)


def test_numeric_citations_become_markers_only_when_every_number_is_known() -> None:
    tags = {str(n): ["tag%d" % n] for n in range(1, 6)}

    assert pdf_ingest.link_citations("work [2, 4–5] and [1]", tags) == \
        "work [cite: tag2, tag4, tag5] and [cite: tag1]"
    assert pdf_ingest.link_citations("a number it lacks [9]", tags) == "a number it lacks [9]"
    assert pdf_ingest.link_citations("an interval [1-200]", tags) == "an interval [1-200]"


def test_chapters_are_cut_at_level_one_headings_and_long_ones_at_level_two() -> None:
    def heading(level: int, title: str) -> dict:
        return {"kind": "heading", "level": level, "number": "", "title": title, "anchor": ""}

    def paragraph(text: str) -> dict:
        return {"kind": "paragraph", "text": text, "anchor": ""}

    front, one, two = paragraph("Title"), heading(1, "Intro"), heading(1, "Method")
    chapters = pdf_ingest.chapters_of([front, one, paragraph("x" * 50), two, heading(2, "Setup"),
                                       paragraph("y" * 50), heading(2, "Runs"), paragraph("z" * 50)], 100)
    assert [c["stem"] for c in chapters] == ["01_intro", "02-01_setup", "02-02_runs"]
    assert chapters[1]["blocks"][0]["title"] == "Method — Setup"
    assert front not in chapters[0]["blocks"]  # the front matter, which the metadata holds

    unheaded = pdf_ingest.chapters_of([paragraph("All of a letter.")], 100)
    assert [(c["stem"], c["title"]) for c in unheaded] == [("01_text", "Text")]


def test_a_pdf_only_paper_is_written_with_tagged_citations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image

    def crop(pdf: Path, files: set[str], out_dir: Path) -> None:
        out_dir.mkdir(parents=True)
        for name in files:
            Image.new("L", (40, 30), 128).save(out_dir / name)

    monkeypatch.setattr(pdf_mineru, "content_list", lambda pdf: json.loads(json.dumps(ITEMS)))
    monkeypatch.setattr(pdf_mineru, "crop_figures", crop)
    monkeypatch.setattr(references, "resolve", lambda entries, arxiv_id, warnings: entries)
    args = SimpleNamespace(arxiv_id="hep-ph/9901001", slug="paper", literature_root=tmp_path,
                           store_root=tmp_path, no_references=False, dry_run=False,
                           max_chapter_bytes=40000)
    metadata = {"title": "A Test of the Mapping", "authors": ["A. Author"], "year": 1999,
                "version": "v1", "summary": "Abstract."}
    work = tmp_path / "work"
    work.mkdir()

    manifest = pdf_ingest.convert(args, metadata, {}, b"%PDF-1.4", [], work)

    assert manifest["parser"] == "mineru" and manifest["main_tex"] == ""
    assert [c["stem"] for c in manifest["chapters"]] == ["01_introduction"]
    assert len(manifest["references"]) == 5
    assert any("MinerU" in w for w in manifest["warnings"])
    stored = blocks.read(tmp_path / "paper" / "text" / "01_introduction.jsonl")
    claim = next(b["text"] for b in stored if b["kind"] == "paragraph")
    assert claim.count("[cite: ") == 2 and "[2, 4–5]" not in claim
    figure = manifest["figures"][0]
    assert figure["chapter_stem"] == "01_introduction" and figure["caption"].startswith("A detector [cite: ")
    assert (tmp_path / "paper" / "figures" / figure["file"]).is_file()


def test_an_interval_in_inline_maths_is_no_citation() -> None:
    tags = {"1": ["tag1"], "2": ["tag2"]}

    assert pdf_ingest.link_citations("for $x \\in [1, 2]$ see [1]", tags) == \
        "for $x \\in [1, 2]$ see [cite: tag1]"


def test_a_figure_after_the_references_is_kept() -> None:
    late = {"type": "image", "image_caption": ["Figure 2: Late."], "bbox": [0, 0, 10, 10], "page_idx": 3}
    result, bibliography = pdf_mineru.to_blocks(ITEMS + [late])

    assert [b["number"] for b in result if b["kind"] == "figure"] == ["1", "2"]
    assert len(bibliography) == 5


def test_the_rest_of_a_split_entry_joins_the_entry_before_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(references, "resolve", lambda entries, arxiv_id, warnings: entries)
    cited, tags = references.collect_from_strings(
        ["[1] A. Einstein, Ann.", "Phys. 17 (1905) 891.", "[2] P. Dirac, Proc. R. Soc. A 117 (1928) 610."],
        "", tmp_path, [])

    assert sorted(tags) == ["1", "2"]
    assert "891" in next(entry["raw"] for entry in cited if "Einstein" in entry["raw"])


def test_a_mineru_failure_is_a_parser_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lit import arxiv_fetch

    def fail(pdf: Path) -> list:
        raise RuntimeError("MPS backend out of memory")

    monkeypatch.setattr(pdf_mineru, "content_list", fail)
    args = SimpleNamespace(arxiv_id="hep-ph/9901001", slug="paper", literature_root=tmp_path,
                           store_root=tmp_path, no_references=False, dry_run=False, max_chapter_bytes=40000)
    with pytest.raises(arxiv_fetch.ParserFailure, match="out of memory"):
        pdf_ingest.convert(args, {}, {}, b"%PDF-1.4", [], tmp_path)
