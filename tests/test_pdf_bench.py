"""The scores of the PDF benchmark, the scan variant, and the corpus candidates."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from lit import pdf_bench

PAPER = [
    {"kind": "heading", "level": 1, "number": "1", "title": "Introduction", "anchor": "sec-intro"},
    {"kind": "paragraph", "anchor": "p1", "text": "Neural nets learn [cite: smith_2019] as in Eq. [ref: eq:one] with $x^2$ terms."},
    {"kind": "math", "env": "equation", "tex": "E = m c^2", "numbers": ["1"], "anchor": "eq-one"},
    {"kind": "heading", "level": 2, "number": "1.1", "title": "Method", "anchor": "sec-method"},
    {"kind": "paragraph", "anchor": "p2", "text": "The method trains a forward pass only."},
    {"kind": "figure", "file": "a.png", "number": "1", "caption": "The training loss.", "anchor": "fig-a"},
]


def test_identical_scores_one():
    result = pdf_bench.score(PAPER, PAPER)
    assert all(value == 1.0 for key, value in result.items() if value is not None), result
    assert result["table_recall"] is None  # the paper has no table


def test_markers_and_inline_math_are_ignored():
    assert pdf_bench.words("Nets [cite: a,b] learn $x^2$ ﬁne [ref: eq:one].") == ["nets", "learn", "fine"]


def test_dropped_paragraph_lowers_recall_not_precision():
    result = pdf_bench.score(PAPER, [block for block in PAPER if block.get("anchor") != "p2"])
    assert result["text_recall"] < 1.0
    assert result["text_precision"] == 1.0
    assert result["paragraphs"] == 0.5


def test_plain_text_scores_no_structure():
    flat = [{"kind": "paragraph", "anchor": "", "text": pdf_bench.blocks.words(block)} for block in PAPER]
    result = pdf_bench.score(PAPER, flat)
    assert result["text_recall"] == 1.0
    assert result["headings_f1"] == 0.0
    assert result["math_recall"] == 0.0
    assert result["figure_recall"] == 0.0


def test_mean_skips_missing_scores():
    assert pdf_bench.mean([{"slug": "a", "x": 1.0}, {"slug": "b", "x": None}]) == {"x": 1.0}


def test_candidates_most_cited_here_first(tmp_path: Path):
    (tmp_path / "held_2020").mkdir()
    (tmp_path / "held_2020" / "paper.json").write_text(json.dumps({"arxiv_id": "2001.00001"}))
    records = [
        {"tag": "held", "arxiv_id": "2001.00001", "cited_by": [{"slug": "x"}] * 5},
        {"tag": "once", "arxiv_id": "2002.00002", "cited_by": [{"slug": "x"}], "citation_count": 900},
        {"tag": "twice", "arxiv_id": "2003.00003", "cited_by": [{"slug": "x"}, {"slug": "y"}]},
        {"tag": "no_arxiv", "doi": "10.1/x", "cited_by": [{"slug": "x"}] * 9},
    ]
    (tmp_path / ".references.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    assert pdf_bench.candidates(tmp_path, 5) == ["2003.00003", "2002.00002"]


@pytest.mark.skipif(not (shutil.which("gs") and shutil.which("pdftotext")),
                    reason="needs ghostscript and poppler")
def test_scan_has_no_text_layer(tmp_path: Path):
    source = tmp_path / "in.pdf"
    # ghostscript writes a PDF with a real text layer from a PostScript string.
    subprocess.run(["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
                    "-sOutputFile=%s" % source, "-c",
                    "/Times-Roman findfont 24 scalefont setfont 72 700 moveto "
                    "(forward forward algorithm) show showpage"], check=True)
    assert pdf_bench.words(pdf_bench.blocks.words(pdf_bench.pdftotext(source, tmp_path)[0])) \
        == ["forward", "forward", "algorithm"]

    scan = pdf_bench.make_scan(source, tmp_path / "scan.pdf", "seed", dpi=100)
    assert pdf_bench.pdftotext(scan, tmp_path) == []


def test_split_is_stable_and_disjoint():
    slugs = ["paper_%d" % i for i in range(60)]
    holdout = {s for s in slugs if pdf_bench.split_of(s) == "holdout"}
    assert holdout == {s for s in slugs if pdf_bench.split_of(s) == "holdout"}
    assert 0 < len(holdout) < len(slugs)
    assert all(pdf_bench.split_of(s) == "dev" for s in set(slugs) - holdout)


def test_overall_renormalises_over_missing_scores():
    assert pdf_bench.overall({"text_order": 1.0, "headings_f1": 0.0, "table_recall": None}) \
        == pytest.approx(0.25 / 0.40)
    assert pdf_bench.overall({}) is None


def test_markdown_adapter():
    from lit import pdf_markdown
    markdown = "\n".join([
        "# A Paper Title", "", "## 1 Introduction", "", "Nets learn.", "Still the same paragraph.", "",
        "Figure 2 shows the loss.", "", "$$", "E = m c^2", "$$", "", "### 1.1 Method", "",
        "**Figure 2:** The training loss.", "", "| a | b |", "|---|---|", "| 1 | 2 |", "",
        "Table 1: Results.", "", "## Conclusion", ""])
    got = [(b["kind"], b.get("title") or b.get("text") or b.get("tex") or b.get("caption"), b.get("level"))
           for b in pdf_markdown.to_blocks(markdown)]
    assert got == [
        ("heading", "Introduction", 1), ("paragraph", "Nets learn. Still the same paragraph.", None),
        ("paragraph", "Figure 2 shows the loss.", None), ("math", "E = m c^2", None),
        ("heading", "Method", 2), ("figure", "The training loss.", None),
        ("table", "| a | b |\n|---|---|\n| 1 | 2 |", None), ("heading", "Conclusion", 1)]
    assert pdf_markdown.to_blocks(markdown)[6]["caption"] == "Results."


def test_markdown_adapter_reads_revtex_numbers():
    from lit import pdf_markdown
    got = [(b["number"], b["title"], b["level"]) for b in
           pdf_markdown.to_blocks("## I. INTRODUCTION\n\n### A. Setup\n\n## II. METHOD\n")]
    assert got == [("I", "INTRODUCTION", 1), ("A", "Setup", 2), ("II", "METHOD", 1)]
