# Developing

```bash
git clone https://github.com/atrettin/literature-skills.git && cd literature-skills
python3 -m venv .venv
.venv/bin/python -m pip install --editable ".[rerank,dev]"
.venv/bin/python -m pytest
.venv/bin/python -m pyright
```

`pytest.ini` puts the repository root on the path, so the suite tests the working
tree and not whichever copy happens to be installed.

## The layout

Everything is one package, `lit/`. A module is either a command, or work that
the commands share.

| Module | Holds |
|---|---|
| `__main__.py` | the `litdb` command: the subcommand table, and a lazy import of the module behind the name given |
| `cli.py` | the parser, `--literature-root`, the JSON printer, the exit codes |
| `text.py` | normalising a title, a name on disk, a table cell, an author list, a sentence |
| `paths.py` | where things are in a collection, and which files a citation can be in |
| `init_collection.py` | starts an empty collection and makes git ignore it |
| `http.py` | one gated GET, and the header that identifies us to an API |
| `source_cache.py` | the size-limited cache of downloaded sources |
| `rate_gate.py` | one request at a time to each host, across processes |
| `reference_store.py` | `.references.jsonl`: the records, their tags, and merging one into another |
| `add_paper.py` | the ingest driver, which calls the stages below and prints the report |
| `arxiv_fetch.py`, `convert_figures.py`, `references.py` | the conversion stages: source, chapters, figures, bibliography |
| `pdf_ingest.py`, `pdf_mineru.py`, `pdf_markdown.py` | a PDF-only paper: MinerU's reading of the PDF as blocks, then chapters (the `[pdf]` extra) |
| `pdf_bench.py` | scores a PDF converter against the TeX conversions |
| `blocks.py` | the stored form of a chapter: one JSON block per line, and the parse that builds it |
| `render.py`, `render_report.py` | what a person reads: the collection in one flavor, and the `lit:` markers of a report resolved into links |
| `write_index.py`, `collection_index.py`, `update_references.py` | the rendered views: `INDEX.md`, the collection table, `REFERENCES.md` and the pages |
| `arxiv_search.py`, `arxiv_discover.py`, `rerank.py`, `paper_facts.py`, `identity.py` | finding a paper on arXiv, and deciding which paper it is |
| `inspire_lookup.py`, `inspire_citations.py`, `collection_overlap.py` | INSPIRE-HEP: where a paper was published, what cites it, what it shares with the collection |
| `check_references.py`, `check_report.py`, `search_literature.py`, `reference_lookup.py`, `terminology_scan.py` | reading and checking what the collection holds |

## The tests

They cover the parts that fail quietly: the queries the commands send to arXiv,
the ranking, the answers the collection gives about a paper, the citations
written into the chapters, the citations written into a report, the queries sent
to INSPIRE for the citation graph, the phrase search over the text of the papers
(`tests/test_search_literature.py`), and which collection a command reads.

They call no network. `tests/data/` holds the arXiv responses they run against.
`tests/data/collection_fixture/` holds the collection they check against. That
directory is not called `literature`, because git ignores every directory of
that name.

One group of tests does call arXiv. It is deselected by default:

```bash
.venv/bin/python -m pytest -m network
```

Those tests assert what the queries depend on at arXiv:

- A quoted phrase finds far fewer papers than the same words joined with `AND`.
- An unknown field returns no results and no error.
- A category excludes its subcategories.

Each of these can change at arXiv rather than here, and arXiv reports none of
them as a failure. Run this group when a search returns the wrong kind of
answer.

The LaTeX-to-Markdown conversion has no unit tests. To exercise it end to end,
ingest a real paper and then run the reference check.

A change to the conversion that fixes one paper can break another. A second
deselected group converts every paper of the local collection (`LITERATURE_ROOT`)
again and compares the chapters, labels and figures with what the collection
stores. Run it after a change to the conversion, before you call the work done:

```bash
.venv/bin/python -m pytest -m reingest                     # every paper
.venv/bin/python -m pytest -m reingest -k "smith_2019 or doe_2021"
```

It takes the metadata from `paper.json` and resolves no bibliography, so the
only request it sends is the download of a source that the source cache does not
hold yet (see [ingest.md](ingest.md)). The baseline is the stored collection: a
paper that an older conversion ingested can differ for reasons the current
change did not cause. Read each diff and decide whether the new text is better
or worse. A paper ingested before `paper.json` recorded `arxiv_version` is
compared with arXiv's latest version, so it differs once arXiv has a newer one;
ingest it again to pin its version. A paper whose `parser` has no converter in `tests/test_reingest.py`
is skipped. `pyrightconfig.json`
configures the type checks.

## Validating a PDF conversion

A PDF conversion is scored against the TeX conversion of the same paper. Each
paper ingested from TeX is a labelled example: its stored blocks are the truth,
and its arXiv PDF is the input. `lit/pdf_bench.py` holds the pipeline:

```bash
.venv/bin/python -m lit.pdf_bench fetch          # the PDFs, and a scanned copy of each
.venv/bin/python -m lit.pdf_bench run --converter lit.pdf_bench:pdftotext --out run.json
litdb add-paper --auto $(.venv/bin/python -m lit.pdf_bench candidates 30)   # grow the corpus
```

`fetch` stores each PDF in the source cache as `arxiv-pdf/<id><version>.pdf`. It
also writes an image-only copy to `~/.cache/litdb/pdf-bench/`: the pages are
rendered in grayscale at 300 dpi, then slightly rotated, noised, blurred and
saved as JPEG. The copy stands in for an old paper that was scanned from print,
which only OCR can read. `--dpi` and `--clean` (no damage) make other variants.
The damage comes from the `SCAN_*` constants, which the file name does not
record, so delete the old copies after a change to those constants.

`run` scores a converter on both variants and prints one table for each. The
converter in use is `lit.pdf_mineru:convert`, which needs the `[pdf]` extra;
`MINERU_CACHE=DIR` keeps MinerU's output per PDF, so a change of the mapping
scores again in seconds. A
converter is a function `convert(pdf, work_dir) -> list[dict]` that returns
blocks in the stored form (`lit/blocks.py`). The docstring of `lit/pdf_bench.py`
defines the scores. `pdftotext` is the baseline: it gives the floor on `text`,
and about zero on `scan`. `--keep DIR` writes the converted blocks, for reading
them beside the stored text.

## Tuning

[TUNING.md](../TUNING.md) lists the numbers that decide how good an answer is.
They do not decide whether the answer is correct. Three examples:

- how far the search widens when it finds little,
- which cross-encoder puts the results in order,
- how much of a paper one chapter holds.

Nobody measured these numbers. Each one is a judgement. Read that file before
you change one. Add a row to it when you introduce another.
