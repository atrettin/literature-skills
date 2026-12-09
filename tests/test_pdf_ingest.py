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
    assert [c["stem"] for c in chapters] == ["00_front_matter", "01_intro", "02-01_setup", "02-02_runs"]
    assert chapters[2]["blocks"][0]["title"] == "Method — Setup"
    assert front in chapters[0]["blocks"]  # the title again, or a letter's whole body: kept

    letter = pdf_ingest.chapters_of([paragraph("All of a letter."), heading(1, "Acknowledgments"),
                                     paragraph("Thanks.")], 100)
    assert [(c["stem"], len(c["blocks"])) for c in letter] == [("00_front_matter", 2), ("01_acknowledgments", 2)]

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
    assert [c["stem"] for c in manifest["chapters"]] == ["00_front_matter", "01_introduction"]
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


def test_a_postscript_submission_goes_to_the_pdf_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import shutil
    import tarfile

    from lit import arxiv_fetch, source_cache

    if not shutil.which("gs"):
        pytest.skip("Ghostscript is not installed")
    page = b"%!PS-Adobe-2.0\n/Times-Roman findfont 12 scalefont setfont 72 720 moveto (Text) show showpage\n"
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        info = tarfile.TarInfo("paper.ps")
        info.size = len(page)
        tar.addfile(info, io.BytesIO(page))
    monkeypatch.setattr(source_cache, "load", lambda kind, arxiv_id: archive.getvalue())

    with pytest.raises(arxiv_fetch.PdfOnly, match="PostScript") as raised:
        arxiv_fetch.download_source("astro-ph/9901001", tmp_path)
    assert raised.value.pdf[:5] == b"%PDF-"


def test_no_float_is_lost_and_captions_on_their_own_page_are_paired() -> None:
    captions = [{"type": "text", "text": "Fig. %d. Plot %d." % (n, n), "page_idx": 4} for n in (1, 2)]
    charts = [{"type": "chart", "bbox": box, "page_idx": page}
              for page, box in ((5, [100, 100, 500, 400]), (6, [100, 100, 500, 300]), (6, [100, 500, 600, 900]))]
    charts[0]["chart_caption"] = ["dN/dE"]  # an axis label, taken for a caption

    result, _ = pdf_mineru.to_blocks(captions + charts)
    assert [(b["number"], b["file"]) for b in result if b["kind"] == "figure"] == \
        [("1", "page5-100-100-500-400.png"), ("2", "page6-100-100-600-900.png")]
    assert next(b["caption"] for b in result if b["kind"] == "figure") == "Plot 1. [dN/dE]"

    result, _ = pdf_mineru.to_blocks(captions[:1] + charts)  # the counts disagree: everything stays
    assert [(b["number"], b["file"]) for b in result if b["kind"] == "figure"] == \
        [("1", ""), ("", "page5-100-100-500-400.png"), ("", "page6-100-100-500-300.png"),
         ("", "page6-100-500-600-900.png")]

    bodiless = {"type": "table", "table_caption": ["Table 1: Rates."], "bbox": [0, 0, 9, 9], "page_idx": 0}
    odd = {"type": "image", "image_caption": ["(a)"], "bbox": [1, 1, 9, 9], "page_idx": 0}
    result, _ = pdf_mineru.to_blocks([bodiless, odd])
    assert [(b["kind"], b["caption"], b["file"]) for b in result] == \
        [("figure", "Table 1: Rates.", "page0-0-0-9-9.png"), ("figure", "(a)", "page0-1-1-9-9.png")]


def test_notes_unread_equations_and_code_captions_are_kept_and_a_speck_is_not() -> None:
    table = {"type": "table", "table_caption": ["Table 2: Yields."], "table_body": "<table></table>",
             "table_footnote": ["a: statistical error only"], "bbox": [0, 0, 9, 9], "page_idx": 0}
    equation = {"type": "equation", "text": "", "bbox": [10, 10, 90, 20], "page_idx": 0}
    code = {"type": "code", "code_body": "x = 1", "code_caption": ["Listing 1."], "code_footnote": ["n.b."]}
    speck = {"type": "image", "bbox": [5, 5, 5, 9], "page_idx": 0}
    captions = [{"type": "text", "text": "Fig. 1. Plot.", "page_idx": 0}]

    result, _ = pdf_mineru.to_blocks(captions + [table, equation, code, speck])
    shown = [(b["kind"], b.get("caption", b.get("text")), b.get("file")) for b in result]
    assert shown == [("figure", "Plot.", ""),  # the unread equation is no figure to pair it with
                     ("table", "Yields. a: statistical error only", None),
                     ("figure", "", "page0-10-10-90-20.png"),
                     ("paragraph", "Listing 1.", None), ("code", "x = 1", None), ("paragraph", "n.b.", None)]
    assert not any("loose" in b for b in result)


def test_the_postscript_of_most_pages_comes_first(tmp_path: Path) -> None:
    from lit import arxiv_fetch

    text, figures = tmp_path / "paper.ps", tmp_path / "figs.ps"
    text.write_bytes(b"%!PS-Adobe-2.0\n%%Pages: 13 1\n")
    figures.write_bytes(b"%!PS-Adobe-1.0\n%%Pages: 3 3\n" + b"% plot\n" * 100)
    assert sorted([figures, text], key=arxiv_fetch.postscript_order) == [text, figures]


def test_dotted_entries_are_numbered_and_an_unnumbered_list_links_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(references, "resolve", lambda entries, arxiv_id, warnings: entries)
    _, tags = references.collect_from_strings(["1. A. Einstein, Ann.", "Phys. 17 (1905) 891.",
                                               "2. P. Dirac, Proc. R. Soc. A 117 (1928) 610."], "", tmp_path, [])
    assert sorted(tags) == ["1", "2"]

    cited, tags = references.collect_from_strings(["A. Einstein, Ann. Phys. 17 (1905) 891.",
                                                   "P. Dirac, Proc. R. Soc. A 117 (1928) 610."], "", tmp_path, [])
    assert len(cited) == 2 and tags == {}


def test_the_formula_tex_is_cleaned_to_the_hand_written_style() -> None:
    assert pdf_mineru.tex(r"\begin{aligned} { h _ { 1 } = x , } \\ { y } \\ \end{aligned}\tag{1}") == \
        r"\begin{aligned}  h _1 = x ,  \\  y  \end{aligned}"
    assert pdf_mineru.tex(r"\frac { d ^ { 2 } } { d Q } \left\{ a \right\}") == \
        r"\frac { d ^2 } { d Q } \left\{ a \right\}"


def test_a_caption_loses_the_markup_mineru_leaves_in() -> None:
    result, _ = pdf_mineru.to_blocks([{"type": "image", "bbox": [0, 0, 9, 9], "page_idx": 0,
                                       "image_caption": ["<strong>Figure 2:</strong> Flux in m<sup>2</sup>."]}])
    assert (result[0]["number"], result[0]["caption"]) == ("2", "Flux in m$^{2}$.")


def test_a_heading_number_gives_its_level() -> None:
    assert [(h["number"], h["title"], h["level"]) for h in map(pdf_mineru.heading, ["3.1 Method", "A.7.1 Calibration", "II. METHOD", "Summary"])] == \
        [("3.1", "Method", 2), ("A.7.1", "Calibration", 3), ("II", "METHOD", 1), ("", "Summary", 1)]
