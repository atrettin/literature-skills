"""Markdown, as PDF converters write it, to blocks in the stored form (`lit/blocks.py`).

Most PDF converters produce Markdown: `#` headings, `$$` display maths, pipe or
HTML tables, and captions as lines that start with "Figure 3:". This maps that
into blocks, so a converter only has to produce the Markdown. A prototype for the
PDF benchmark (`lit/pdf_bench.py`), shared by all entrants so that their scores
compare the engines, not the mapping.
"""

from __future__ import annotations

import re

HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
NUMBERED = re.compile(r"^((?:[A-Z]|\d+)(?:\.\d+)*)\.?\s+(\S.*)$")
CAPTION = re.compile(r"^\**(fig(?:ure)?|table)\.?\s*(\w+(?:\.\d+)?)\**\s*[:.|]\s*\**\s*(.*)$", re.I)
MATH_OPEN = (("$$", "$$"), ("\\[", "\\]"))
ENVIRONMENT = re.compile(r"^\\begin\{(equation|align|eqnarray|gather|multline)\*?\}")
EMPHASIS = re.compile(r"(\*\*|__)(.*?)\1")
LETTERED = re.compile(r"^([IVX]{1,5}|[A-Z])\.\s+(\S.*)$")
ROMAN = re.compile(r"^[IVX]+$")


def heading(line: str, top: int) -> dict | None:
    found = HEADING.match(line)
    if not found:
        return None
    title = EMPHASIS.sub(r"\2", found.group(2)).strip()
    numbered = NUMBERED.match(title)
    number = ""
    lettered = LETTERED.match(title)  # revtex: "II. METHOD", "A. Setup"
    if numbered and (numbered.group(1)[0].isdigit() or "." in numbered.group(1)):
        number, title = numbered.group(1), numbered.group(2)
    elif lettered:
        number, title = lettered.group(1), lettered.group(2)
        if ROMAN.match(number):
            return {"kind": "heading", "level": 1, "number": number, "title": title, "anchor": ""}
    level = number.count(".") + 1 if number and number[0].isdigit() else max(1, len(found.group(1)) - top + 1)
    return {"kind": "heading", "level": level, "number": number, "title": title, "anchor": ""}


def caption(text: str) -> dict | None:
    found = CAPTION.match(EMPHASIS.sub(r"\2", text).strip())
    if not found:
        return None
    kind = "table" if found.group(1).lower() == "table" else "figure"
    block = {"kind": kind, "number": found.group(2), "caption": found.group(3).strip(), "anchor": ""}
    if kind == "figure":
        block["file"] = ""
    else:
        block["tex"] = ""
    return block


def chunks(markdown: str) -> list[tuple[str, str]]:
    """(kind, text) pieces: math, table, heading or text, in reading order."""
    lines = markdown.replace("\r\n", "\n").split("\n")
    pieces: list[tuple[str, str]] = []
    paragraph: list[str] = []

    def flush():
        if paragraph:
            pieces.append(("text", " ".join(line.strip() for line in paragraph)))
            paragraph.clear()

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        closing = next((close for open_, close in MATH_OPEN if line.startswith(open_)), None)
        environment = ENVIRONMENT.match(line)
        if closing or environment:
            flush()
            end = "\\end{%s" % environment.group(1) if environment else str(closing)
            body = [line[2:] if closing else line]
            if not (closing and line.endswith(closing) and len(line) > 2 * len(closing) - 1):
                i += 1
                while i < len(lines) and end not in lines[i]:
                    body.append(lines[i])
                    i += 1
                if i < len(lines):
                    body.append(lines[i] if environment else lines[i].split(closing)[0])
            tex = "\n".join(body).strip()
            if closing and tex.endswith(closing):
                tex = tex[: -len(closing)].strip()
            pieces.append(("math", tex))
        elif line.startswith("|") or line.lower().startswith("<table"):
            flush()
            body = [line]
            html = line.lower().startswith("<table")
            while not (html and "</table>" in body[-1].lower()) and i + 1 < len(lines) and \
                    (lines[i + 1].strip().startswith("|") if not html else True):
                i += 1
                body.append(lines[i].strip())
            pieces.append(("table", "\n".join(body)))
        elif HEADING.match(line):
            flush()
            pieces.append(("heading", line))
        elif not line:
            flush()
        elif not line.startswith("![") and line not in ("---", "***"):
            paragraph.append(line)
        i += 1
    flush()
    return pieces


def to_blocks(markdown: str) -> list[dict]:
    pieces = chunks(markdown)
    hashes = [len(HEADING.match(text).group(1)) for kind, text in pieces if kind == "heading"]  # type: ignore[union-attr]
    # One lone top-level heading is the paper's title, which the stored text has not.
    top = min(hashes) + 1 if hashes and hashes.count(min(hashes)) == 1 and len(hashes) > 1 else min(hashes or [1])
    result: list[dict] = []
    pending_table = None  # a table seen before its caption
    for kind, text in pieces:
        if kind == "heading":
            block = heading(text, top)
            if block and len(HEADING.match(text).group(1)) < top:  # type: ignore[union-attr]
                continue  # the title
            if block:
                result.append(block)
        elif kind == "math":
            result.append({"kind": "math", "env": "equation", "tex": text, "numbers": [], "anchor": ""})
        elif kind == "table":
            last = result[-1] if result else None
            if last and last["kind"] == "table" and not last["tex"]:
                last["tex"] = text
            else:
                pending_table = {"kind": "table", "number": "", "tex": text, "caption": "", "anchor": ""}
                result.append(pending_table)
        else:
            block = caption(text)
            if block and block["kind"] == "table" and pending_table is not None and result[-1] is pending_table:
                pending_table.update(number=block["number"], caption=block["caption"])
            elif block:
                result.append(block)
            else:
                result.append({"kind": "paragraph", "text": text, "anchor": ""})
            pending_table = None
    return result
