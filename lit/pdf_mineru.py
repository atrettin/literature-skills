"""A PDF to blocks, with MinerU's pipeline backend (layout, formula recognition, OCR; no VLM).

It reads both a PDF with a text layer and a scan without one (`parse_mode="auto"`
picks OCR by itself). It maps MinerU's content list onto the stored blocks
(`lit/blocks.py`) instead of its Markdown, so that the running headers, page
numbers and the bibliography, which MinerU labels, stay out of the text. The
bibliography comes back on its own, one string per entry, for
`lit/pdf_ingest.py` to resolve. `docs/pdf-tournament.md` holds the measurements
behind every choice here.

MinerU is the optional `[pdf]` extra; `available()` says whether it is installed.
"""

from __future__ import annotations

import hashlib
import html
import importlib.util
import os
import pickle
import re
from pathlib import Path

from lit import pdf_markdown
from lit.references import ENTRY_NUMBER

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
OPTIONS = dict(effort="medium", parse_mode="auto", image_analysis=False)
# A developer cache of the middle JSON, so that a change of the mapping
# re-scores in `lit/pdf_bench.py` in seconds. Off unless set.
CACHE = os.environ.get("MINERU_CACHE")
CROP_DPI = 216  # a whole multiple of 72 dpi, as pypdfium2 types its scale as int

FURNITURE = {"header", "footer", "page_number", "aside_text", "index"}
TAG = re.compile(r"\\tag\*?\{([^}]*)\}")
REFERENCES = re.compile(r"^(references?|bibliography|literature cited)$", re.I)
SKIPPED_TITLES = re.compile(r"^(abstract|contents|table of contents)$", re.I)
APPENDIX = re.compile(r"^([A-Z])\s+(\S.*)$")
SCRIPT = re.compile(r"<(sup|sub)>(.*?)</\1>")
BOLD = re.compile(r"</?(?:strong|b|em|i)>")
END = re.compile(r"[.!?:;][\"')\]]*$")
EMPTY_GROUP = re.compile(r"\{\s*\}")
LAST_ROW = re.compile(r"\\\\\s*(\\end\{)")
ONE_TOKEN = re.compile(r"([_^])\s*\{\s*(\\[A-Za-z]+|[A-Za-z0-9])\s*\}")
COMMAND = re.compile(r"\\[A-Za-z]+\*?$")
ENV_START = re.compile(r"\\begin\{(\w+)\*?\}(\s*\{[^{}]*\})?$")
# A figure's file names the region of the page it is cropped from, so that the
# mapping stays a pure function of the content list.
FIGURE_FILE = re.compile(r"^page(\d+)-(\d+)-(\d+)-(\d+)-(\d+)\.png$")


def available() -> bool:
    return importlib.util.find_spec("mineru") is not None


def middle_json(pdf: Path):
    data = pdf.read_bytes()
    key = hashlib.sha256(data + repr(sorted(OPTIONS.items())).encode()).hexdigest()[:20]
    cached = Path(CACHE) / f"{key}.pkl" if CACHE else None
    if cached and cached.exists():
        return pickle.loads(cached.read_bytes())
    from mineru.backend.analyze import doc_analyze  # pyright: ignore[reportMissingImports]

    middle, _ = doc_analyze(data, **OPTIONS)
    if cached:
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(pickle.dumps(middle))
    return middle


def content_list(pdf: Path) -> list[dict]:
    from mineru.render.content_list import render_content_list  # pyright: ignore[reportMissingImports]

    return render_content_list(middle_json(pdf))


def tex(text: str) -> str:
    """MinerU's formula TeX in the usual hand-written style: no \\tag, no bare or empty groups, `x_1`."""
    text = LAST_ROW.sub(r"\1", EMPTY_GROUP.sub("", TAG.sub("", text)))
    out, kept = [], []  # for each open "{": is it an argument, so kept?
    for i, char in enumerate(text):
        if i and text[i - 1] == "\\":
            pass  # \{ and \} are braces that print
        elif char == "{":
            before = text[:i].rstrip()
            start = ENV_START.search(before)  # a row's first cell, after any column spec
            argument = bool(before) and not before.endswith(("&", "\\\\")) and (
                bool(COMMAND.search(before)) or before[-1] in "^_}]") and not (
                start and (start.group(2) or start.group(1) != "array"))
            kept.append(argument)
            if not argument:
                continue
        elif char == "}" and kept and not kept.pop():
            continue
        out.append(char)
    return ONE_TOKEN.sub(r"\1\2", "".join(out)).strip()


def plain(text: str) -> str:
    """Text without the bold and italic markup MinerU leaves in, sub- and superscripts as TeX."""
    text = BOLD.sub("", pdf_markdown.EMPHASIS.sub(r"\2", html.unescape(text)))
    return SCRIPT.sub(lambda m: "$%s{%s}$" % ("^" if m.group(1) == "sup" else "_", m.group(2)), text)


def paragraph(text: str) -> dict:
    return {"kind": "paragraph", "text": plain(text), "anchor": ""}


def visual(item: dict) -> list[dict]:
    """A figure or table block for each "Figure 3: …" caption; a subfigure label alone makes none.

    The caption decides the kind: a "Figure" may be laid out as a table, and the other way round.
    Two floats side by side can share one layout box, and so its caption list, and its crop.
    """
    found = list(filter(None, map(pdf_markdown.caption, item.get(f"{item['type']}_caption") or [])))
    if not found and item["type"] == "table" and item.get("table_body"):
        found = [{"kind": "table", "number": "", "caption": "", "anchor": ""}]
    box = item.get("bbox")
    crop = "page%d-%d-%d-%d-%d.png" % (item.get("page_idx", 0), *(max(0, int(v)) for v in box)) \
        if box and len(box) == 4 else ""
    body = item.get("table_body", "")
    return [{**block, "tex": body} if block["kind"] == "table" else {**block, "file": crop} for block in found]


def to_blocks(items: list[dict]) -> tuple[list[dict], list[str]]:
    """MinerU's content list as blocks, and its bibliography as one string per entry."""
    result: list[dict] = []
    bibliography: list[str] = []
    in_references = referenced = roman = titled = False
    joinable: dict | None = None  # the last paragraph, while only furniture and floats follow it
    for item in items:
        kind, text = item["type"], (item.get("text") or "").strip()
        entries = [t.strip() for t in item.get("list_items") or [] if t.strip()]
        if kind in FURNITURE:
            continue
        if kind == "list" and item.get("sub_type") == "ref_text" and \
                sum(map(bool, map(ENTRY_NUMBER.match, entries))) * 2 > len(entries):
            bibliography.extend(map(plain, entries))  # affiliations come as "ref_text" too, without the [n]
            continue
        if kind == "text" and item.get("text_level"):
            joinable = None
            if item["text_level"] == 1 and not titled and not result:
                titled = True
                result.append(paragraph(text))  # the paper's title: front matter
                continue
            block = pdf_markdown.heading("# " + plain(text), 1)
            if not block:
                continue
            in_references = bool(REFERENCES.match(block["title"]))
            referenced = referenced or in_references
            if in_references or SKIPPED_TITLES.match(block["title"]):
                continue
            appendix = APPENDIX.match(block["title"]) if referenced and not block["number"] else None
            if appendix:  # "A Title" after the references
                block.update(number=appendix.group(1), title=appendix.group(2), level=1)
            if "." in block["number"]:  # A.7.1 as well as 3.1
                block["level"] = block["number"].count(".") + 1
            elif pdf_markdown.ROMAN.match(block["number"]):
                roman = True
            elif roman and re.fullmatch(r"[A-Z]", block["number"]):
                block["level"] = 2
            result.append(block)
            continue
        if in_references and kind in ("text", "list"):  # a float after the references stays
            bibliography.extend(map(plain, entries or ([text] if text else [])))
            continue
        if kind in ("text", "page_footnote") and text:
            if kind == "text" and joinable is not None and not END.search(joinable["text"]) \
                    and text[:1].islower():
                joinable["text"] += " " + plain(text)  # a paragraph cut by a column or page break
                continue
            float_caption = pdf_markdown.caption(text) if kind == "text" else None
            if float_caption:  # a caption the layout model took for body text
                result.append(float_caption)
                continue
            result.append(paragraph(text))
            if kind == "text":
                joinable = result[-1]
        elif kind == "list":
            result.extend(map(paragraph, entries))
            joinable = None
        elif kind == "equation" and text:
            result.append({"kind": "math", "env": "equation", "tex": tex(text),
                           "numbers": [n.strip() for n in TAG.findall(text)], "anchor": ""})
            joinable = None
        elif kind in ("image", "chart", "table"):
            result.extend(visual(item))
        elif kind == "code":
            result.append({"kind": "code", "text": item.get("code_body", ""), "anchor": ""})
            joinable = None
    return split_bibliography(result, bibliography)


def split_bibliography(result: list[dict], bibliography: list[str]) -> tuple[list[dict], list[str]]:
    """An unheaded revtex bibliography, a run of three or more "[n] …" paragraphs, joins the rest."""
    keep, run = [], []
    for block in result + [{"kind": "end"}]:
        if block["kind"] == "paragraph" and ENTRY_NUMBER.match(block["text"]):
            run.append(block)
            continue
        if len(run) < 3:
            keep.extend(run)
        else:
            bibliography.extend(b["text"] for b in run)
        run = []
        keep.append(block)
    return keep[:-1], bibliography


def crop_figures(pdf: Path, files: set[str], out_dir: Path) -> None:
    """Each figure's region of its page, rendered at CROP_DPI into `out_dir`."""
    import pypdfium2  # pyright: ignore[reportMissingImports]  # comes with MinerU

    out_dir.mkdir(parents=True, exist_ok=True)
    document, pages = pypdfium2.PdfDocument(str(pdf)), {}
    try:
        for name in sorted(files):
            page, *box = map(int, FIGURE_FILE.match(name).groups())  # type: ignore[union-attr]
            if page not in pages:
                pages[page] = document[page].render(scale=CROP_DPI // 72).to_pil()
            width, height = pages[page].size
            region = (box[0] * width // 1000, box[1] * height // 1000,
                      box[2] * width // 1000, box[3] * height // 1000)
            pages[page].crop(region).save(out_dir / name)
    finally:
        document.close()


def convert(pdf: Path, work_dir: Path) -> list[dict]:
    """The converter `lit/pdf_bench.py` scores; it crops no figure."""
    return to_blocks(content_list(pdf))[0]


if __name__ == "__main__":  # the TeX cleanup's check
    assert tex(r"\begin{aligned} { h _ { 1 } = x , } \\ { y } \\ \end{aligned}\tag{1}") == \
        r"\begin{aligned}  h _1 = x ,  \\  y  \end{aligned}"
    assert tex(r"\frac { d ^ { 2 } } { d Q } \left\{ a \right\}") == r"\frac { d ^2 } { d Q } \left\{ a \right\}"
    print("ok")
