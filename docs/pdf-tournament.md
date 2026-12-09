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
set of the run. (The adapter was removed once MinerU was chosen, which reads its
content list instead; the helpers MinerU used moved into `lit/pdf_mineru.py`.
Git history keeps it, for a converter that writes Markdown.)

| tool | version | device | overall text | overall scan | text_order t/s | headings t/s | math_tex t/s | s/paper t/s | venv + models | peak RAM | crops figures | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| granite | granite-docling-258M-mlx in docling 2.156 [vlm], mlx-vlm 0.8.3 | MLX (Metal) | 0.825 | 0.817 | 0.817 / 0.829 | 0.703 / 0.693 | 0.781 / 0.764 | 118 / 114 | 1.9 GB + 9 MB | 3.25 GB | yes | 18 papers; repetition loops on numeric tables |
| mineru | mineru 4.3.0 (torch 2.15) | MPS | 0.810 | 0.813 | 0.811 / 0.820 | 0.744 / 0.733 | 0.764 / 0.763 | 19.5 / 51.4 | 1.6 GB + 840 MB | 5.7 GB | no | pipeline (tier "basic"), no VLM; 19 papers, 0 errors |
| grobid | grobid/grobid:0.9.0-crf | CPU (Docker, arm64) | 0.787 | 0.682 | 0.822 / 0.657 | 0.684 / 0.606 | 0.354 / 0.153 | 1.9 / 11.2 | 157 MB venv (ocrmypdf) + 1.72 GB image | container ~3.8 GB | no (coordinates only) | 18 papers; formulas as plain text; scans OCR'd by Tesseract |
| docling | 2.156.0 | MPS; formulas on CPU | 0.779 | 0.748 | 0.769 / 0.724 | 0.644 / 0.505 | 0.722 / 0.687 | 437 / 345 | 1.4 GB + 1.3 GB | 4.34 GB | yes | **--quick (6 papers)**: ~145 s/page |
| marker | marker-pdf 2.2.1 | CPU (ONNX Runtime) | 0.774 | 0.776 | 0.818 / 0.819 | 0.614 / 0.615 | 0.530 / 0.509 | 8.0 / 8.9 | 506 MB + 109 MB | 2.5 GB | no | mode "fast" off CUDA; 1 of 19 papers crashes, left out of the means |
| paddleocr_vl | PaddleOCR-VL 0.9B (pipeline v1), paddleocr 3.8.0, mlx-vlm 0.8.3 | VLM on Metal, layout on CPU | 0.686 | 0.708 | 0.755 / 0.754 | 0.661 / 0.668 | 0.578 / 0.701 | 124 / 168 | 1.8 GB + 4.2 GB | 2.6 GB + mlx server | yes | **--quick (6 papers)**; figure_recall 0.03 (captions in `<div>`) |
| pymupdf | pymupdf4llm 2.2 | CPU (Tesseract 150 dpi) | 0.662 | 0.591 | 0.760 / 0.605 | 0.704 / 0.472 | 0.000 / 0.000 | 20.1 / 24.0 | 282 MB + 0 | 1.67 GB | yes | 18 papers; writes no maths |

The quick-6 rows are not comparable with the full ones: on the same 6 papers,
mineru scores 0.772 / 0.775 and marker 0.722 / 0.724. The sections below give
each tool's failure modes; grobid's numbers come from its dev run
(`runs/screen-grobid.json`), which finished after its section was written.

## Round 2: tuning

The entrants' sections follow, appended in the order they finished.

### OXR track (remote API)

**API.** SoMark OXR-1.0 (1.3B VLM plus a D-FINE layout model) through SoMark's free hosted API, `https://free-oxr.somark.ai/api/v1`, which needs no key. `lit/pdf_oxr.py` (158 lines) is a plain `requests` client: `POST {base}/parse/sync`, multipart `file`, `api_key=dummy`, `output_formats=markdown,json`, `element_formats={"image":"none","table":"html"}`. The base URL comes from `LITERATURE_OXR_URL`, and the same route serves a self-hosted `oxr serve` (code read in `oxr/server/routes.py`). Calls run strictly serially, and a 429 or 5xx response is retried after `Retry-After`. No rate limit was stated, and no 429 was seen. With `LITERATURE_OXR_CACHE`, the client caches each raw response by PDF hash and options, so the tuning steps re-mapped stored responses and uploaded nothing new. The `s/paper` values below therefore come from the screening and holdout runs.

**Latency.** About 1.9–2.0 s/page for text PDFs (16–19 pages in 30–38 s; 4 pages in 15 s, which shows a fixed queue overhead). Scans took about 2.5–8 s/page (9–94 s/paper) because the uploads are larger. The free endpoint queues requests, so these times measure SoMark's load, not the model.

**Limits of the free endpoint, which caused all failures.** (1) Page cap: a PDF with ≥22 pages gets HTTP 400 `{"code":1133,"message":"file exceeds limit"}`, and 20 pages still pass. (2) Size cap: an upload of ≥10.6 MB gets HTTP 413, from the app (`file too large`) or, for big files, from the nginx front end. 10.1 MB still passes, so the cap is probably 10 MiB. Our 300 dpi JPEG scans are ~0.5 MB/page, so in practice scans are capped at ~19 pages. I did not split PDFs into chunks to get around these caps. A self-hosted server has neither cap.

Screening (`--split dev --max-pages 40`, shared adapter, OXR Markdown unchanged). The free API's caps reject 8 of the 19 text papers and 9 of the 19 scans, so the means cover **11 text / 10 scan papers** (≤20 pages; the scan set additionally drops jaderberg at 11.3 MB):

| tool | version | device | overall text | overall scan | text_order t/s | headings t/s | math_tex t/s | s/paper t/s | venv + models | peak RAM | crops figures | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| SoMark OXR (free API) | OXR-1.0, API 2026-12-07 | remote API | 0.819 | 0.815 | 0.828 / 0.839 | 0.709 / 0.707 | 0.810 / 0.800 | 28 / 47 | 31 MB (client only) | 130 MB (client) | no (`image=none`; boxes in JSON) | 11/19 text, 10/19 scan: free API caps 20 pages and ~10 MB; scan ≈ text, since OXR rasterises anyway |

Tuning, dev, same ≤20-page subset (11 text / 10 scan), on cached responses:

| step | change | dev overall text / scan | key sub-scores (text) |
|---|---|---|---|
| 0 | screening: Markdown → `pdf_markdown.to_blocks` | 0.819 / 0.815 | text_prec 0.833, headings 0.709, paragraphs 0.641, math_tex 0.810 |
| 1 | map the structured JSON instead of the Markdown. `Title` → heading, with the level from the numbering (`2.1` → 2; roman `II.` → 1; `A.` → 2 under roman sections, else an appendix at level 1); the first `Title` (the paper's title) → paragraph. `Formula` → math, with `\tag{…}`, `\leqno` and a trailing `(n)` stripped. `Caption` → figure or table caption (a table caption attaches to the adjacent `Table`). `Picture` → dropped. A paragraph cut by a column or page break (unfinished, next block starts lowercase) is joined. Text under a "References" heading is dropped, because the bibliography goes to the reference store | 0.900 / 0.909 | text_prec 0.949, headings 0.862, paragraphs 0.846, math_tex 0.837 |
| 2 | drop an unheaded revtex bibliography (a run of ≥3 `[n] …` paragraphs); accept `A.1`-style numbers | **0.912 / 0.916** | text_order 0.895, text_prec 0.963, headings 0.891 (levels 0.994), paragraphs 0.874, math_tex 0.837 |

Request options I left alone: `table=markdown` changes nothing that is scored, and `keep_header_footer` is off by default, which is what we want. The model's `temperature`/`top_p` would only add noise. The free API has no option for heading levels: open-source OXR emits every `Title` as `#`, and SoMark's commercial engine sells title-level recognition.

**Holdout, run once** (`--split holdout`): **0.882 text / 0.880 scan**, over the **7 of 10** papers the free API accepts. The 191-page andreopoulos_2015, dooms (22 pp) and jaiswal (24 pp) are rejected in both variants (400 for text, 413 for scans). The `--max-pages 20` holdout is the same 7 papers. Holdout s/paper: 36 text, 55 scan.

**Failure modes.**
- The free API caps uploads at 20 pages and ~10 MB, as described above. This is the main reason it cannot back `litdb` for theses or long reviews, nor for full-resolution scans.
- Formulas are good, but numbering appears as `\tag{n}` or as a bare `(n)` glued to the TeX, and the client strips it. Multi-line environments come back as `\begin{array}`, not `align`, and math_tex on devlin holdout is only 0.41.
- Footnotes in a revtex bibliography (`[24] Some implications…`) are dropped along with the references.
- "Abstract" is kept as a heading although the TeX truth has none, which costs a little headings_f1.
- Scan and text score almost the same (±0.01). OXR rasterises every page and never reads the text layer, so the blur and noise of the scans do not hurt it.

**Scorer quirks** (reported, not exploited):
- `figure_recall` counts subfigures as separate true figures. Caffe has 17 true "figures" for 5 printed ones, so recall is capped at 0.29.
- Unsectioned letters such as aguilar_arevalo_2008 have a synthetic "Full text" heading as their only truth heading, so `headings_f1` is 0 for any converter.
- The truth keeps title, authors and affiliations as front-matter paragraphs, so they must not be dropped.

**Spark verdict: likely runs with small changes, untested.** `docker/Dockerfile.allinone` builds on `vllm/vllm-openai:v0.25.1@sha256:e4f8…`. That digest is a multi-arch manifest list with a `linux/arm64` image (NVARCH=sbsa, CUDA 13.0.2, `TORCH_CUDA_ARCH_LIST` up to 12.0, which covers Blackwell; GB10 is sm_121 and runs sm_120 code, and Triton JITs for it). So `docker build` on the Spark should pull the arm64 base unchanged. The API dependencies (fastapi, numpy 1.26.4, opencv 4.11, `sopdf` → pikepdf, pypdfium2) all have aarch64 wheels or are pure Python. The layout service reuses the image's torch through `--system-site-packages`. Changes I expect:
- Lower `VLLM_GPU_MEMORY_UTILIZATION` from 0.70, which on 128 GB unified memory reserves ~90 GB that the CPU shares, to ~0.2–0.3. The 1.3B model needs a few GB.
- Fall back to `DFINE_CUDA_GRAPH=0` if CUDA graphs misbehave on GB10.
- Expect first-start Triton compilation within the 900 s startup timeout.
- Use the Spark's 580-series driver (CUDA 13), which satisfies the image.

Building from source (`pip install vllm==0.25.1`, torch cu130) also works on aarch64, because PyPI and the PyTorch index ship arm64 CUDA 13 wheels. The x86 claim in the README refers only to their test host. Point `LITERATURE_OXR_URL=http://<spark>:8000/v1` at it, and the caps go away.

Worktree: `/Users/trettin/work/software/literature-skills/.claude/worktrees/agent-a9ba9cfba696a3baa`. Its `lit/pdf_bench.py`, `pdf_markdown.py`, `source_cache.py` and friends are copied from the main checkout's uncommitted state. Results are in `runs/screen-oxr.json`, `runs/tune{1,2}-oxr.json` and `runs/holdout-oxr.json`.

### Screening: agent A (light tools) — partial

| tool | version | device | overall text | overall scan | text_order t/s | headings t/s | math_tex t/s | s/paper t/s | venv + models | peak RAM | crops figures | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pymupdf | pymupdf4llm 2.2 (pymupdf_layout 2.2) | CPU (Tesseract 150 dpi for OCR) | 0.662 | 0.591 | 0.760 / 0.605 | 0.704 / 0.472 | 0.000 / 0.000 | 20.1 / 24.0 (text median ~3) | 282 MB + 0 | 1.67 GB | yes (write_images, off here) | dev, max 40 pp = 18 papers; one text paper took 289 s |
| docling | 2.156.0 | MPS for layout and tables; CPU for formulas (docling excludes MPS) | (1 paper: 0.688) | (1 paper: 0.669) | 0.756 / 0.708 (1 paper) | 0.000 / 0.000 (1 paper) | 0.768 / 0.737 (1 paper) | ~580 / ~565 (4 pp) | 1.4 GB + 1.3 GB | — | yes (picture items) | ~145 s/page, so the screening goes to --quick; still RUNNING when paused |
| granite | docling 2.156 [vlm], mlx-vlm 0.8.3 | MLX (planned) | — | — | — | — | — | — | 1.9 GB + 9 MB model | — | — | not run yet |
| grobid | grobid/grobid:0.9.0-crf | CPU (Docker, arm64) | — | — | — | — | — | — | 157 MB venv + 1.72 GB image | — | no (coordinates only) | not run yet |

- **pymupdf, failure modes:** it writes no maths, so math_tex is 0, and display equations become garbled text. Roman-numbered headings ("I. INTRODUCTION") have no number. On scans, Tesseract through pymupdf4llm repeats phrases ("may be detectable may be detectable be detectable") and runs words of two columns together ("coolingbaryonatdensity…"), and on some scans the title becomes a heading. Scan headings_f1 falls from 0.70 to 0.47.
- **pymupdf, pre-normalisation:** none. I only set the library's own `header=False, footer=False`.
- **docling, one paper (harvey):** the TeX from CodeFormulaV2 is good. Prose and scan OCR (OcrMac) are clean. The title comes out as a level-1 heading, beside the section headings, so the adapter keeps it. No pre-normalisation.
- **NVIDIA GPU:** pymupdf gains little, because it is CPU-bound by design. For docling the GPU is the main change: CodeFormulaV2 runs on CUDA and could cut 145 s/page by an order of magnitude.
- Seconds are contended: other agents' benchmarks (mineru, oxr) ran at the same time.
- Worktree: /Users/trettin/work/software/literature-skills/.claude/worktrees/agent-af1d3dc50f1cbf1b6 (branch reset to pdf-backend). Runs: runs/screen-pymupdf.json; runs/screen-docling.json once the run ends. Resume notes: runs/PROGRESS.md.

### Screening: agent B (model tools) — partial

Partial: marker and mineru are done. paddleocr_vl is installed and one paper is checked, but its screening run has not been made yet. The full section follows when it has.

| tool | version | device | overall text | overall scan | text_order t/s | headings t/s | math_tex t/s | s/paper t/s | venv + models | peak RAM | crops figures | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| marker | marker-pdf 2.2.1 (surya-ocr 0.24.1, indra-ocr 1.2.0) | CPU (ONNX Runtime; no torch in 2.x) | 0.774 | 0.776 | 0.818 / 0.819 | 0.614 / 0.615 | 0.530 / 0.509 | 8.0 / 8.9 | 506 MB + 109 MB | 2.5 GB | no (not asked for) | default mode = "fast" on non-CUDA; 1/19 crash in both variants, left out of the means |
| mineru | mineru 4.3.0 (torch 2.15) | MPS | 0.810 | 0.813 | 0.811 / 0.820 | 0.744 / 0.733 | 0.764 / 0.763 | 19.5 / 51.4 | 1.6 GB + 840 MB | 5.7 GB | no (not asked for) | pipeline = tier "basic" (`doc_analyze(effort="medium", parse_mode="auto")`), no VLM; 0 errors |

**marker.** marker 2.x is no longer the torch/surya stack. Its API is still `PdfConverter` + `create_model_dict`. When there is no CUDA, it defaults to mode `fast`: Indra ONNX layout, line OCR and math recognition on the CPU. The Surya VLM (`balanced`/`accurate`) needs a separate inference server. I used the defaults and no force_ocr. Scan scores equal text scores, so OCR is not the weak point.
- Failure modes in the kept output:
  - In the text variant, some display equations come through as glyph salad in a paragraph (`48 Nc π 2 cos eg ω θ …`), not as `$$`.
  - Scans give stray junk lines (`D N`, `00`, `• - ကြိုး`).
  - `abadjiev_2024` crashes in `marker/processors/sectionheader.py`, because `page.children` is None (a TypeError).
- Pre-normalisation: I strip marker's `<span id="page-N-M"></span>` page anchors.
- NVIDIA GPU: marker switches its default to `balanced`, which sends tables, math and scanned pages to the Surya VLM. Expect better math_tex. The `fast` path would barely change, because it is ONNX on CPU.

**mineru.** MinerU 4.x is restructured around a local server and "tiers". The old `-b pipeline` is now tier `basic` (effort `medium`: layout + formula recognition + OCR, no VLM). `standard`/`advanced` add the VLM. I called `mineru.backend.analyze.doc_analyze` + `mineru.render.markdown.render_markdown` in process, so there is no server and no remote service. Models go to `~/.mineru/models`.
- Failure modes:
  - The best math of the three (math_recall 0.99). Display equations come out as clean LaTeX with `\tag{n}`.
  - `paragraphs` is low (0.65): paragraphs are split at columns and pages.
  - Headings in Roman numerals (`I. INTRODUCTION`) score 0 on harvey for every tool, because the shared adapter does not take a Roman numeral as a number. This is an adapter quirk, not the engine.
  - `granados_2026` is weak for all tools (text_recall about 0.74).
- Pre-normalisation: none.
- NVIDIA GPU: the pipeline is torch, so CUDA would speed it up several times. Scans at 51 s/paper on MPS are the cost to watch. On a GPU the VLM tiers would also become practical.

Worktree: /Users/trettin/work/software/literature-skills/.claude/worktrees/agent-a0e5c4b9fb1ea8f1c (detached at pdf-backend 4c5e2fc). Runs: `runs/screen-marker.json`, `runs/screen-mineru.json` in that worktree.

### Screening: agent B (model tools), final

This section replaces agent B's "partial" section above. marker and mineru ran the full screen (`--split dev --max-pages 40`, 19 papers). paddleocr_vl ran on `--quick` only (6 papers), because at about 25–30 s per page the full screen would take about 4 h. The quick-6 means of marker and mineru, computed from their full-screen JSONs, are given below for comparison. The paddleocr_vl timing is contended: agent A's docling run used the machine at the same time.

| tool | version | device | overall text | overall scan | text_order t/s | headings t/s | math_tex t/s | s/paper t/s | venv + models | peak RAM | crops figures | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| marker | marker-pdf 2.2.1 (surya-ocr 0.24.1, indra-ocr 1.2.0) | CPU (ONNX Runtime; 2.x has no torch) | 0.774 | 0.776 | 0.818 / 0.819 | 0.614 / 0.615 | 0.530 / 0.509 | 8.0 / 8.9 | 506 MB + 109 MB | 2.5 GB | no | default mode "fast" off CUDA; 1/19 papers crash (both variants), left out of the means |
| mineru | mineru 4.3.0 (torch 2.15) | MPS | 0.810 | 0.813 | 0.811 / 0.820 | 0.744 / 0.733 | 0.764 / 0.763 | 19.5 / 51.4 | 1.6 GB + 840 MB | 5.7 GB | no | pipeline = tier "basic" (`doc_analyze(effort="medium", parse_mode="auto")`), no VLM; 0 errors |
| paddleocr_vl (**--quick**) | paddleocr 3.8.0, paddlex 3.8.0, paddlepaddle 3.3.1, mlx-vlm 0.8.3; pipeline v1 (PaddleOCR-VL 0.9B) | VLM on Metal (mlx-vlm server), layout on CPU (paddle) | 0.686 | 0.708 | 0.755 / 0.754 | 0.661 / 0.668 | 0.578 / 0.701 | 124 / 168 (contended) | 1.8 GB + 4.2 GB | 2.6 GB + mlx server (not measured) | yes (writes image crops) | figure_recall 0.03: captions are wrapped in `<div>`; 0 errors |
| *marker, quick 6* | | | 0.722 | 0.724 | 0.780 / 0.786 | 0.491 / 0.492 | 0.490 / 0.448 | 6.3 / 6.4 | | | | from runs/screen-marker.json |
| *mineru, quick 6* | | | 0.772 | 0.775 | 0.779 / 0.790 | 0.658 / 0.644 | 0.720 / 0.711 | 15.4 / 41.3 | | | | from runs/screen-mineru.json |

On the same 6 papers, paddleocr_vl ranks mineru (0.772 / 0.775) > marker (0.722 / 0.724) > paddleocr_vl (0.686 / 0.708). It is also 8 to 20 times slower.

**marker.** marker 2.x is no longer the torch/surya stack. With no CUDA, `PdfConverter` + `create_model_dict` default to mode `fast`: Indra ONNX layout, line OCR and math recognition on the CPU. The Surya VLM modes need a separate inference server. I used the defaults and no force_ocr.
- Failure modes:
  - Some display equations in the text variant come out as glyph salad in a paragraph, not as `$$`.
  - Scans give stray junk lines (`D N`, `00`).
  - `abadjiev_2024` raises a TypeError in `marker/processors/sectionheader.py` (`page.children` is None).
- Pre-normalisation: I strip the `<span id="page-N-M"></span>` page anchors.
- NVIDIA GPU: marker's default becomes `balanced`, which sends math, tables and scans to the Surya VLM. Expect better math. The `fast` path is ONNX on CPU and would barely change.

**mineru.** In MinerU 4.x, the old `-b pipeline` is tier `basic` (layout + formula recognition + OCR, no VLM). I called `doc_analyze` + `render_markdown` in process, so there is no local server and no remote service.
- Failure modes:
  - It gives the cleanest LaTeX (math_recall 0.99, with `\tag{n}`).
  - `paragraphs` is low (0.65), because paragraphs are split at column and page breaks.
- Pre-normalisation: none.
- NVIDIA GPU: the pipeline is torch, so CUDA would speed it up several times. Scans at 51 s/paper on MPS are the cost to watch. On a GPU the VLM tiers also become practical.

**paddleocr_vl.** I ran the `PaddleOCRVL(pipeline_version="v1")` pipeline. Its PP-DocLayoutV2 layout runs in paddlepaddle on the CPU. The VLM runs on an `mlx_vlm.server` that the converter starts itself, with `vl_rec_backend="mlx-vlm-server"` and HF `PaddlePaddle/PaddleOCR-VL`. I rendered the pages with `pdftoppm -r 200` for both variants. The native paddle VLM on CPU was not tried; mlx was the practical route. paddleocr's default is now v1.8, but the brief named the 0.9B v1.
- Failure modes:
  - Figure and table captions come out as `<div style="text-align: center;">FIG. 1: …</div>`, so the adapter does not take them as captions (figure_recall 0.03). The `<img>` divs also end up as paragraphs.
  - Small math is hallucinated (`𝑌𝑐𝑟𝑛𝑐𝑅𝑒𝑛𝑐𝑖𝑐𝑖𝑐𝑖`, `Ḋ ν Ḍ + …`), and some `$$…$$` sit in the middle of a line.
  - `☐` checkbox glyphs appear before some lines.
  - On scans it does better than on the text PDF (math_tex 0.70 vs 0.58).
- Pre-normalisation: none. Stripping the `<div>`/`<img>` wrappers would be the obvious fix for the next round, and it is allowed.
- Peak RAM: `/usr/bin/time` covers only the bench process. My sampler for the server child failed, so the mlx server's RAM is not measured.
- NVIDIA GPU: vLLM or SGLang serving with batched element requests is PaddleOCR-VL's intended setup. Expect an order of magnitude faster. It would likely also run the layout in paddle-GPU.

Worktree: /Users/trettin/work/software/literature-skills/.claude/worktrees/agent-a0e5c4b9fb1ea8f1c (detached at pdf-backend 4c5e2fc, nothing committed). Converters: `lit/pdf_marker.py`, `lit/pdf_mineru.py`, `lit/pdf_paddleocr_vl.py`. Runs: `runs/screen-marker.json`, `runs/screen-mineru.json`, `runs/screen-paddleocr_vl.json` (quick).

### Screening: agent A (light tools), final

| tool | version | device | overall text | overall scan | text_order t/s | headings t/s | math_tex t/s | s/paper t/s | venv + models | peak RAM | crops figures | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pymupdf | pymupdf4llm 2.2 (pymupdf_layout 2.2) | CPU (Tesseract 150 dpi for OCR) | 0.662 | 0.591 | 0.760 / 0.605 | 0.704 / 0.472 | 0.000 / 0.000 | 20.1 / 24.0 (text median ~3) | 282 MB + 0 | 1.67 GB | yes (write_images, off here) | dev, max 40 pp = 18 papers; on the 6 quick papers 0.627 / 0.497 |
| docling | 2.156.0 | MPS for layout and tables; CPU for formulas (docling excludes MPS for CodeFormulaV2) | 0.779 | 0.748 | 0.769 / 0.724 | 0.644 / 0.505 | 0.722 / 0.687 | 437 / 345 | 1.4 GB + 1.3 GB | 4.34 GB | yes (picture items) | **--quick (6 papers)**: ~145 s/page |
| granite | granite-docling-258M-mlx in docling 2.156 [vlm], mlx-vlm 0.8.3 | MLX (Metal) | 0.825 | 0.817 | 0.817 / 0.829 | 0.703 / 0.693 | 0.781 / 0.764 | 118 / 114 | 1.9 GB + 9 MB model (plus docling's 1.3 GB cache, unused by the VLM path) | 3.25 GB | yes (picture items) | dev, 18 papers, ~10-15 s/page |
| grobid | grobid/grobid:0.9.0-crf | CPU (Docker, arm64, 8 GB VM) | 0.787 | 0.682 | 0.822 / 0.657 | 0.684 / 0.606 | 0.354 / 0.153 | 1.9 / 11.2 | 157 MB venv (ocrmypdf) + 1.72 GB image | container ~3.8 GB | no (coordinates only) | dev, 18 papers; filled in from runs/screen-grobid.json after the handback |

- **pymupdf:** it writes no maths, so math_tex is 0. Roman-numbered headings get no number. On scans, Tesseract through pymupdf4llm repeats phrases ("may be detectable may be detectable be detectable") and runs words of two columns together. Pre-normalisation: none; I only set the library's own `header=False, footer=False`. An NVIDIA GPU changes little, because pymupdf is CPU-bound.
- **docling:** good formula TeX and clean prose, and OcrMac reads scans well. The title comes out as a level-1 heading. It is very slow on a Mac because CodeFormulaV2 runs on the CPU. Pre-normalisation: none. An NVIDIA GPU is the main change: CodeFormula on CUDA should cut 145 s/page by roughly an order of magnitude.
- **granite:** best on both variants, and scans score as well as text PDFs because it reads page images either way.
  - Failure modes, the VLM repetition loops: "84 84 84 …" x329 in granados text, and "140: 140: …" x114 in ioffe scan, both on numeric tables.
  - Failure mode, inline `$^{)}$` and `$\_{L}$` fragments in text-layer runs. Unbalanced `$` signs make the bench's inline-maths strip eat prose; harvey's text_order is 0.455 on the text PDF against 0.745 on the scan.
  - Failure mode, picture-classifier labels ("Line chart", "Chemistry markush structure") and `<!-- image -->` lines become paragraphs.
  - Pre-normalisation: none.
  - NVIDIA GPU: the transformers or vLLM preset of the same model should run several times faster per page, and vLLM batches pages.
- **grobid:** the TEI → blocks mapping is in `lit/pdf_grobid.py`, not the adapter. Scans are OCR'd with ocrmypdf (Tesseract) first. Its formulas are plain text, not TeX. Figures and tables are listed after the text. Its dev run was still going at handback; the numbers will be in runs/screen-grobid.json. An NVIDIA GPU matters little for the CRF image; the full DL image would gain.
- Timings are contended: other agents' benchmarks (mineru, oxr) shared the machine, and the machine slept during the docling run. The first granite run was killed from outside and rerun detached.
- Worktree: /Users/trettin/work/software/literature-skills/.claude/worktrees/agent-af1d3dc50f1cbf1b6 (branch reset to pdf-backend). Runs: runs/screen-pymupdf.json, runs/screen-docling.json (quick), runs/screen-granite.json, runs/screen-grobid.json (pending).

### Tuning: marker

**Versions.** marker-pdf 2.2.1, surya-ocr 0.24.1, indra-ocr (Indra ONNX), onnxruntime 1.32.0, pdftext 0.7.1, Python 3.13. Mode "fast" (Indra ONNX layout + line OCR + math recognition, CPU), no torch. I reused agent B's venv and converter.

| step | change / parameters | quick overall text / scan | key sub-scores (text / scan) |
|---|---|---|---|
| 0 | screening converter + the new adapter (revtex numbers) | 0.741 / 0.742 | headings 0.602 / 0.603, math_recall 0.568 / 0.589, math_tex 0.490 / 0.448, precision 0.798 / 0.805 |
| *0, dev* | *`--split dev --max-pages 40`* | *0.786 / 0.788* | *1 crash per variant (abadjiev), left out of the means; 8.6 / 9.3 s/paper* |
| 1 | abadjiev crash fixed (pages with `children` None get `[]` after marker's StructureBuilder); a heading number split from its title (`## 6.2` / `## Title`) rejoined; a lowercase heading continuation joined to the heading above; reference section dropped up to the next heading; `\quad (1)` / `\tag{1}` moved from the TeX to `numbers` | 0.760 / 0.761 | precision 0.843 / 0.850, headings 0.646 / 0.642, text_order 0.800 / 0.807 |
| 2 | marker option `ocr_inline_math=True` | 0.760 / 0.761 | output identical byte for byte: fast mode's line OCR already writes inline math as `$…$`, so 0 blocks were flagged. Reverted |
| 3 | paper title dropped when it opens the page as an unnumbered heading; "3 Method 3.1 Setup" split into two headings; headings with fewer than 2 letters (figure labels, stray numbers) turned into paragraphs | 0.763 / 0.767 | headings 0.665 / 0.687 |
| 4 | equations that marker laid out as table rows ending in `(N)`, or as a short paragraph with `=` that ends in `(N)` and has at most 4 prose words, become math blocks | **0.779 / 0.771** | math_recall 0.743 / 0.589, math_tex 0.588 / 0.502 |
| 5 | marker option `ocr_full_page=False` (block-mode OCR, so equations go through the EquationProcessor) | 0.700 / 0.671 | math 0.312 / 0.000, precision 0.752 / 0.803. Worse everywhere: it leaves Indra's whole-PDF path. Reverted |
| *final, dev* | *step 4 config, `--split dev --max-pages 40`* | ***0.828 / 0.820*** | *0 crashes (18/18); text_order 0.857 / 0.854, precision 0.886 / 0.885, headings 0.763 / 0.766, math_recall 0.729 / 0.619, math_tex 0.577 / 0.529; 8.6 / 9.8 s/paper; no paper below its step-0 score* |

**Holdout (once, in full, 10 papers, 0 crashes):** overall **0.786 text / 0.788 scan**. Mean 13.5 s/paper (text) and 15.0 s/paper (scan); the slowest was andreopoulos_2015 at 63 / 72 s. The machine was shared with other tuning runs. Sub-scores (text / scan): text_order 0.845 / 0.834, headings 0.672 / 0.687, math_recall 0.589 / 0.561, math_tex 0.476 / 0.520. Weakest papers: aguilar_arevalo_2008 (0.652 / 0.708), devlin_2018 (0.687 / 0.677), jaiswal_2025 (0.734 / 0.732).

**Code and footprint.** `lit/pdf_marker.py` has 159 lines (126 without blanks and comments). That includes a self-check of the cleanup (`python -m lit.pdf_marker`, no marker needed). Venv 506 MB plus the Indra models (about 109 MB at screening). Peak RSS was 2.1 GB on dev and 2.5 GB on holdout. CPU only.

**Not tried:**
- **balanced/accurate mode (Surya VLM):** on a Mac, marker's higher-accuracy path is a local Surya-2.5 GGUF served by `llama-server`, which needs `brew install llama.cpp`. The permission system refused that system install, so I did not try it. It is local, not `use_llm`, and it is the most likely way to improve math. The `mlx` backend would need a Surya MLX checkpoint built with `surya/scripts/build_mlx.py`.
- **MPS/torch:** not possible, because marker 2.x has no torch path.

**Failure modes left:**
- **No display maths on scans.** Indra's whole-page OCR keeps no Equation blocks on image-only pages; they are absent from its raw page result. On scans, math comes only from the step-4 rescue of numbered rows and paragraphs.
- **Math TeX is marker's own,** spaced token by token (`p ( p o s t t i v e )`). Equations rescued from tables or paragraphs are pdftext Unicode, not TeX, so math_tex stays near 0.5.
- **Equations misread as tables, and figure text read as tables.** These are layout errors. Figure-text tables are kept, and they cost precision.
- **Headings the layout model misses entirely.** granados_2026 has 4 of 16 headings. Two-line headings whose second line is capitalised stay split.
- **Footnotes land inline mid-paragraph,** and they split paragraphs.

**Scorer quirks (reported, not exploited):**
- **"Front matter":** every truth file opens with a "Front matter" heading that no PDF shows. It costs every entrant one heading per paper. I did not add a synthetic one. I also left marker's "Abstract" heading in.
- **TeX "opening" sub-sections:** truth headings like "… opening" come from the TeX conversion, not from the PDF.
- **`\label{…}` in truth math:** truth TeX keeps `\label{eq:1}`, which lowers math_tex for every converter.
- **Pdftext Unicode math scores as math:** converting a numbered row or paragraph to math raises math_recall by count, even when its "TeX" is pdftext Unicode. It is a real equation in each case I checked, but math_recall cannot tell a good equation from a bad one.

Worktree: /Users/trettin/work/software/literature-skills/.claude/worktrees/agent-aab152ec198ac2376. The branch was moved to pdf-backend 43b538c, and nothing is committed. Converter: `lit/pdf_marker.py`. Runs: `runs/step0q.json` (step 0 quick), `runs/step0.json`, `runs/step1.json` to `runs/step5.json`, `runs/step1-abadjiev.json`, `runs/final-dev.json` and `runs/holdout.json`, with `runs/keep-*`.

### Tuning: mineru

**Versions.** mineru 4.3.0 (mineru-magika 1.0.3, mineru_vl_utils 2.0.10 unused), torch 2.15.0 on MPS. Pipeline backend only: `doc_analyze(effort="medium", parse_mode="auto", image_analysis=False)`, the tier "basic" (layout + formula recognition + OCR, no VLM). Venv from screening agent B, reused.

**Engine knobs.** There are few in 4.3. `doc_analyze` exposes no OCR language, formula or table switch. In `mineru/model/ocr/language.py` the language `en` is an alias of `ch` (one multilingual PP-OCRv6 model). `effort="flash"` is lighter, and `high`/`xhigh` are the forbidden VLM. `parse_mode="auto"` already picks `txt` for the arXiv PDFs and `ocr` for the scans. So all the gains below come from the mapping, not from MinerU options.

**What changed.** `lit/pdf_mineru.py` no longer goes through MinerU's Markdown. It maps MinerU's flat content list (`mineru.render.content_list.render_content_list` of the middle JSON) to blocks directly. The `runs/step*.py` snapshots in the worktree hold the code of each step.

| step | change / parameters | quick overall text / scan | key sub-scores (quick, text) |
|---|---|---|---|
| 0 | screening converter: Markdown → `pdf_markdown.to_blocks` (new adapter with revtex numbers) | 0.794 / 0.797 | text_prec 0.785, headings 0.791, paragraphs 0.634, math_tex 0.720, fig 0.662 |
| 1 | map the content list. Drop `header`/`footer`/`page_number`/`aside_text`/`index` and bibliographies (a `ref_text` list that is mostly `[n]` items, everything under a References heading, a run of ≥3 `[n]` paragraphs). Keep `ref_text` lists without `[n]` (affiliations come labelled like that). The first `doc_title` becomes a paragraph. Drop the "Abstract"/"Contents" headings. Take heading numbers through the shared `pdf_markdown.heading`. Join a paragraph cut by a column or page break (no final punctuation, next text starts lowercase; floats and furniture in between are skipped). `page_footnote` → paragraph. `<sup>`/`<sub>` → `$^{}$`/`$_{}$`. A figure or table only for a caption that reads "Figure N:" or "Table N:" | 0.864 / 0.862 | text_prec 0.942, headings 0.827, paragraphs 0.894, math_tex 0.742, fig 0.537 |
| 2 | clean the formula TeX: drop `\tag{}`, empty `{ }`, bare groups (array/aligned cells), the trailing `\\` before `\end{}`, and unwrap one-token scripts (`x_{1}` → `x_1`) | 0.867 / 0.865 | math_tex 0.777 (text), 0.766 (scan) |
| 3 | captions: a body-text item that reads "Figure N." becomes a caption. The caption's word decides figure vs table (a "Figure" laid out as a table). One layout box with two "Figure N:" captions gives two figures | **0.873 / 0.871** | fig 0.662, paragraphs 0.899 |
| 4 | headings: a dotted number sets the level (`A.7.1` → 3); an appendix letter after References ("A The CMS ECAL Collaboration") becomes a number; `html.unescape` of the text | 0.873 / 0.871 | heading_levels only, which `overall` does not weigh |
| dev step 0 | `--split dev --max-pages 40` (18 papers) | 0.823 / 0.826 | text_order 0.811 / 0.820, headings 0.824 / 0.813, paragraphs 0.646 / 0.650, math_tex 0.764 / 0.763; 30 / 63 s per paper |
| **dev final** | step 4, same set, no cache | **0.898 / 0.897** | text_order 0.883 / 0.886, text_prec 0.941 / 0.942, headings 0.871 / 0.860, paragraphs 0.904 / 0.912, math_recall 0.989, math_tex 0.812 / 0.811, fig 0.727 / 0.730; 23 / 52 s per paper; 0 errors |

**Holdout, run once** (`--split holdout`, all 10 papers, including the 191-page andreopoulos_2015): **0.868 text / 0.866 scan**, 0 errors. Mean s/paper: **43 text / 146 scan** (andreopoulos alone took 202 / 535 s). Holdout sub-scores (text): text_order 0.895, text_prec 0.935, headings 0.821, paragraphs 0.854, math_tex 0.661, fig 0.754. Seconds are contended: the granite, Marker and GROBID runs shared the machine.

**Code and footprint.** `lit/pdf_mineru.py` has 182 lines (157 non-blank), with an `assert` self-check of the TeX cleanup (`python -m lit.pdf_mineru`). Footprint: venv 1.6 GB + models 840 MB (`~/.mineru/models`). Peak RAM was not measured again; it was 5.7 GB at screening. `MINERU_CACHE=dir` keeps a pickle of the middle JSON per PDF, so the steps re-score in seconds. It is a developer aid, off by default.

**Failure modes left.**
- math_tex is the weakest score on holdout (0.66). A multi-line `eqnarray`/`align` often comes out as one block per line, or as `\begin{array}{rcl}`. UniMERNet writes `\mathrm`/`\operatorname*` where authors wrote `\textnormal`.
- Run-in headings ("Motivation.—" in a PRL) are not seen as titles. On granados_2026, headings_f1 is 0.40 for that reason.
- Subfigure labels ("(a) …") are dropped. A caption with a stray glyph in front of it ("fFigure 7.") is lost, and so is a running header taken for a table caption, which leaves a captionless table block.
- Inline maths comes out token-spaced (`$1 0 ^ { 1 1 }$`). The scorer drops it, but readers will see it.
- Scans score the same as text PDFs, but take 2–3× longer, because OCR det/rec runs per line.

**Scorer quirks** (reported, not exploited):
- `figure_recall` counts subfigures as true figures, and it is count-only: `min(found, truth)/truth`, so extra figure blocks are never penalised. Emitting one block per "(a)" label would raise it. I did not do that.
- Subfigure duplication also repeats the main caption's words in the truth bag (four copies for a four-panel figure), which costs `text_recall`.
- The truth splits a paragraph where a float environment sits in the TeX source. Joining paragraphs across page breaks is still a net gain (paragraphs 0.65 → 0.90).
- Every paper has a synthetic "Front matter" heading, and some prefix child titles ("appendix limitations of bp", or the chapter title on andreopoulos_2010). No converter can match these.
- `heading_levels` is reported but has no weight in `overall`.
- 11 of 32 truths have an "Acknowledgements" heading and the rest have none, so I kept MinerU's heading rather than tune toward dev.

Worktree: `/Users/trettin/work/software/literature-skills/.claude/worktrees/agent-a98e7f8fc58b5851a` (fast-forwarded to pdf-backend 43b538c, nothing committed). Runs: `runs/step0.json` (dev), `runs/step{1..4}.json` (quick), `runs/final-dev.json`, `runs/holdout.json`, kept blocks in `runs/keep-{step0,final,holdout}`.

### Tuning: marker, balanced mode

This follows "Tuning: marker" above, with the same converter and cleanup passes. The user installed llama.cpp 1.1.1 (Homebrew, Metal). With `mode="balanced"`, marker spawns a local `llama-server` with the Surya-OCR-2.5 GGUF (`datalab-to/surya-ocr-2.5-gguf`, downloaded from Hugging Face into the HF cache). Indra keeps layout, and the embedded text where it is clean. Tables, math and scanned or garbled pages go to the Surya VLM. This is not `use_llm`: nothing leaves the machine. Select it with `MARKER_MODE=balanced`; the default stays `fast`. The code needed one more line. All runs shared the GPU and RAM with the granite (MLX) and MinerU tuning runs, and swap was near full (11–14 GB), so the timings are contended.

| step | change | quick overall text / scan | key sub-scores (text / scan) |
|---|---|---|---|
| 4 (fast, for reference) | final fast config | 0.779 / 0.771 | math_recall 0.743 / 0.589, math_tex 0.588 / 0.502, headings 0.665 / 0.687; 6.4 / 6.6 s/paper |
| 6 | `mode="balanced"` (Surya VLM via llama-server) | **0.824 / 0.858** | math_recall 0.927 / **0.989**, math_tex 0.732 / 0.775, headings 0.784 / 0.853; 136 / 183 s/paper |
| *6, dev* | *`--split dev --max-pages 40`* | ***0.867 / 0.872*** (fast: 0.828 / 0.820) | *0 crashes; text_order 0.861 / 0.876, headings 0.821 / 0.789, math_recall 0.950 / 0.975, math_tex 0.774 / 0.812; 130 / 217 s/paper* |

**Holdout (once, in full, 10 papers, 0 crashes):** overall **0.828 text / 0.849 scan** (fast mode: 0.786 / 0.788). Mean 194 s/paper (text) and 376 s/paper (scan). The 191-page andreopoulos_2015 took 698 s (text) and 1886 s (scan). Sub-scores (text / scan): text_order 0.849 / 0.886, headings 0.715 / 0.733, math_recall 0.883 / 0.894, math_tex 0.629 / 0.661.

**Footprint.** Peak RSS of the Python process was 5.1 GB (dev) and 4.9 GB (holdout). The `llama-server` child peaked separately at 5.0 GB and 4.8 GB, sampled with ps every 10 s. Both together are about 10 GB. Disk: llama.cpp from Homebrew plus the Surya GGUF and mmproj in the HF cache, added to the 506 MB venv. Speed is 15–40× slower than fast mode, and scans are slower than text because every scanned page goes to the VLM.

**What changed.** The fast mode's main failure, missing display maths on scans, is gone (scan math_recall 0.59 → 0.98 on quick). Scans now score at or above the text PDFs. Math TeX is real LaTeX from the VLM.

**Failure modes left:**
- devlin_2018 has math 0 / 0 in the text variant; its equations stay inline or in tables.
- aguilar_arevalo_2008 finds headings 0.000 (text); the layout model misses all of them.
- granados_2026 is still the weakest dev paper (0.64), with missed headings and its tables.
- The cost per page: a 191-page scan takes about 30 min on this shared machine.

Runs: `runs/step6-balanced.json`, `runs/final-dev-balanced.json` and `runs/holdout-balanced.json` in /Users/trettin/work/software/literature-skills/.claude/worktrees/agent-aab152ec198ac2376, with `runs/keep-*-balanced` and `runs/llama-rss-*.txt`.

### Tuning: granite

granite-docling-258M-mlx through docling's VLM pipeline. Versions: docling 2.156.0, docling-core 2.109.0, mlx 0.32.5, mlx-vlm 0.8.3, transformers 5.26.0. Device: MLX (Metal). The worktree's adapter reads revtex section numbers (`II.`, `A.`).

| step | change / parameters | quick overall text / scan | key sub-scores (quick, text / scan) |
|---|---|---|---|
| 0 | the screening converter, unchanged, with the new adapter | 0.798 / 0.769 | text_precision 0.802 / 0.793; paragraphs 0.663 / 0.579; headings 0.753 / 0.702 |
| 1 | stop a looping generation (docling's `DocTagsRepetitionStopper(N=32)` + `TailRepetitionStopper()`); Markdown without image placeholders, picture-classifier labels or chart tables, and not HTML-escaped; cleanup: drop the bibliography (a References heading, or `[n]` list items), paragraphs that occur more than twice, and in-line token loops (one unit repeated 4+ times) | 0.851 / 0.811 | text_precision 0.905 / 0.895; paragraphs 0.891 / 0.701 |
| 2 | text PDFs: prose items (text, heading, caption, list, footnote) take the PDF text layer inside the model's box (`force_backend_text` parses the layer; a pipeline subclass replaces only prose with no inline `$` maths, and keeps the model's text where the layer is empty, as on a scan); de-hyphenate line breaks | 0.854 / (= step 1) | headings 0.799 (ioffe 0.80 → 0.91); text only, because a scan has no layer |
| 3 | mark citations the way the stored text does: `(Smith et al., 2020; …)` and `[3, 5-7]` become `[cite: ]` | 0.858 / 0.815 | text_precision 0.915 / 0.908. Scored offline from step 2's and step 1's saved documents: the pipeline is deterministic, and this step only changes the cleanup |
| 4 | page image scale 2.0 → 2.5 (`SCALE`) | 0.855 / 0.829 | scan paragraphs 0.701 → 0.797 (ioffe scan 0.39 → 0.99); text −0.003, within noise. Kept |

| split | variant | overall | text_order | text_precision | headings | paragraphs | math_tex | s/paper |
|---|---|---|---|---|---|---|---|---|
| dev step 0 (18 papers, max 40 pp) | text | 0.841 | 0.833 | 0.849 | 0.778 | 0.754 | 0.781 | 162 |
| dev step 0 | scan | 0.828 | 0.829 | 0.844 | 0.761 | 0.727 | 0.764 | 251 |
| **dev final** | text | **0.879** | 0.880 | 0.929 | 0.807 | 0.869 | 0.783 | 216 (12.1 s/page) |
| **dev final** | scan | **0.863** | 0.865 | 0.916 | 0.788 | 0.845 | 0.764 | 96 (5.4 s/page) |
| **holdout (full, all 10 papers incl. the 191-page GENIE manual)** | text | **0.839** | 0.883 | 0.919 | 0.711 | 0.832 | 0.623 | 170 |
| **holdout** | scan | **0.827** | 0.880 | 0.924 | 0.705 | 0.799 | 0.612 | 226 |

- **Holdout:** overall text 0.839 / scan 0.827. The mean is about 198 s/paper over both variants. The 191-page paper took 758 s as text and 1309 s as a scan. No paper was left out, and there were no errors.
- **Timings are heavily contended**, because MinerU, Marker and GROBID shared the machine. Wall time was 2-3x the CPU time: the same paper took between 5 and 29 s/page. Do not compare the seconds across steps.
- **Code:** `lit/pdf_granite.py` has 121 lines (96 without blanks and comments). It uses the shared adapter unchanged. Setting `GRANITE_MD_DIR` saves each converted document as JSON, so that the cleanup can be tuned offline.
- **Footprint:** venv 1.9 GB, plus the model in the HF cache (631 MB `model.safetensors`). The peak memory footprint is 4.2 GB (RSS 2.8 GB). The venv is shared from the screening worktree.
- **Failure modes left:**
  - Holdout heading levels are low (0.61): docling gives most headings one `##` level, and unnumbered subsections get level 1.
  - The holdout math_tex is lower than dev (0.62). BERT's display equations are not found at all (math_recall 0).
  - Author and affiliation blocks are kept as paragraphs. The stored text has none, which costs precision on big-collaboration papers (abadjiev, granados).
  - Numeric data tables (granados) are still weak, with text_order around 0.70.
  - The stoppers never fired on the quick or dev runs. The repetition seen in screening is removed by the cleanup, not prevented, and the loop still costs generation time.
  - Footnotes come at the page bottom, but the stored text inlines them, which costs text_order on revtex papers (harvey).
- **Scorer quirks (reported, not exploited):**
  - `paragraphs` is min/max of the counts, so junk paragraphs (image placeholders, hallucinated lines) raise it when a converter finds fewer paragraphs than the truth. Removing junk lowered abadjiev's score from 0.84 to 0.62.
  - `figure_recall` and `table_recall` are capped counts, so extra items cost nothing.
  - The truth strips `[cite: …]` markers, so author-year citation text left in the prose counts as imprecise. Step 3 marks citations as `[cite: ]`, which is the stored form, but the gain (+0.004) comes only from this.
  - A hallucinated paragraph can still score recall by accident ("university", "the").
- **Worktree:** /Users/trettin/work/software/literature-skills/.claude/worktrees/agent-a7464f501f3f3743b (branch reset to `pdf-backend`, nothing committed). Runs are in `runs/`: step0-quick.json, step0.json, step1.json, step2.json, step4.json, final-dev.json and holdout.json, with the kept blocks in `runs/keep-*` and the saved documents in `runs/md-*`.

## Results

Holdout, run once per entrant: 10 papers, both variants, including the 191-page
andreopoulos_2015. OXR's free API takes only 7 of them (≤ 20 pages, ≤ 10 MB),
so the last two columns compare everyone on those 7.

| entrant | holdout text | holdout scan | s/paper text / scan | 7-paper text | 7-paper scan | runs locally |
|---|---|---|---|---|---|---|
| **MinerU 4.3 pipeline, tuned** | **0.868** | **0.866** | 13.8 / 28.3 (alone, quick-6) | 0.862 | 0.864 | yes, MPS, 6.5 GB peak |
| granite-docling-258M (MLX), tuned | 0.839 | 0.827 | ~170 / 226 (contended) | 0.838 | 0.823 | yes |
| Marker 2.2, balanced (Surya VLM via llama.cpp), tuned | 0.828 | 0.849 | ~194 / 376 (contended) | 0.827 | 0.849 | yes, ~10 GB peak |
| Marker 2.2, fast, tuned | 0.786 | 0.788 | 13.5 / 15.0 | | | yes, CPU |
| GROBID (CRF), screening only, dev | 0.787 (dev) | 0.682 (dev) | 1.9 / 11.2 | | | Docker |
| Docling standard, screening only, quick-6 | 0.779 (quick) | 0.748 (quick) | ~437 / 345 | | | formula model on CPU on a Mac |
| PyMuPDF + Tesseract, screening only, dev | 0.662 (dev) | 0.591 (dev) | ~3 median / 24 | | | yes |
| PaddleOCR-VL 0.9B, screening only, quick-6 | 0.686 (quick) | 0.708 (quick) | 124 / 168 | | | yes, MLX |
| SoMark OXR-1.0 (remote, free API), tuned | 0.882 (7 of 10) | 0.880 (7 of 10) | 36 / 55 | 0.882 | 0.880 | no: needs a ≥ 24 GB NVIDIA GPU |
| pdftotext baseline | 0.422 | 0.000 | 0.1 | | | yes |

MinerU, re-timed alone on the 6 quick papers (about 11 pages each): 0.873 text / 0.871 scan,
13.8 / 28.3 s per paper, peak RSS 6.5 GB.

**Eyeball set** (MinerU on the 4 old PDF-only papers, unscored): headings, display
maths, figure and table captions all come through. Two flaws to fix in the real
implementation: many paragraphs keep `**…**` or `<strong>` bold markup from the old
Type 1 fonts, and author/affiliation lines stay as paragraphs (the TeX truth keeps
front matter too).

**Leader:** MinerU's pipeline backend wins locally on both variants, so one backend
covers text PDFs and scans; no routing on the text layer is needed. OXR beats it by
0.02 on the papers it accepts and is the candidate for an optional remote backend
against a self-hosted server.

## Citations and cross-references

Whether a backend's output lets in-text citations and cross-references be linked again:

| Tool | Citations | Bibliography | Cross-references |
|---|---|---|---|
| pdftotext, PyMuPDF, Docling, granite-docling, PaddleOCR-VL, OXR | plain text | not labelled (OXR: found by pattern) | plain text |
| Marker | links to an anchor on the bibliography line | lines with anchors | the same anchor links |
| MinerU | plain text | labelled `ref_text`, one list item per entry | plain text; equations keep `\tag{n}` |
| GROBID | `<ref type="bibr" target="#b12">` (29 of 30 in harvey_2007) | parsed `biblStruct` | `<ref type="figure\|table\|formula">` |

Independent of the tool, 30 of the 32 arXiv PDFs carry hyperref link targets
(`cite.<bibkey>`, `figure.3`, `equation.2.5`, `section.2`), which PyMuPDF reads
with `page.get_links()`. Scans and old PDF-only papers have none: there only
"[n]" against MinerU's numbered bibliography by regex is possible, with an LLM
pass that chooses entries by index as a later option for author-year citations.

## Correction: the "PDF-only" old papers

The eyeball set came from earlier `NO_ARXIV_SOURCE` failures. At least one of
them, hep-ph/0506116, has TeX source: `arxiv_search.split_id` dropped the archive
of a bare old-style identifier, so the ingest asked for `e-print/0506116v1` and
got a 404. With that fixed it ingests from TeX. The other old-style failures
should be retried before they are counted as PDF-only. The same paper, forced
through the PDF path, gave the same six chapters, 64 of 64 references and 15 of
16 figures.

## After the ingest: no float dropped

`lit/pdf_mineru.py` as the ingest uses it differs from the tuned converter in
one way that the score sees: a figure or table is never dropped. One without a
"Figure n:" caption stays as an unnumbered figure, and captions on a page of
their own are paired with the figures on the pages after them when the counts
agree (astro-ph/9501001, a PostScript submission, has all three figures so).
Holdout, both variants: **0.880 / 0.877**, after 0.871 / 0.867 at the first
holdout run of the committed code. On the scans figure recall went from 0.78 to
0.98, and no other metric moved by more than 0.01.
