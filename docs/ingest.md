# Ingesting without an agent

`litdb add-paper --auto` does an ingest end to end. By default, this step is purely mechanical.
An agent may be called to resolve ambiguities in the paper's metadata if they arise.
The ingested paper is added to the common library in 
markdown format, broken down by chapters. Work cited by the ingested papers
is catalogued in the common reference store.

```bash
litdb add-paper --auto 2307.09241 1706.03621
```

**The exit code says who acts.**

| Exit | Means | Then |
|---|---|---|
| 0 | the collection holds the paper | nobody has to do anything |
| 2 | a structured exception, with a code | an agent decides, and runs the script again |
| 1 | a usage error, or an unusable argument | fix the command |

Two artefacts come out, and they are different sizes. The **full manifest** goes
to `<paper-dir>/paper.json`. It holds every reference the paper
cites, every label it defines, and everything else the conversion learned. The
**compact report** goes to stdout, as one JSON object on one line per paper. It
holds the identity, the chapter table, the counts and the warnings. It holds no
field that grows with the size of a bibliography, thus a paper that cites five
hundred works costs the same to report as one that cites five.

Every field of the report is always present. `null` and `[]` are answers, so a
reader never has to tell a missing value from an unknown one:

| Field | Holds |
|---|---|
| `schema` | `add-paper/report/1`. Check this before anything else. |
| `status` | `ingested`, `exception` or `error` |
| `slug`, `paper_dir`, `index`, `manifest` | where the paper and its files went |
| `title`, `authors`, `authors_total`, `submitted_year`, `publication`, `abs_url` | what the paper is |
| `parser` | `texsoup` or `fallback` |
| `chapters` | one entry per file: `file`, `number`, `title`, `words`, `named_anchors`, `bytes`, `subsections` |
| `figures`, `figures_missing` | how many, and how many have no file on disk |
| `references` | the counts of the merge |
| `checks` | the citation verdict, scoped to this paper, with `elsewhere` for the rest |
| `collection_row` | `added` or `present` |
| `warnings` | `{code, detail, count}` for each |
| `exception` | `{code, detail, …}`, or `null` |
| `next_action` | `none` or `handle_exception` |

The exception codes are `NO_ARXIV_SOURCE`, `TAG_COLLISION`, `TITLE_MISMATCH`,
`PARSER_FAILURE`, `SLUG_EXISTS`, `REFERENCE_CHECK_FAILED`,
`COLLECTION_INDEX_UNREADABLE` and `NETWORK_UNAVAILABLE`. Each one names a
question with no mechanical answer, and carries the fields the answer needs —
`TAG_COLLISION` carries the work that holds the name. Which paper a title means
is settled before the ingest, with `litdb find --title`: the ingest takes arXiv
identifiers only. `add-paper/SKILL.md` has a section for each code.

A warning names something the ingest went on past. The collection holds the
paper, and the report says what is imperfect about it:

| Warning | Means |
|---|---|
| `PARSER_FALLBACK` | TexSoup could not read the source, thus the chapters come from the fallback parser |
| `INSPIRE_NO_RECORD` | INSPIRE-HEP knows no record for this paper |
| `INSPIRE_NO_JOURNAL` | INSPIRE-HEP holds the paper, and names no journal for it |
| `INSPIRE_LOOKUP_FAILED` | the INSPIRE-HEP request itself failed |
| `BIBLIOGRAPHY_FAILED` | the bibliography could not be resolved, thus the citations of this paper stay unlinked |
| `UNRESOLVED_REFS` | a cross-reference label has no target in the source, and keeps its `[ref: …]` marker |
| `FIGURE_SOURCE_MISSING` | the archive holds no file for a figure the text names |
| `FIGURE_CONVERTER_MISSING` | the converter for that figure format is not installed |
| `UNVERIFIED_REFERENCES` | neither INSPIRE-HEP nor Crossref confirmed a reference, thus its row is marked |
| `PLACEHOLDER_RESIDUE` | a chapter still holds a `PH<digits>` marker or a control character |
| `RATE_GATE_LOCAL` | nothing can write the collection root, thus the lock holds inside this process alone |

`PLACEHOLDER_RESIDUE` comes from the `residue` field of the citation check, which
names the files. The check is the one thing that scans for residue, so the driver
scans no chapter itself: two scans are two definitions of residue, and they
drift apart.

`litdb add-paper --index-only <slug>` renders the paper again from `paper.json`
and the files, and refreshes the paper's row in the collection table. That is
what brings a preprint up to date once INSPIRE reports where it was published.

**One request at a time, enforced in code.** The request gate holds each host to
the pace its API asks for: three seconds for arXiv, half a second for INSPIRE-HEP
and for Crossref. It takes an exclusive lock on
`<literature-root>/.api-gate.json` for the length of each request. The lock is a
file, thus a second shell, or an agent beside a running ingest, cannot double
the rate between them.

The collection that lock belongs to is the one the caller named. Every script
that takes `--literature-root` passes it to the gate, so a run started from
another directory locks the same collection and waits its turn. The gate locks a
collection and never makes one: a gate that made one would leave an empty
`literature/` behind in whatever directory a script ran from, and would take its
lock there instead.

The limit counts requests, and not agents. One command can therefore resolve the
references of one paper while it downloads the next. A collection root that
nothing can write gives a lock inside one process, and the report says so with
`RATE_GATE_LOCAL`.

**A downloaded source is kept.** The e-print arXiv sent is stored, unchanged, in
a cache that outlives the ingest, so a paper converted again — to fix it, or
after a change to the conversion — reads its source from disk instead of
downloading it again. A PDF-only submission is kept as well.

**A PDF-only paper is converted from its PDF**, when the `[pdf]` extra is
installed (`pip install ".[pdf]"`: about 2.5 GB with its models on a Mac, and far more on Linux, where torch brings its CUDA libraries). Without it the
paper ends in `NO_ARXIV_SOURCE`, with a `reason` that names the extra.
An old submission that arXiv holds as PostScript (an archive with a `.ps` and
no `.tex`) takes the same path: Ghostscript turns it into one PDF, the file of
most pages (the text) first.
`lit/pdf_ingest.py` reads the PDF with MinerU (`lit/pdf_mineru.py`), a scan
without a text layer included, and writes the same chapters, figures and
`paper.json` as the TeX path, with `parser` set to `mineru`:

- The chapters are cut at the level-1 headings. What comes before the first
  one is chapter 0, "Front matter": the title, authors and abstract again, or
  the whole body of a letter whose only heading is "Acknowledgments". A paper
  with no heading at all is one chapter, "Text".
- The bibliography is resolved as for a TeX paper. A numeric citation, "[3]",
  "[3, 5]" or "[5–7]", becomes a `[cite: ...]` marker when the bibliography holds
  every number in it, its entries numbered "[3]" or "3.". An unnumbered
  bibliography links nothing. Author-year citations and cross-references
  ("Eq. (3)") stay plain text.
- Each figure is cropped from its page, and no figure or table is dropped. One
  with no "Figure 3:" caption stays, unnumbered, with whatever caption text it
  has; a table MinerU read no rows for stays as the crop of it, captioned
  "Table 3: …", and so does an equation it could not read. The notes under a
  table or figure join its caption. Captions on a
  page of their own, with the figures on the pages after (old journals), are
  paired in order when their counts agree; otherwise both stay as they are.
- The report carries the warning "converted from the PDF by MinerU": the maths,
  the tables and the reading order can be wrong.

`docs/pdf-tournament.md` holds the comparison that chose MinerU. It takes about
1 s a page with a text layer and 2.5 s a scanned page on an M3 Pro, and about
6.5 GB of memory.

| Variable | Means |
|---|---|
| `LITERATURE_SOURCE_CACHE` | the cache directory, by default `~/.cache/litdb/source` (`$XDG_CACHE_HOME/litdb/source`); empty turns the cache off |
| `LITERATURE_SOURCE_CACHE_MB` | the most the cache holds, in MB, by default 2048; `0` turns it off |

A file is `<cache>/arxiv/<identifier><suffix>`, where the suffix (`.tar.gz`,
`.tex.gz`, `.tar`, `.tex` or `.pdf`) says what arXiv sent. When the cache grows
past its limit, the files read least recently go first. The ingest downloads the version that
arXiv's metadata names and records it in `paper.json` as `arxiv_version`, so a
cached file is one version and never goes stale: `<cache>/arxiv/2307.09241v2.tar.gz`.
The metadata request and the INSPIRE-HEP lookups are not cached.
