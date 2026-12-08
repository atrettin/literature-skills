"""The driver, end to end, against the collection fixture.

Nothing here calls a network: the `small_paper` fixture answers both arXiv
requests from `tests/data/small_paper.tar.gz`, and `FakeInspire` answers
INSPIRE. What is under test is the order of the steps and what each one leaves
on disk, which is the part no single script can check for itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lit import add_paper
from lit import paths
from lit import check_references
from lit import inspire_lookup
from conftest import DATA, FakeInspire

ARXIV_ID = "2501.00001"
SLUG = "lovelace_2025_small_paper"


def run(collection: Path, *arguments: str) -> tuple[int, list[dict]]:
    """The driver, with its reports parsed. One JSON object per line."""
    import contextlib
    import io

    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        status = add_paper.main(
            [*arguments, "--literature-root", str(collection)]
        )
    reports = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    return status, reports


@pytest.fixture
def inspire_silent(monkeypatch: pytest.MonkeyPatch) -> FakeInspire:
    """INSPIRE holds nothing. The paper is then a preprint, which is an answer."""
    fake = FakeInspire({})
    monkeypatch.setattr(inspire_lookup, "fetch_record", fake)
    return fake


def test_one_run_ingests_the_paper(collection: Path, small_paper: dict,
                                   inspire_silent: FakeInspire) -> None:
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    assert len(reports) == 1
    report = reports[0]
    assert report["status"] == "ingested"
    assert report["slug"] == SLUG
    assert report["exception"] is None

    paper_dir = collection / SLUG
    assert (paper_dir / "INDEX.md").is_file()
    assert (paper_dir / paths.PAPER_NAME).is_file()
    assert sorted(path.name for path in (paper_dir / "text").glob("*.jsonl"))
    assert sorted(path.name for path in (paper_dir / "chapters").glob("*.md"))


def test_the_version_the_metadata_names_is_downloaded_and_kept(
        collection: Path, small_paper: dict, inspire_silent: FakeInspire,
        monkeypatch: pytest.MonkeyPatch) -> None:
    from lit import arxiv_fetch

    asked: list[str] = []
    fixture_source = arxiv_fetch.download_source

    def source(arxiv_id: str, work_dir: Path) -> Path:
        asked.append(arxiv_id)
        return fixture_source(arxiv_id, work_dir)

    monkeypatch.setattr(arxiv_fetch, "download_source", source)
    status, _ = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    # A later run of the conversion reads this version, even after arXiv has a newer one.
    assert asked == [ARXIV_ID + "v1"]
    assert paths.read_paper(collection, SLUG)["arxiv_version"] == "v1"


def test_the_index_holds_the_counts(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire
) -> None:
    run(collection, "--auto", ARXIV_ID)
    text = (collection / SLUG / "INDEX.md").read_text(encoding="utf-8")

    assert "| # | File | Words | Named anchors | Subsections |" in text
    # A preprint: INSPIRE answered nothing, so nothing invented a journal.
    assert "| Published | preprint |" in text


def test_the_collection_row_is_written(collection: Path, small_paper: dict,
                                       inspire_silent: FakeInspire) -> None:
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert reports[0]["collection_row"] == "added"
    text = (collection / "README.md").read_text(encoding="utf-8")
    assert "[A Small Paper on Quasielastic Scattering](%s/INDEX.md)" % SLUG in text


def test_the_store_learns_the_paper(collection: Path, small_paper: dict,
                                    inspire_silent: FakeInspire) -> None:
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    assert reports[0]["references"]["cited"] == 2
    # The fixture already holds both works this paper cites, so the merge
    # updates two records rather than adding two.
    assert reports[0]["references"]["updated"] + reports[0]["references"]["added"] == 2


def test_a_directory_that_exists_is_an_exception(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire
) -> None:
    run(collection, "--auto", ARXIV_ID)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 2
    assert reports[0]["status"] == "exception"
    assert reports[0]["exception"]["code"] == "SLUG_EXISTS"
    assert reports[0]["exception"]["slug"] == SLUG
    assert reports[0]["next_action"] == "handle_exception"


def test_force_replaces_it(collection: Path, small_paper: dict,
                           inspire_silent: FakeInspire) -> None:
    run(collection, "--auto", ARXIV_ID)
    status, reports = run(collection, "--auto", ARXIV_ID, "--force")

    assert status == 0
    assert reports[0]["collection_row"] == "present"


def test_a_source_with_no_section_fails_the_parse(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    from lit import arxiv_fetch

    def bare(arxiv_id: str, work_dir: Path) -> Path:
        source_dir = work_dir / "source"
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "main.tex").write_text(
            "\\documentclass{article}\\begin{document}\\end{document}",
            encoding="utf-8",
        )
        return source_dir

    monkeypatch.setattr(arxiv_fetch, "download_source", bare)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 2
    assert reports[0]["exception"]["code"] == "PARSER_FAILURE"
    assert "main_tex" in reports[0]["exception"]


def test_no_source_is_its_own_exception(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    from lit import arxiv_fetch

    def pdf_only(arxiv_id: str, work_dir: Path) -> Path:
        raise arxiv_fetch.NoSource("arXiv served a PDF for %s" % arxiv_id, http_status=403)

    monkeypatch.setattr(arxiv_fetch, "download_source", pdf_only)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 2
    assert reports[0]["exception"]["code"] == "NO_ARXIV_SOURCE"
    assert reports[0]["exception"]["http_status"] == 403


def pdf_only(arxiv_id: str, work_dir: Path) -> Path:
    from lit import arxiv_fetch

    raise arxiv_fetch.PdfOnly("arXiv served a PDF for %s, not TeX source" % arxiv_id, pdf=b"%PDF-1.4")


def test_a_pdf_only_paper_without_the_pdf_extra_names_it(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    from lit import arxiv_fetch, pdf_mineru

    monkeypatch.setattr(arxiv_fetch, "download_source", pdf_only)
    monkeypatch.setattr(pdf_mineru, "available", lambda: False)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 2
    assert reports[0]["exception"]["code"] == "NO_ARXIV_SOURCE"
    assert "[pdf] extra" in reports[0]["exception"]["reason"]


def test_a_pdf_only_paper_is_converted_from_its_pdf(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    from lit import arxiv_fetch, pdf_mineru, references

    items = json.loads((Path(__file__).parent / "data" / "mineru_content_list.json").read_text())
    items.insert(-2, {"type": "chart", "bbox": [0, 0, 500, 500], "page_idx": 1})  # no caption: kept
    monkeypatch.setattr(arxiv_fetch, "download_source", pdf_only)
    monkeypatch.setattr(pdf_mineru, "available", lambda: True)
    monkeypatch.setattr(pdf_mineru, "content_list", lambda pdf: items)
    monkeypatch.setattr(pdf_mineru, "crop_figures", lambda pdf, files, out_dir: None)
    monkeypatch.setattr(references, "resolve", lambda entries, arxiv_id, warnings: entries)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 0, reports
    assert reports[0]["parser"] == "mineru"
    stored = json.loads((collection / SLUG / paths.PAPER_NAME).read_text())
    assert stored["parser"] == "mineru" and len(stored["references"]) == 5
    assert (collection / SLUG / "chapters").is_dir()
    assert [f["number"] for f in stored["figures"]] == ["1", ""]
    assert "page1-0-0-500-500.png" in (collection / SLUG / "figures" / "FIGURES.md").read_text()


def test_a_metadata_failure_is_reported_and_writes_nothing(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lookup that failed once put a paper on disk as `anon_nd`.

    The title, the authors and the year build the slug, the index and the
    collection row. A lookup that answered `{}` gave a paper with none of them,
    a meaningless directory name, and an exit code of 0.
    """
    from lit import arxiv_fetch

    def refuse(arxiv_id: str) -> dict:
        raise arxiv_fetch.MetadataUnavailable("arXiv did not answer for %s" % arxiv_id)

    monkeypatch.setattr(arxiv_fetch, "fetch_metadata_by_id", refuse)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 2
    assert reports[0]["exception"]["code"] == "NETWORK_UNAVAILABLE"
    assert reports[0]["exception"]["host"] == "export.arxiv.org"
    assert not (collection / "anon_nd").exists()
    assert not list(collection.glob("*_nd"))


def test_an_identifier_arxiv_does_not_know_is_not_ingestable(
    gate_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty feed means arXiv holds no such paper. It never means `{}`."""
    from lit import arxiv_fetch

    monkeypatch.setattr(
        arxiv_fetch, "read_feed",
        lambda params: (DATA / "feed_empty.xml").read_text(encoding="utf-8"),
    )

    with pytest.raises(arxiv_fetch.NoSource):
        arxiv_fetch.fetch_metadata_by_id("2501.99999")


def test_an_arxiv_that_does_not_answer_raises(
    gate_off: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lit import arxiv_fetch

    def refuse(params: dict) -> str:
        raise RuntimeError("arXiv API request failed: timed out")

    monkeypatch.setattr(arxiv_fetch, "read_feed", refuse)

    with pytest.raises(arxiv_fetch.MetadataUnavailable):
        arxiv_fetch.fetch_metadata_by_id("2501.00001")


def test_metadata_comes_back_whole(gate_off: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from lit import arxiv_fetch

    monkeypatch.setattr(
        arxiv_fetch, "read_feed",
        lambda params: (DATA / "feed_quasielastic.xml").read_text(encoding="utf-8"),
    )

    found = arxiv_fetch.fetch_metadata_by_id("nothing-in-particular")

    assert found["title"]
    assert found["authors"]
    assert found["year"]


def test_a_revtex_bibliography_does_not_fail_the_ingest(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """revtex calls its bibliography `references`, and the removal knew one name.

    Left in place, the list is the paper's last chapter, and the guard that
    refuses a document whose references survived raises `PARSER_FAILURE` — a
    paper that is perfectly readable is reported as one needing a conversion by
    hand.
    """
    from lit import arxiv_fetch

    def revtex_source(arxiv_id: str, work_dir: Path) -> Path:
        source_dir = work_dir / "source"
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "paper.tex").write_text(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\section{Data Access}\n"
            "The tables are downloadable.\n"
            "\\begin{references}\n"
            "\\bibitem{barone} V. Barone, Eur. Phys. J. {\\bf C12} (2000) 243.\n"
            "\\end{references}\n"
            "\\section*{Appendix}\n"
            "The model is described here.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        return source_dir

    monkeypatch.setattr(arxiv_fetch, "download_source", revtex_source)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    assert reports[0]["status"] == "ingested"
    assert reports[0]["exception"] is None
    stored = (collection / SLUG / paths.TEXT_DIR / "01_data_access.jsonl").read_text(
        encoding="utf-8"
    )
    assert "Barone" not in stored
    titles = [chapter["title"] for chapter in reports[0]["chapters"]]
    assert "Appendix" in titles


def test_the_last_reference_does_not_take_the_appendix(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """An entry ends where its list does, not at the end of the file.

    Without that boundary the appendix was read as part of the last work
    cited, and the store held a reference whose text was the appendix.
    """
    from lit import arxiv_fetch

    def with_appendix(arxiv_id: str, work_dir: Path) -> Path:
        source_dir = work_dir / "source"
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "paper.tex").write_text(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\section{Results}\n"
            "The data are described.\n"
            "\\begin{references}\n"
            "\\bibitem{barone} V. Barone, Eur. Phys. J. {\\bf C12} (2000) 243.\n"
            "\\end{references}\n"
            "\\section*{Appendix}\n"
            "The model is described here.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        return source_dir

    monkeypatch.setattr(arxiv_fetch, "download_source", with_appendix)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    titles = [chapter["title"] for chapter in reports[0]["chapters"]]
    assert "Appendix" in titles
    store = (collection / "REFERENCES.md").read_text(encoding="utf-8")
    assert "The model is described here" not in store


def test_a_citation_the_store_cannot_answer_warns_and_ingests(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire
) -> None:
    """A tag that resolves to nothing is a property of the bibliography, not the text.

    The paper's own chapters, figures and anchors are complete, so the paper is
    ingested and citable; only the works it points out to cannot be looked up.
    Raising here would cost the caller an agent to discover nothing is broken.
    """
    # --no-references leaves the chapters citing the paper's own LaTeX keys,
    # and no record answers those.
    status, reports = run(collection, "--auto", ARXIV_ID, "--no-references")

    assert status == 0
    assert reports[0]["status"] == "ingested"
    assert reports[0]["exception"] is None
    codes = [warning["code"] for warning in reports[0]["warnings"]]
    assert "UNRESOLVED_CITATIONS" in codes
    assert reports[0]["checks"]["unresolved"]
    assert (collection / SLUG / "INDEX.md").is_file()
    assert reports[0]["collection_row"] == "added"


def test_a_store_defect_still_stops_the_ingest(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """A duplicate, a missing page or a stale record makes the store itself wrong.

    That is not one paper's bibliography being short: the store answers for every
    paper, so a defect in it is the caller's judgement and keeps raising.
    """
    real = check_references.check

    def duplicated(root, paper=None):
        found = real(root, paper)
        found["duplicates"] = [{"identity": "doi:10.1/x", "tags": ["a", "b"]}]
        return found

    monkeypatch.setattr(check_references, "check", duplicated)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 2
    assert reports[0]["exception"]["code"] == "REFERENCE_CHECK_FAILED"
    assert reports[0]["exception"]["duplicates"]


def test_a_defect_of_another_paper_stays_elsewhere(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture's own paper cites a key nothing answers. That is not ours."""
    calls = []
    real = check_references.check

    def counted(root, paper=None):
        calls.append(paper)
        return real(root, paper)

    monkeypatch.setattr(check_references, "check", counted)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    assert reports[0]["checks"]["ok"] is True
    assert reports[0]["checks"]["elsewhere"]["unresolved"] >= 1
    assert reports[0]["checks"]["pre_existing"] >= 1
    # One scoped call, and never a second pass to subtract from.
    assert calls == [SLUG]


def test_residue_comes_from_the_check_and_not_from_a_scan(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    from lit import arxiv_fetch

    original = arxiv_fetch.sanitise

    def with_residue(text: str) -> str:
        return original(text).replace("chi-square", "PH4")

    monkeypatch.setattr(arxiv_fetch, "sanitise", with_residue)
    status, reports = run(collection, "--auto", ARXIV_ID)

    codes = [entry["code"] for entry in reports[0]["warnings"]]
    assert "PLACEHOLDER_RESIDUE" in codes
    entry = next(item for item in reports[0]["warnings"]
                 if item["code"] == "PLACEHOLDER_RESIDUE")
    assert entry["count"] == len(reports[0]["checks"]["residue"])
    assert reports[0]["checks"]["residue"][0]["in"].startswith(SLUG + "/")


def test_index_only_rebuilds_the_counts(collection: Path, small_paper: dict,
                                        inspire_silent: FakeInspire) -> None:
    run(collection, "--auto", ARXIV_ID)
    index = collection / SLUG / "INDEX.md"
    index.write_text("# damaged\n", encoding="utf-8")

    status, reports = run(collection, "--index-only", SLUG)

    assert status == 0
    assert "| # | File | Words |" in index.read_text(encoding="utf-8")
    assert reports[0]["collection_row"] == "present"


def test_a_macro_defined_after_begin_document_is_expanded(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """LaTeX lets a definition sit in the body, and papers put \\beq there.

    Collected from the preamble alone, such a paper arrives with every display
    equation left in the prose and stripped down to the letters of its symbols.
    """
    from lit import arxiv_fetch
    from lit import blocks

    def defines_late(arxiv_id: str, work_dir: Path) -> Path:
        source_dir = work_dir / "source"
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "main.tex").write_text(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\newcommand{\\beq}{\\begin{equation}}\n"
            "\\newcommand{\\eeq}{\\end{equation}}\n"
            "\\section{Method}\n"
            "The rate follows from\n"
            "\\beq R = n \\sigma v \\label{eq:rate} \\eeq\n"
            "with the symbols as usual.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        return source_dir

    monkeypatch.setattr(arxiv_fetch, "download_source", defines_late)
    status, _ = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    stored = list((collection / SLUG / paths.TEXT_DIR).glob("*.jsonl"))
    kinds = [block for path in stored for block in blocks.read(path)]
    maths = [block for block in kinds if block["kind"] == "math"]
    assert [block["tex"].strip() for block in maths] == [
        "R = n \\sigma v \\label{eq:rate}"
    ]
    assert not any("sigma v" in block.get("text", "") for block in kinds)


def test_a_redefinition_of_section_does_not_hide_the_headings(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """`\\let\\Oldsection\\section` and a bold wrapper is a common preamble.

    Expanded, every heading becomes a command no scan knows, and the paper
    arrives as one undivided chapter cut at arbitrary paragraphs.
    """
    from lit import arxiv_fetch

    def bold_headings(arxiv_id: str, work_dir: Path) -> Path:
        source_dir = work_dir / "source"
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "main.tex").write_text(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\let\\Oldsection\\section\n"
            "\\renewcommand{\\section}[1]{\\Oldsection{\\bf #1}}\n"
            "\\section{Method}\n"
            "How the measurement was made.\n"
            "\\section{Results}\n"
            "What the measurement gave.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        return source_dir

    monkeypatch.setattr(arxiv_fetch, "download_source", bold_headings)
    status, reports = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    record = json.loads(
        (collection / SLUG / paths.PAPER_NAME).read_text(encoding="utf-8")
    )
    titles = [chapter["title"] for chapter in record["chapters"]]
    assert "Method" in titles and "Results" in titles


def test_a_definition_block_in_the_body_opens_no_chapter(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bare `\\section` inside a `\\let` line is not a heading."""
    from lit import arxiv_fetch

    def defines_in_body(arxiv_id: str, work_dir: Path) -> Path:
        source_dir = work_dir / "source"
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "main.tex").write_text(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\let\\Oldsection\\section\n"
            "\\renewcommand{\\section}[1]{\\Oldsection{\\bf #1}}\n"
            "\\newcommand{\\keV}{\\text{keV}}\n"
            "\\section{Method}\n"
            "A source at $3\\,\\keV$.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        return source_dir

    monkeypatch.setattr(arxiv_fetch, "download_source", defines_in_body)
    status, _ = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    record = json.loads(
        (collection / SLUG / paths.PAPER_NAME).read_text(encoding="utf-8")
    )
    assert [chapter["title"] for chapter in record["chapters"]] == ["Method"]
    stored = (collection / SLUG / paths.TEXT_DIR / "01_method.jsonl").read_text(
        encoding="utf-8"
    )
    assert "newcommand" not in stored
    assert "\\text{keV}" in stored


def test_expect_title_refuses_a_paper_that_is_not_the_one_asked_for(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire
) -> None:
    """The guard against an identifier recalled rather than read.

    Such an identifier resolves to a real paper and every stage after the fetch
    succeeds on it, so nothing else in the run can notice. The caller knows what
    it went looking for, and this is where it says so.
    """
    status, reports = run(collection, "--auto", ARXIV_ID,
                          "--expect-title", "angular momenta of neutron stars")

    assert status == 2
    assert reports[0]["exception"]["code"] == "TITLE_MISMATCH"
    assert reports[0]["exception"]["expected"] == "angular momenta of neutron stars"
    # Nothing was filed under a name nobody asked for.
    assert not (collection / SLUG).exists()


def test_expect_title_passes_on_a_substring_whatever_its_case(
    collection: Path, small_paper: dict, inspire_silent: FakeInspire
) -> None:
    status, reports = run(collection, "--auto", ARXIV_ID,
                          "--expect-title", "QUASIELASTIC scattering")

    assert status == 0
    assert reports[0]["status"] == "ingested"


def test_the_bibliography_is_tagged_against_the_collection_store(
        collection: Path, small_paper: dict, inspire_silent: FakeInspire,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The paper converts in a scratch root, but a new tag must not reuse one the
    collection's store already holds: two records would then answer to it."""
    from lit import references

    roots: list[Path] = []
    collect = references.collect

    def spy(source_dir, body, arxiv_id, literature_root, warnings):
        roots.append(literature_root)
        return collect(source_dir, body, arxiv_id, literature_root, warnings)

    monkeypatch.setattr(references, "collect", spy)
    status, _ = run(collection, "--auto", ARXIV_ID)

    assert status == 0
    assert roots == [collection]
