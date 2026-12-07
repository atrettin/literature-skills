# PDF converter tournament

Which PDF converter should back `litdb` for papers without TeX? Each entrant
is scored by `lit/pdf_bench.py` against the stored TeX conversions of the
corpus: 32 arXiv papers, 22 `dev` and 10 `holdout`.

## Rules

- **The ranking number is `overall`.** It is the weighted mean of the scores
  (`WEIGHTS` in `lit/pdf_bench.py`), renormalised over those that are not None,
  and it was fixed before the tournament:
  - text 50% (`text_order` 0.25, `text_recall` 0.125, `text_precision` 0.125);
  - structure 25% (`headings_f1` 0.15, `paragraphs` 0.10);
  - math 15% (`math_recall` 0.05, `math_tex` 0.10);
  - captions 10% (`figure_recall` 0.05, `table_recall` 0.05).
- **Two variants.** `text` is the arXiv PDF. `scan` is the same pages as
  grayscale JPEG images, slightly rotated, noised and blurred, with no text layer.
- **Tune on `dev` and report `holdout` once.** Iterate with `--quick` (6 short
  dev papers). Screening and the per-step dev runs use `--max-pages 40`, which
  leaves 19 of the 22 dev papers. Holdout runs in full, including a 191-page
  paper.
- **Report scorer quirks; don't exploit them.** Splitting text to game
  `paragraphs` is an example.
- **The eyeball set** is 4 old PDF-only papers that have no ground truth:
  `hep-ex/9904001`, `hep-ph/0403168`, `hep-ph/0506116` and `nucl-th/0601045`,
  in `~/.cache/litdb/source/arxiv-pdf/`. They are read by hand at the end, with
  `run --pdf … --keep DIR`.
- **Entrants append to this file** with one `cat >> … <<'EOF'` each. Nobody
  rewrites what others wrote.

## Baseline: `lit.pdf_bench:pdftotext`

| split | variant | overall | text_order | text_recall | text_precision | headings | paragraphs | s/paper |
|---|---|---|---|---|---|---|---|---|
| dev | text | 0.450 | 0.699 | 0.951 | 0.711 | 0 | 0.415 | 0.15 |
| holdout | text | 0.422 | 0.696 | 0.982 | 0.689 | 0 | 0.388 | 0.09 |
| any | scan | 0.000 | | | | | | |

## Round 1: screening

Each tool runs out of the box through the shared adapter `lit/pdf_markdown.py`,
with `--split dev --max-pages 40`, one tool at a time. RAM is the peak resident
set of the run.

| tool | version | device | overall text | overall scan | text_order t/s | headings t/s | math_tex t/s | s/paper t/s | venv + models | peak RAM | crops figures | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|

## Round 2: tuning

The entrants' sections follow, appended in the order they finished.
