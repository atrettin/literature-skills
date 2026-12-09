"""A PDF-only arXiv paper, converted by MinerU (`lit/pdf_mineru.py`) and written as chapters.

`arxiv_fetch.convert` calls this when arXiv serves a PDF instead of TeX. The
metadata, the publication and the manifest are the TeX path's; what differs is
where the blocks come from:

- The chapters are cut at the level-1 headings. What comes before the first
  one is chapter 0, "Front matter": usually the title, the authors and the
  abstract, but in a letter whose only heading is "Acknowledgments" it is the
  whole body. A paper with no heading at all becomes one chapter.
- The bibliography is resolved as the TeX path resolves it, and a numeric
  citation "[3]", "[3, 5]" or "[5-7]" becomes a `[cite: ...]` marker. An
  author-year citation stays plain text.
- The figures are cropped from the page and converted like the TeX path's.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from lit import arxiv_fetch, blocks, convert_figures, pdf_mineru, references
from lit.text import slugify

PARSER = "mineru"
CITATION = re.compile(r"\[(\d+(?:\s*[-–,]\s*\d+)*)\]")
INLINE_MATH = re.compile(r"(\$[^$]*\$)")
MAX_RANGE = 50  # "[1-200]" is no citation
TRUST_WARNING = ("converted from the PDF by MinerU: the maths, the tables and the reading "
                 "order can be wrong, and author-year citations are not linked")


def citation_keys(found: str) -> list[str]:
    keys: list[str] = []
    for part in re.split(r"\s*,\s*", found):
        ends = [int(n) for n in re.split(r"\s*[-–]\s*", part)]
        if len(ends) == 2 and 0 <= ends[1] - ends[0] <= MAX_RANGE:
            keys.extend(map(str, range(ends[0], ends[1] + 1)))
        elif len(ends) == 1:
            keys.append(str(ends[0]))
        else:
            return []
    return keys


def link_citations(text: str, key_tags: dict[str, list[str]]) -> str:
    """"[3, 5-7]" as `[cite: tag3, tag5, tag6, tag7]`, when the bibliography holds every number."""
    def replace(match: re.Match) -> str:
        keys = citation_keys(match.group(1))
        if not keys or any(key not in key_tags for key in keys):
            return match.group(0)
        return "[cite: %s]" % ", ".join(tag for key in keys for tag in key_tags[key])
    pieces = INLINE_MATH.split(text)  # odd pieces are maths, where "[1, 2]" is an interval
    return "".join(p if i % 2 else CITATION.sub(replace, p) for i, p in enumerate(pieces))


def chapters_of(result: list[dict], max_bytes: int) -> list[dict]:
    """The blocks cut into chapters: `{stem, number, title, subsections, blocks}`."""
    starts = [i for i, block in enumerate(result) if block["kind"] == "heading" and block["level"] == 1]
    if not starts:
        heading = {"kind": "heading", "level": 1, "number": "1", "title": "Text", "anchor": ""}
        groups, first = [[heading] + result], 1
    else:
        groups = [result[start:end] for start, end in zip(starts, starts[1:] + [len(result)])]
        first = 1
        if starts[0]:  # kept: the title and abstract again, or a letter's whole body
            front = {"kind": "heading", "level": 1, "number": "0", "title": "Front matter", "anchor": ""}
            groups, first = [[front] + result[:starts[0]]] + groups, 0
    chapters = []
    for index, group in enumerate(groups, start=first):
        title = group[0]["title"]
        subsections = [b["title"] for b in group if b["kind"] == "heading" and b["level"] == 2]
        cuts = [i for i, b in enumerate(group) if b["kind"] == "heading" and b["level"] == 2]
        size = sum(len(blocks.display(b).encode("utf-8")) for b in group)
        if size <= max_bytes or not cuts:
            chapters.append({"stem": "%02d_%s" % (index, slugify(title, whole_words=True)),
                             "number": str(index), "title": title, "subsections": subsections,
                             "blocks": group})
            continue
        pieces = [("opening", group[1:cuts[0]])] + [
            (group[start]["title"], group[start + 1:end]) for start, end in zip(cuts, cuts[1:] + [len(group)])]
        pieces = [(name, body) for name, body in pieces if body]
        for piece_index, (name, body) in enumerate(pieces, start=1):
            number = "%d.%d" % (index, piece_index)
            heading = {"kind": "heading", "level": 1, "number": number,
                       "title": "%s — %s" % (title, name), "anchor": ""}
            chapters.append({"stem": "%02d-%02d_%s" % (index, piece_index, slugify(name, whole_words=True)),
                             "number": number, "title": heading["title"],
                             "subsections": [b["title"] for b in body if b["kind"] == "heading" and b["level"] == 3],
                             "blocks": [heading] + body})
    return chapters


def convert(args, metadata: dict, publication: dict, pdf_bytes: bytes, warnings: list[str],
            work_dir: Path) -> dict:
    """Write the paper's chapters and figures from its PDF; returns the manifest."""
    pdf = work_dir / "paper.pdf"
    pdf.write_bytes(pdf_bytes)
    try:
        items = pdf_mineru.content_list(pdf)
    except Exception as error:  # torch out of memory, a model that failed to load
        raise arxiv_fetch.ParserFailure("MinerU failed on the PDF of %s: %s" % (args.arxiv_id, error),
                                        main_tex="", sections_found=0)
    result, bibliography = pdf_mineru.to_blocks(items)
    warnings.append(TRUST_WARNING)

    cited: list[dict] = []
    key_tags: dict[str, list[str]] = {}
    if bibliography and not args.no_references:
        try:
            cited, key_tags = references.collect_from_strings(
                bibliography, args.arxiv_id, getattr(args, "store_root", None) or args.literature_root,
                warnings)
        except Exception as error:  # the paper matters more than its bibliography
            warnings.append("the bibliography could not be resolved (%s); citations stay as "
                            "the PDF printed them" % error)
    for block in result:
        field = "text" if block["kind"] == "paragraph" else "caption"
        if block["kind"] in ("paragraph", "figure", "table") and block.get(field):
            block[field] = link_citations(block[field], key_tags)

    chapters = chapters_of(result, args.max_chapter_bytes)
    if not any(block["kind"] != "heading" for chapter in chapters for block in chapter["blocks"]):
        raise arxiv_fetch.ParserFailure("the PDF of %s produced no text" % args.arxiv_id,
                                        main_tex="", sections_found=0)
    for chapter in chapters:
        arxiv_fetch.fallback_anchors(arxiv_fetch.paragraph_anchors(chapter["blocks"]))
    if not args.dry_run:
        paper_dir = args.literature_root / args.slug
        if paper_dir.exists():
            shutil.rmtree(paper_dir)
        shown = [b for chapter in chapters for b in chapter["blocks"] if b["kind"] == "figure" and b["file"]]
        if shown:
            pdf_mineru.crop_figures(pdf, {b["file"] for b in shown}, paper_dir / convert_figures.RAW_DIR_NAME)
            (paper_dir / "figures").mkdir(parents=True, exist_ok=True)
            renames = convert_figures.convert_directory(paper_dir / "figures", warnings)
            for block in shown:
                block["file"] = renames.get(block["file"], block["file"])
        for chapter in chapters:
            path = blocks.write(paper_dir / blocks.TEXT_DIR / (chapter["stem"] + blocks.SUFFIX),
                                chapter["blocks"])
            chapter.update(bytes=path.stat().st_size, anchors=blocks.anchors(chapter["blocks"]),
                           words=sum(len(blocks.words(b).split()) for b in chapter["blocks"]))
    figures = [dict(block, chapter=chapter["title"], chapter_stem=chapter["stem"])
               for chapter in chapters for block in chapter["blocks"] if block["kind"] == "figure"]
    for chapter in chapters:
        chapter["blocks"] = len(chapter["blocks"])
    return arxiv_fetch.build_manifest(args, metadata, publication, cited, "", PARSER, chapters,
                                      figures, warnings, None, None)
