---
name: add-paper
description: Adds a paper to the literature collection when its arXiv identifier is known, locally or on the literature server, and handles what the ingest reports. Use when the user asks to add, ingest or download a paper. Without an arXiv identifier, find it with the find-papers skill first.
---

# Add a paper to the literature

This skill adds a paper **whose arXiv identifier you have**. It does not search.

**Start here.** Which of these is true?

1. **You have the arXiv identifier, and it comes from a search result, from
   `litdb lookup`, or from the user.** Go to step 1 below.
2. **You have a link to arXiv**, such as `arxiv.org/abs/2307.09241` or
   `arxiv.org/pdf/2307.09241`. The part after `abs/` or `pdf/` is the
   identifier. Do not open the link. Go to point 1.
3. **You have a title, part of a title, an author, a year or a DOI, but no
   identifier.** Stop here. Load the `find-papers` skill and follow its section
   "Find one paper you can name". Come back with the identifier it settles.
4. **You remember an identifier, and nothing you read gave it to you.** Treat it
   as unknown, in both places: a remembered identifier is often the identifier
   of another paper. Go to point 3.

**A paper the collection holds already** (`held_as` in a `find` result names a
directory): locally, there is nothing to add. Report its `held_as` and stop. Do
not run `litdb add-paper` on it. On the server, `add` it: it is `listed` in your
library at once, with no ingest.

Never search arXiv any other way: no `curl`, no web fetch, no script of your
own. `find` and `add` are the only ways in.

The literature database holds papers as plain text, split into chapters. Agents
read it with the `use-literature` skill. The paper comes from arXiv, because
arXiv is the only source that carries the TeX. INSPIRE-HEP says where it was
published, and the ingest asks it. Never read a chapter during an ingest: the
ingest measures every number that `paper.json` holds.

## Step 1. Which place?

`use-literature` says how to choose between the literature server and the local
collection. Then go to the section for that place. Do not read the other one.

## On the literature server

1. Call `add` with the identifiers of every paper the user asked for:
   `add(arxiv_ids=[...])`. Give `library` only when the user named a library
   that is not the default one.
2. Read each entry of `results`:

   | `outcome` | What it means | What you do |
   |---|---|---|
   | `listed` | The collection held the paper. It is now in the library. | Report the `slug`. Done. |
   | `queued` | An ingest job started. `job` is its number. | Go to point 3. |
   | `refused` | `error` says why. | If `error` says "not an arXiv identifier": go back to "Start here", point 3, for that paper. If it says there is no library of that name: call `libraries`, and use a name it lists, or `create_library` when the user asked for a new library. Otherwise report the error. |

3. Call `ingest_status(job=..., wait=300)`. The job is `jobs[0]` of the
   answer. If `jobs` is empty, report that the server does not know the job,
   and stop.
4. While `jobs[0].status` is `queued` or `running`, call it again, at most 12
   times in all. After that, tell the user the job number and that it is still
   running, and stop.
5. `jobs[0].status` is `done`: report `jobs[0].slug`, and those fields of
   `jobs[0].report` that the local section lists under "exit 0" (a paper that
   was there already has only `slug`). Done.
6. `jobs[0].status` is `failed`: report `report.exception.code` and
   `report.exception.detail` when the report has them, and `report.error`
   otherwise. The server's admin resolves it on the Ingests page. Do not try to
   fix it, do not start a `paper-ingestor` agent (it works on the local
   collection only), and do not add a different paper instead. The code
   `NO_ARXIV_SOURCE` means arXiv has no source the server can convert: a
   PDF-only paper on a server built without PDF conversion, or no answer at
   all. Say that it cannot be ingested there.

The rest of this skill is about the local collection.

## On the local collection

Run every command from the root of the project, so that `literature/` resolves.
The collection is at `$LITERATURE_ROOT` when that variable is set. If it is not
set, it is `literature/` in the project. `litdb` reads the variable itself, thus
you do not give `--literature-root`.

### Step 2. Run the ingest

```bash
litdb add-paper --auto ARXIV_ID [ARXIV_ID …]
```

Give the identifiers of every paper the user asked for, in one command. The
command takes identifiers only. A title is refused with exit 1.

For an identifier from a `litdb lookup` record marked `verified: false`, add
`--expect-title "PART OF THE TITLE"`: such a record may carry a wrong
identifier. The ingest then refuses the paper unless its arXiv title holds that
text, and raises `TITLE_MISMATCH`.

It prints one JSON object per paper, one object per line. **The exit
code says who acts:**

| Exit | What it means | What you do |
|---|---|---|
| 0 | The collection holds the paper. | Report the fields below. Stop. Open no chapter. |
| 2 | A structured exception. | Read `exception.code`. Go to the section for it. |
| 1 | A usage error. Nothing was ingested. | If `error` says "not an arXiv identifier": go to "Start here", point 3, for that entry. Fix it or remove it, then run the command again with the queue. Otherwise report the error. |

On exit 0, report these fields of the report, and nothing else:

`slug`, `index`, `title`, `publication.journal`, `arxiv_id`, how many chapters
and how many words, `parser`, every entry of `warnings`, the counts of
`references`, and the counts of `checks.elsewhere` in one line.

`checks.elsewhere` counts the defects of the other papers. Leave those alone.
They belong to papers this run did not touch.

### Step 3. Handle an exception

The report carries `exception`, with a `code` and a `detail`. Each code below
says what it means and what to do. **A code that is not in this list is one you
must report and never guess at.**

#### `NO_ARXIV_SOURCE`

arXiv served an empty archive or an HTTP error, or a PDF or PostScript while
the `[pdf]` extra is not installed. `http_status` and `reason` say which. Such a
paper is converted from its PDF when the extra is installed; a `reason` that names the
extra means it is not, and the user decides whether to install it (several GB).
The `paper-ingestor` agent cannot help. Do not start it, and do not retry the
ingest. Report the paper as not ingestable. **Substitute no other paper.**

A paper converted from its PDF carries the warning "converted from the PDF by
MinerU". Its maths, tables and reading order can be wrong, and only numeric
citations are linked: quote it with that in mind.

#### `TAG_COLLISION`

The name this paper wants belongs to a different work. `slug` is the name,
`held_by` says what holds it, `held_arxiv_id` names the work that has it, and
`suggested_slug` carries one more title word.

Nothing reassigns a tag once a work has it. The tag sits in the chapter files of
every paper that cites that work. Decide which work owns the name. Then run the
ingest again with `--slug <name>` for the other work.

#### `PARSER_FAILURE`

TexSoup failed and the regex fallback found no section, or the conversion
produced no chapter holding text. `main_tex` names the file it tried, and
`sections_found` says how many sections it found. Report the failure. The paper
needs a conversion by hand, or none.

An empty `main_tex` and a `detail` that names MinerU mean the paper had no TeX
and its PDF conversion failed (out of memory, models missing). There is no TeX
to convert by hand: report the `detail`.

#### `TITLE_MISMATCH`

You gave `--expect-title`, and the paper the identifier serves is not the one
you went looking for: `arxiv_id` is the identifier, `title` is what it is, and
`expected` is the text you asked the title to hold. A remembered identifier
resolves to a real paper, and every stage after this would succeed on it. Do
not ingest it. Find the right identifier with the `find-papers` skill, section
"Find one paper you can name", and run the ingest again with that identifier.

#### `SLUG_EXISTS`

The paper directory is already there, and the caller gave no `--force`.
`existing_arxiv_id` says which paper it holds.

- `existing_arxiv_id` is the identifier you gave: the collection holds this
  paper already. Report `slug` and stop. Never use `--force` for this.
- It is another identifier: ask the user whether to replace that paper. Re-run
  with `--force` only when the answer is yes.

`--force` empties the paper directory first, which deletes `paper.json` with
everything else. Every value in it is derived, so the ingest writes it again.

#### `REFERENCE_CHECK_FAILED`

The paper is on disk and the collection lists it. Its citations are what failed.
The exception carries `unresolved`, `duplicates`, `missing_pages` and `residue`,
each already scoped to this paper, and `elsewhere` for the rest of the
collection.

The exception fires when `duplicates`, `missing_pages` or `stale` is non-empty.
`unresolved` alone does not: the ingest reports it as the warning
`UNRESOLVED_CITATIONS`, and the paper stays, with exit 0. `stale` alone does
fire it, with every field below empty: a record claims to be held in full at a
paper directory that is not there, because the paper was removed or its
directory moved. No command enumerates which record is stale, and the
exception does not name it. Report the defect to the user, with the slug: the
record still answers the citation it holds, and re-ingesting the paper it names
writes the directory again.

- `unresolved` — a chapter cites a tag no record answers. Say so. The claim that
  citation supports cannot be traced until it resolves.
- `missing_pages` — the record is there and the page its citation opens is not.
  Run `litdb references --render-only`, which writes them.
- `duplicates` — one work holds two records, so its citations are split.
- `residue` — a chapter holds a `PH<number>` where the paper wrote something
  else, or a control character. Nothing repairs the text in place. Re-run the
  ingest with `--force`.

#### `COLLECTION_INDEX_UNREADABLE`

`literature/README.md` holds no table with a Title column and a Year column
under a separator row. `path` and `reason` say what was read. Repair the table
by hand, then re-run with `--index-only <slug>`.

#### `NETWORK_UNAVAILABLE`

An API did not answer after its retries. `host` and `reason` say which. Report
it and try again later. This is not a fault of the paper.

## What the ingest writes (local collection)

### `literature/<slug>/`

| Path | What it holds | |
|---|---|---|
| `paper.json` | what the paper is: metadata, one entry per chapter, every label and every reference the conversion found | stored |
| `text/NN_<title>.jsonl` | the words, one JSON block per line, long sections split | stored |
| `figures/<name>.png` | one cropped PNG per figure | stored |
| `figures_raw/` | the paper's own figure files, never deleted | stored |
| `INDEX.md` | the identity table, the abstract, and one row per chapter | rendered |
| `chapters/NN_<title>.md` | the same words, for a person to read | rendered |
| `figures/FIGURES.md` | the caption of each figure | rendered |

The ingest stores the paper and then renders it, in whichever flavor
`literature/.collection.json` records. The rendered files can be thrown away and
written again with `litdb render`; the stored ones cannot.

The identity table of `INDEX.md` holds `Authors`, `Submitted`, `Published`,
`Journal`, `DOI`, `arXiv`, `Ingested` and `Parser`, and an `Erratum` row under
`Journal` when the paper has one. `Submitted` is the arXiv year and always has a
value. A paper INSPIRE reports no publication for says `preprint` in `Published`
and `—` in the other two. The slug keeps the submission year, whatever
`Published` says.

The chapter table has five columns:

```markdown
| # | File | Words | Named anchors | Subsections |
|---|---|---|---|---|
| 7 | [07_form_factors.md](chapters/07_form_factors.md) | 1435 | 15 | 7.1 Generic Dipole Form |
```

`Words` says where the substance of the paper is. `Named anchors` counts the
`sec-`, `eq-`, `fig-` and `tab-` anchors. It leaves the `pN` paragraph anchors
out, because every long paragraph carries one and their count merely repeats
`Words`. The named anchors say something else. A report can cite a chapter that
labels its equations more finely than a chapter of plain prose, and that is the
difference this column shows.

### `literature/README.md`

One row per paper, in order of the arXiv submission year, newest last:

```markdown
| [<Title>](<slug>/INDEX.md) | <first author> et al. | <year> | <journal> | <one sentence> |
```

The last cell holds the first sentence of the abstract. A second run on one
slug writes the Journal cell and changes nothing else. That is what brings a
published preprint up to date.

### The reference store

The ingest folds every work the paper cites into `.references.jsonl`, rewrites
`REFERENCES.md` and `references/` from it, and turns each `[cite: …]` marker in
the chapters into the link a reader follows:
`([Lipari, 2002](../../references/lipari_2002_neutrino_oscillation_neutrino_cross.md))`.

The `references` block of the report counts what happened:

| Field | What it means |
|---|---|
| `cited` | works this paper cites |
| `added` | works this paper is the first here to cite |
| `updated` | works already known, which now list this paper too |
| `unchanged` | works already known and already listing it — a re-run |
| `unverified` | rows of the whole store whose identity nothing confirmed |
| `retagged` | citations repointed, because the store knew a work by another tag |
| `held` | works of the store this collection also holds in full |

Tell the user the count of unverified references. Those rows are marked ⚠: their
fields come from a citing paper's own bibliography, and may be wrong.

Resolve a tag with `litdb lookup`, and never by reading `REFERENCES.md`:

```bash
litdb lookup <tag>
```

## Refresh a paper that is already there (local collection)

A preprint gets published later. Look it up again:

```bash
litdb inspire <arxiv_id>
```

Then edit the `publication` block of the paper's `paper.json`, and re-run
`litdb add-paper --index-only <slug>`. That renders the paper again — `INDEX.md`,
the chapters and `FIGURES.md` — and writes the Journal cell of its row in
`literature/README.md`. Nothing else changes: do not re-fetch, do not pass
`--force`, and never edit a rendered file. The text of the paper did not change.
Only what is known about it did.

## Rules

- The papers are copyrighted. Never commit a file under `literature/`.
- Never copy a long passage from a chapter into `docs/` or another tracked file.
- Report each warning of the report to the user.
- **`litdb` sends one request at a time.** Its request gate holds every command
  to the pace each API asks for, and it does so across processes. One command
  therefore ingests a whole queue of papers. Pass every identifier to that one
  command. Do not call these APIs from two agents at once.
- Never read a chapter during an ingest. The ingest measures every number that
  `paper.json` holds. A paper that you read to restate those numbers costs the
  context that the task itself needs.
- Before you report a paper as missing from arXiv, work through the identity
  checks of `find-papers` ("Find one paper you can name"). Most papers that
  look missing are one of its three known false negatives.
- Never ingest a paper other than the one asked for. When only a similar paper
  exists, report the difference and add nothing.
- Never delete `figures_raw/`. It is the only copy of the paper's own figure
  files, and every conversion is redone from it.
- Never write a journal reference that no lookup returned. A paper INSPIRE does
  not hold, or holds without a publication, is recorded as a preprint. Guessing
  the journal puts a wrong citation into every document that later cites it.
- Never edit `literature/REFERENCES.md` or `literature/references/` by hand.
  Both are rendered in full from `.references.jsonl` on every run, so an edit is
  discarded at the next one. Fix the store, or fix what put the wrong value there.
- Never fill in a ⚠ row from memory. A reference nothing could confirm stays
  unconfirmed until a lookup confirms it. That mark is what tells a later reader
  the row may be wrong.
