"""Score a PDF conversion against the TeX conversion of the same paper.

Every paper the collection ingested from TeX is a labelled example. Its stored
`text/*.jsonl` blocks are the ground truth, and its arXiv PDF is the input. This
is a tool for developers, so it is not a `litdb` command:

    python -m lit.pdf_bench fetch                  # download the PDFs, make the scans
    python -m lit.pdf_bench candidates 30          # cited arXiv papers not held yet
    python -m lit.pdf_bench run --converter lit.pdf_bench:pdftotext [--out run.json]

To grow the corpus: `litdb add-paper --auto $(python -m lit.pdf_bench candidates 30)`,
then `fetch` again.

**Two variants per paper.** `text` is the PDF arXiv serves, with its text
layer. `scan` is that PDF rendered to grayscale pages, slightly rotated,
noised and blurred, and saved again as JPEG images only. It stands in for an old
paper scanned from print, which only OCR can read. A converter gets a PDF path
either way, and has to notice a missing text layer itself, as the real backend
will.

**A converter** is `convert(pdf: Path, work_dir: Path) -> list[dict]`, and
returns blocks in the stored form (`lit/blocks.py`). The backend has to produce
those blocks, so the score measures what will ship.

**The scores** are all in [0, 1], and `None` where the paper has none of the
thing scored:

    text_order        SequenceMatcher ratio of all words, in reading order
    text_recall       bag-of-words share of the true words found
    text_precision    bag-of-words share of the found words that are true
    headings_f1       heading titles, matched as a multiset
    heading_levels    the share of matched headings at the right level
    paragraphs        min/max of the paragraph counts: merged or split text
    math_recall       display-maths blocks found, by count
    math_tex          mean best similarity of each true block's TeX
    figure_recall, figure_captions, table_recall, table_captions

`overall` is the weighted mean of these (`WEIGHTS`) and ranks converters;
`seconds` is the wall time of one conversion. Tune on `--split dev` (`--quick`
for six short papers), and report `--split holdout`.

Words are compared after NFKC, lowercasing, and dropping `[cite: …]`, `[ref: …]`
and inline maths, since a PDF shows those as numbers and glyphs.

A paper ingested before `paper.json` recorded `arxiv_version` is fetched at
arXiv's latest version, which can differ from the TeX that was ingested.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import difflib
import hashlib
import importlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Callable

from lit import blocks, http, paths, reference_store, source_cache
from lit.text import normalize_title

PDF_URL = "https://arxiv.org/pdf/%s"
PDF_HOST = "arxiv.org"
PDF_KIND = "arxiv-pdf"
TIMEOUT_S = 120.0
TEX_PARSERS = ("texsoup", "fallback")
VARIANTS = ("text", "scan")

# What a scan looks like. A knob for tuning the difficulty, not a constant of nature.
SCAN_DPI = 300
SCAN_MAX_ANGLE = 0.7
SCAN_BLUR = 0.8
SCAN_NOISE = 0.08
# JPEG, as most scans are. Lower is smaller and blockier; at 300 dpi a page is ~0.5 MB.
SCAN_QUALITY = 50

MARKER = re.compile(r"\[(?:cite|ref):[^\]]*\]")
INLINE_MATH = re.compile(r"\$[^$]*\$|\\\(.*?\\\)")
WORD = re.compile(r"[^\W_]+")

Converter = Callable[[Path, Path], list]

# The one number a converter is ranked by: a weighted mean of the scores above,
# renormalised over those that are not None. Text is what search reads, so it
# weighs most. Fixed before comparing converters, so nobody tunes the weights.
WEIGHTS = {"text_order": 0.25, "text_recall": 0.125, "text_precision": 0.125,
           "headings_f1": 0.15, "paragraphs": 0.10,
           "math_recall": 0.05, "math_tex": 0.10,
           "figure_recall": 0.05, "table_recall": 0.05}

# Tune on `dev`, report `holdout`: about a third of the corpus, chosen by the slug's hash.
SPLITS = ("all", "dev", "holdout")
# Six short dev papers, physics and ML, for quick iterations.
QUICK = ("harvey_2007_anomaly_mediated_neutrino_photon", "jia_2014_caffe_convolutional_architecture_fast",
         "howard_2017_mobilenets_efficient_convolutional_neural", "ioffe_2015_batch_normalization_accelerating_deep",
         "hinton_2022_forward_forward", "granados_2026_high_statistics")


# --------------------------------------------------------------------------
# the corpus
# --------------------------------------------------------------------------


def corpus(root: Path) -> list[dict]:
    """The `paper.json` of each paper converted from TeX, with its slug."""
    papers = []
    for path in paths.paper_files(root):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("parser") in TEX_PARSERS and manifest.get("arxiv_id"):
            papers.append({**manifest, "slug": path.parent.name})
    return papers


def split_of(slug: str) -> str:
    return "holdout" if int(hashlib.sha1(slug.encode("utf-8")).hexdigest(), 16) % 3 == 0 else "dev"


def page_count(pdf: Path) -> int:
    info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout
    found = re.search(r"^Pages:\s+(\d+)", info, re.M)
    return int(found.group(1)) if found else 0


def identifier(manifest: dict) -> str:
    return manifest["arxiv_id"] + (manifest.get("arxiv_version") or "")


def bench_dir() -> Path:
    """Where the scans go: derived files, kept apart from the downloads' eviction."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "litdb" / "pdf-bench"


def pdf_path(manifest: dict, variant: str, dpi: int = SCAN_DPI, clean: bool = False) -> Path | None:
    if variant == "text":
        return source_cache.path(PDF_KIND, identifier(manifest))
    name = "%s-scan-%d%s.pdf" % (identifier(manifest).replace("/", "_"), dpi, "-clean" if clean else "")
    return bench_dir() / name


def fetch_pdf(manifest: dict) -> Path:
    """The paper's PDF on disk, downloaded unless the source cache has it."""
    ident = identifier(manifest)
    if source_cache.directory() is None:
        raise RuntimeError("the source cache is off (LITERATURE_SOURCE_CACHE); it holds the PDFs")
    target = source_cache.path(PDF_KIND, ident)
    if target is None:
        payload = http.get(PDF_URL % ident, PDF_HOST, TIMEOUT_S)
        if payload[:5] != b"%PDF-":
            raise RuntimeError("arXiv served no PDF for %s" % ident)
        target = source_cache.store(PDF_KIND, ident, payload)
        if target is None:
            raise RuntimeError("the source cache did not keep %s (over its limit?)" % ident)
    return target


def make_scan(pdf: Path, target: Path, seed: str, dpi: int = SCAN_DPI, clean: bool = False) -> Path:
    """An image-only copy of `pdf`, made to look scanned. The seed fixes the noise."""
    from PIL import Image, ImageFilter

    if shutil.which("gs") is None:
        raise RuntimeError("ghostscript (gs) is not installed: brew install ghostscript")
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory() as work:
        subprocess.run(["gs", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dQUIET", "-sDEVICE=pnggray",
                        "-r%d" % dpi, "-dTextAlphaBits=4", "-dGraphicsAlphaBits=4",
                        "-sOutputFile=%s" % Path(work, "page-%04d.png"), str(pdf)],
                       check=True, capture_output=True)
        pages = []
        # ponytail: every page is held in memory until the save, ~8 MB a page at
        # 300 dpi; write page by page if a long thesis runs out of memory.
        for page_file in sorted(Path(work).glob("page-*.png")):
            page = Image.open(page_file).convert("L")
            if not clean:
                page = page.rotate(rng.uniform(-SCAN_MAX_ANGLE, SCAN_MAX_ANGLE),
                                   resample=Image.Resampling.BICUBIC, fillcolor=255)
                # Noise, then blur: the paper's grain seen through the scanner's optics.
                noise = Image.frombytes("L", page.size, rng.randbytes(page.width * page.height))
                page = Image.blend(page, noise, SCAN_NOISE).filter(ImageFilter.GaussianBlur(SCAN_BLUR))
            pages.append(page)
    if not pages:
        raise RuntimeError("ghostscript rendered no page of %s" % pdf)
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(".partial-" + target.name)
    pages[0].save(partial, "PDF", save_all=True, append_images=pages[1:], resolution=dpi,
                  quality=SCAN_QUALITY)
    os.replace(partial, target)
    return target


def candidates(root: Path, count: int) -> list[str]:
    """Cited arXiv papers not held: the most cited by this collection first."""
    held = reference_store.held_index(root)
    found = []
    for record in reference_store.load(root):
        if not record.get("arxiv_id"):
            continue
        if any(key in held for key in reference_store.identity_keys(record)):
            continue
        found.append(record)
    found.sort(key=lambda record: (-len(record.get("cited_by") or []),
                                   reference_store.most_cited_first(record)))
    return [reference_store.normalize_arxiv(record["arxiv_id"]) for record in found[:count]]


# --------------------------------------------------------------------------
# the scores
# --------------------------------------------------------------------------


def words(text: str) -> list[str]:
    text = INLINE_MATH.sub(" ", MARKER.sub(" ", unicodedata.normalize("NFKC", text)))
    return WORD.findall(text.lower())


def ratio(a, b) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def count_recall(truth: list, found: list) -> float | None:
    return min(len(found), len(truth)) / len(truth) if truth else None


def best_match(truth: list[str], found: list[str]) -> float | None:
    """The mean, over the true strings, of the closest found string's similarity."""
    if not truth:
        return None
    if not found:
        return 0.0
    # ponytail: all pairs; fine for hundreds of equations, index by length if slow.
    return sum(max(ratio(t, f) for f in found) for t in truth) / len(truth)


def of_kind(paper: list[dict], kind: str) -> list[dict]:
    return [block for block in paper if block.get("kind") == kind]


def score(truth: list[dict], found: list[dict]) -> dict:
    true_words = [w for block in truth for w in words(blocks.words(block))]
    found_words = [w for block in found for w in words(blocks.words(block))]
    true_bag, found_bag = collections.Counter(true_words), collections.Counter(found_words)
    common = sum((true_bag & found_bag).values())

    true_heads = {normalize_title(b.get("title", "")): b.get("level") for b in of_kind(truth, "heading")}
    found_heads = {normalize_title(b.get("title", "")): b.get("level") for b in of_kind(found, "heading")}
    true_titles = collections.Counter(normalize_title(b.get("title", "")) for b in of_kind(truth, "heading"))
    found_titles = collections.Counter(normalize_title(b.get("title", "")) for b in of_kind(found, "heading"))
    matched = sum((true_titles & found_titles).values())
    head_total = sum(true_titles.values()) + sum(found_titles.values())
    shared = set(true_heads) & set(found_heads)

    paragraphs = len(of_kind(truth, "paragraph")), len(of_kind(found, "paragraph"))
    squash = lambda text: re.sub(r"\s+", "", text or "")
    maths = [squash(b.get("tex")) for b in of_kind(truth, "math")], \
            [squash(b.get("tex")) for b in of_kind(found, "math")]
    result = {
        "text_order": ratio(true_words, found_words) if true_words else None,
        "text_recall": common / len(true_words) if true_words else None,
        "text_precision": common / len(found_words) if found_words else (None if not true_words else 0.0),
        "headings_f1": 2 * matched / head_total if true_titles else None,
        "heading_levels": (sum(true_heads[t] == found_heads[t] for t in shared) / len(shared)
                           if shared else None),
        "paragraphs": min(paragraphs) / max(paragraphs) if paragraphs[0] else None,
        "math_recall": count_recall(maths[0], maths[1]),
        "math_tex": best_match(maths[0], maths[1]),
    }
    for kind in ("figure", "table"):
        true_caps = [" ".join(words(b.get("caption", ""))) for b in of_kind(truth, kind)]
        found_caps = [" ".join(words(b.get("caption", ""))) for b in of_kind(found, kind)]
        result[kind + "_recall"] = count_recall(true_caps, found_caps)
        result[kind + "_captions"] = best_match(true_caps, found_caps)
    result["overall"] = overall(result)
    return result


def overall(result: dict) -> float | None:
    present = {key: weight for key, weight in WEIGHTS.items() if result.get(key) is not None}
    total = sum(present.values())
    return sum(result[key] * weight for key, weight in present.items()) / total if total else None


def mean(rows: list[dict]) -> dict:
    keys = [key for key in rows[0] if key not in ("slug", "error")] if rows else []
    result = {}
    for key in keys:
        values = [row[key] for row in rows if isinstance(row.get(key), (int, float))]
        result[key] = sum(values) / len(values) if values else None
    return result


# --------------------------------------------------------------------------
# the baseline converter
# --------------------------------------------------------------------------


def pdftotext(pdf: Path, work_dir: Path) -> list[dict]:
    """The floor: poppler's text layer, one paragraph per blank-line chunk."""
    if shutil.which("pdftotext") is None:
        raise RuntimeError("pdftotext is not installed: brew install poppler")
    out = work_dir / "out.txt"
    subprocess.run(["pdftotext", str(pdf), str(out)], check=True, capture_output=True)
    chunks = re.split(r"\n\s*\n", out.read_text(encoding="utf-8", errors="replace"))
    return [{"kind": "paragraph", "anchor": "", "text": " ".join(chunk.split())}
            for chunk in chunks if chunk.strip()]


def load_converter(spec: str) -> Converter:
    module, _, name = spec.partition(":")
    if not name:
        raise SystemExit("--converter takes module:function, e.g. lit.pdf_bench:pdftotext")
    return getattr(importlib.import_module(module), name)


# --------------------------------------------------------------------------
# the commands
# --------------------------------------------------------------------------


def git_commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, cwd=Path(__file__).parent).stdout.strip()
    except OSError:
        return ""


def cmd_fetch(args) -> int:
    failed = 0
    for manifest in select(args):
        slug = manifest["slug"]
        try:
            pdf = fetch_pdf(manifest)
            line = "%s: %s" % (slug, pdf)
            if not args.no_scan:
                scan = pdf_path(manifest, "scan", args.dpi, args.clean)
                assert scan is not None
                if not scan.is_file():
                    make_scan(pdf, scan, slug, args.dpi, args.clean)
                line += ", %s" % scan
            print(line)
        except Exception as error:  # one paper's failure is that paper's
            failed += 1
            print("%s: FAILED %s" % (slug, error), file=sys.stderr)
    return 1 if failed else 0


def cmd_candidates(args) -> int:
    print("\n".join(candidates(args.literature_root, args.count)))
    return 0


COLUMNS = ("overall", "seconds", "text_order", "text_recall", "text_precision", "headings_f1", "paragraphs",
           "math_recall", "math_tex", "figure_recall", "table_recall")


def table(variant: str, rows: list[dict]) -> str:
    cell = lambda value: "  -  " if value is None else "%.3f" % value
    width = max([len(row["slug"]) for row in rows] + [4])
    lines = ["[%s]" % variant, "%-*s  %s" % (width, "slug", "  ".join(c[:10].rjust(10) for c in COLUMNS))]
    for row in rows + [{"slug": "MEAN", **mean([r for r in rows if "error" not in r])}]:
        if "error" in row:
            lines.append("%-*s  ERROR %s" % (width, row["slug"], row["error"][:100]))
        else:
            lines.append("%-*s  %s" % (width, row["slug"], "  ".join(cell(row.get(c)).rjust(10) for c in COLUMNS)))
    return "\n".join(lines)


def cmd_run(args) -> int:
    convert = load_converter(args.converter)
    if args.pdf:  # unscored: no truth, so convert and keep for reading
        for pdf in args.pdf:
            with tempfile.TemporaryDirectory() as work:
                found = convert(pdf, Path(work))
            target = (args.keep or Path(".")) / "pdf" / (pdf.stem + blocks.SUFFIX)
            blocks.write(target, found)
            print("%s: %d blocks -> %s" % (pdf, len(found), target))
        return 0
    variants = VARIANTS if args.variant == "both" else (args.variant,)
    report = {"converter": args.converter, "commit": git_commit(), "split": args.split,
              "quick": args.quick, "max_pages": args.max_pages,
              "date": datetime.datetime.now().isoformat(timespec="seconds"),
              "dpi": args.dpi, "clean": args.clean, "variants": {}}
    papers = select(args)
    for variant in variants:
        rows = []
        for manifest in papers:
            slug = manifest["slug"]
            pdf = pdf_path(manifest, variant, args.dpi, args.clean)
            if pdf is None or not pdf.is_file():
                rows.append({"slug": slug, "error": "no %s PDF; run fetch first" % variant})
                continue
            truth = [block for path in paths.text_of(args.literature_root, slug)
                     for block in blocks.read(path)]
            try:
                start = time.monotonic()
                with tempfile.TemporaryDirectory() as work:
                    found = convert(pdf, Path(work))
                seconds = time.monotonic() - start
            except Exception as error:  # a crash is a score too
                rows.append({"slug": slug, "error": "%s: %s" % (type(error).__name__, error)})
                continue
            if args.keep:
                blocks.write(args.keep / variant / (slug + blocks.SUFFIX), found)
            rows.append({"slug": slug, **score(truth, found), "seconds": seconds})
        report["variants"][variant] = {"papers": rows, "mean": mean([r for r in rows if "error" not in r])}
        print(table(variant, rows) + "\n")
    if args.out:
        args.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return 0


def select(args) -> list[dict]:
    papers = corpus(args.literature_root)
    if getattr(args, "slug", None):
        papers = [paper for paper in papers if paper["slug"] in args.slug]
    if getattr(args, "quick", False):
        papers = [paper for paper in papers if paper["slug"] in QUICK]
    if getattr(args, "split", "all") != "all":
        papers = [paper for paper in papers if split_of(paper["slug"]) == args.split]
    if getattr(args, "max_pages", None):
        def short(paper):
            pdf = pdf_path(paper, "text")
            return pdf is not None and pdf.is_file() and page_count(pdf) <= args.max_pages
        papers = [paper for paper in papers if short(paper)]
    return papers


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m lit.pdf_bench", description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--literature-root", type=Path, default=paths.default_root())
    commands = parser.add_subparsers(dest="command", required=True)

    def scan_options(sub):
        sub.add_argument("--slug", nargs="+", help="only these papers")
        sub.add_argument("--dpi", type=int, default=SCAN_DPI, help="scan resolution")
        sub.add_argument("--clean", action="store_true", help="a pure raster: no rotation, blur or noise")
        sub.add_argument("--split", choices=SPLITS, default="all", help="tune on dev, report holdout")
        sub.add_argument("--quick", action="store_true", help="only the six QUICK papers")
        sub.add_argument("--max-pages", type=int, help="skip papers whose PDF is longer")

    fetch = commands.add_parser("fetch", help="download the PDFs and make their scans")
    scan_options(fetch)
    fetch.add_argument("--no-scan", action="store_true")
    fetch.set_defaults(handler=cmd_fetch)

    cand = commands.add_parser("candidates", help="cited arXiv papers the collection does not hold")
    cand.add_argument("count", type=int)
    cand.set_defaults(handler=cmd_candidates)

    run = commands.add_parser("run", help="score a converter")
    scan_options(run)
    run.add_argument("--converter", required=True, help="module:function")
    run.add_argument("--variant", choices=VARIANTS + ("both",), default="both")
    run.add_argument("--out", type=Path, help="write the full results as JSON")
    run.add_argument("--keep", type=Path, help="write each converted paper's blocks here")
    run.add_argument("--pdf", type=Path, nargs="+", help="convert these PDFs unscored, into --keep/pdf/")
    run.set_defaults(handler=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
