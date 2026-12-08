#!/usr/bin/env python3
"""Download an arXiv paper's TeX source and write it into the literature database.

Writes, under `<literature-root>/<slug>/`:

    text/NN_<title>.jsonl         one file per \\section, long ones split further
    figures/<figure files>        every figure the paper includes

It writes what is **stored** and nothing that is rendered. `litdb render` turns
the stored blocks into the Markdown a person reads, in whichever flavor the
collection holds, and `paper.json` is written by the caller: the slug is derived
from the metadata this fetch brings, so the paper is converted into a scratch
directory and moved to its name afterwards.

The manifest's `publication` block says where the paper was published. arXiv
alone cannot answer that, so it comes from INSPIRE-HEP; pass --no-inspire to
skip that lookup.

Usage:
    arxiv_fetch.py 1706.03621 --slug alvarez-ruso_2017_nustec_review
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

from lit import blocks, cli, convert_figures, http
from lit import inspire_lookup
from lit import paths
from lit import rate_gate
from lit import reference_store
from lit import references
from lit import source_cache
from lit.arxiv_search import fetch_feed, parse_entries, read_feed, split_id
from lit.text import collapse_whitespace, slugify

EPRINT_URL = "https://arxiv.org/e-print/%s"
EPRINT_HOST = "arxiv.org"
REQUEST_TIMEOUT_S = 120.0
DEFAULT_MAX_CHAPTER_BYTES = 40000

# The sentinel that brackets a placeholder key. Private-use characters, so a
# key that survives the restore stays readable text rather than turning the
# file into something `grep` treats as binary.
SENTINEL_OPEN = "\ue000"
SENTINEL_CLOSE = "\ue001"
# How often restore walks its items. One pass answers a payload that holds a
# key; each further pass answers one more level of nesting.
RESTORE_PASSES = 4
# What a placeholder key leaves behind when the restore misses it. The text
# then reads `$\sim PH5 13$%` where the paper wrote a number, so it is a defect
# to report and not a thing to repair in place.
RESIDUE = re.compile(r"PH\d+")
# Every C0 control character other than the newline and the tab. None of them
# carries meaning in Markdown, and a NUL byte hides the rest of the file from
# `grep`.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f]")
# The length under which a block gets no paragraph anchor and no number. A
# block this short is a stub, a caption line or a fragment the conversion left
# standing, and an anchor line above it costs more noise than the address earns.
# One sentence of prose is longer than this.
PARAGRAPH_ANCHOR_MIN_CHARS = 80

FIGURE_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".eps", ".epsi", ".ps", ".gif", ".svg")

# How a figure names its file. \includegraphics carries a star form, and older
# papers reach for the epsf and psfig interfaces instead — a paper using any of
# these would otherwise arrive with no figures at all.
GRAPHIC_COMMAND = re.compile(
    r"\\(?:includegraphics|epsfbox|epsffile|plotone|plottwo)\*?\s*"
    r"(?:\[[^\]]*\])?\s*\{([^}]*)\}"
)
# `psfig` and `epsfig` name the file with a key, and they accept two spellings
# of that key. `figure=` is the older one and the commoner one in a paper of the
# 1990s or 2000s. A pattern that reads `file=` alone drops every such figure
# without a word, and the paper's own \ref commands then point at figures that
# are not there.
GRAPHIC_KEYVALUE = re.compile(
    r"\\(?:psfig|epsfig)\s*\{[^}]*?\b(?:figure|file)\s*=\s*([^,}]+)[^}]*\}"
)
FIGURE_ENVIRONMENTS = ("figure*", "figure", "wrapfigure", "SCfigure")
TABLE_ENVIRONMENTS = ("table*", "table", "longtable", "sidewaystable")
MATH_ENVIRONMENTS = (
    "equation*", "equation", "align*", "align", "eqnarray*", "eqnarray",
    "gather*", "gather", "multline*", "multline", "split", "displaymath",
    "flalign*", "flalign",
)
VERBATIM_ENVIRONMENTS = ("verbatim", "lstlisting", "Verbatim")

# Display maths is written as $$...$$ so that a Markdown preview renders it.
# KaTeX — what VS Code's preview uses — knows some of these environments and
# not others, so the body is unwrapped or re-wrapped accordingly.
BARE_MATH_ENVIRONMENTS = frozenset({"equation", "equation*", "displaymath"})
ALIGNED_MATH_ENVIRONMENTS = frozenset(
    {"eqnarray", "eqnarray*", "flalign", "flalign*", "multline", "multline*"}
)
# Valid LaTeX inside display maths that KaTeX rejects outright, taking the
# whole equation down with it.
# A TeX control word ends at the first non-letter, so "\alt350" is \alt
# followed by 350. \b would not see a boundary there — hence the lookahead.
END = r"(?![a-zA-Z])"
MATH_NOISE = re.compile(
    r"\\label\s*\{[^}]*\}|\\(?:nonumber|notag)%s|\\(?:vspace|hspace)\*?\s*\{[^}]*\}" % END
)
MATH_REWRITES = (
    # \ensuremath{X} is a no-op inside maths; dropping the name leaves {X}.
    (re.compile(r"\\ensuremath\s*(?=\{)"), ""),
    (re.compile(r"\\thinspace" + END), r"\\,"),
    (re.compile(r"\\medspace" + END), r"\\;"),
    (re.compile(r"\\negthinspace" + END), r"\\!"),
    (re.compile(r"\\mbox" + END), r"\\text"),
    (re.compile(r"\\eqref\s*\{[^}]*\}"), ""),
    # Spacing fillers that only mean something to a real typesetter.
    (re.compile(r"\\(?:hfill|hfil|vfill|noindent|protect|nobreak)" + END), ""),
    # REVTeX-era shorthands for "approximately less/greater than".
    (re.compile(r"\\alt" + END), r"\\lesssim"),
    (re.compile(r"\\agt" + END), r"\\gtrsim"),
    # The isotope package, standard in nuclear physics: \isotope[A][Z]{X}.
    (
        re.compile(r"\\isotope\s*\[([^\]]*)\]\s*\[([^\]]*)\]\s*\{([^}]*)\}"),
        r"{}^{\1}_{\2}\\mathrm{\3}",
    ),
    (re.compile(r"\\isotope\s*\[([^\]]*)\]\s*\{([^}]*)\}"), r"{}^{\1}\\mathrm{\2}"),
    (re.compile(r"\\isotope\s*\{([^}]*)\}"), r"\\mathrm{\1}"),
)

# Width in pixels for the figures embedded in the chapters.
FIGURE_WIDTH_PX = 500

# Commands whose whole call (name plus braced arguments) is dropped.
DROP_WITH_ARGS = (
    "label", "index", "vspace", "hspace", "setlength", "addcontentsline",
    "bibliographystyle", "bibliography", "pagestyle", "thispagestyle",
    "hypersetup", "affiliation", "altaffiliation", "thanks", "acknowledgments",
    "color", "definecolor", "colorbox", "pagecolor", "graphicspath",
)
# Commands that are dropped on their own, with no arguments to consume.
DROP_BARE = (
    "noindent", "centering", "bigskip", "medskip", "smallskip", "clearpage",
    "newpage", "hline", "toprule", "midrule", "bottomrule", "par", "raggedright",
    "footnotesize", "scriptsize", "small", "normalsize", "large", "Large",
    "LARGE", "huge", "Huge", "it", "bf", "rm", "sf", "tt", "em", "maketitle",
    "tableofcontents", "linebreak", "newline", "protect", "displaystyle",
)
# Commands replaced by the text of their single braced argument.
UNWRAP = (
    "emph", "textit", "textbf", "textrm", "textsf", "texttt", "textsc",
    "textnormal", "textup", "textsl", "mbox", "hbox", "text", "underline",
    "uppercase", "lowercase", "title", "author", "caption", "footnotesize",
)


# ==========================================================================
# small TeX scanning helpers
# ==========================================================================


def skip_spaces(text: str, index: int) -> int:
    while index < len(text) and text[index] in " \t\n":
        index += 1
    return index


def match_brace(text: str, open_index: int) -> int:
    """Given the index of '{', return the index just past its matching '}'."""
    depth = 0
    index = open_index
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return len(text)


def read_optional(text: str, index: int) -> int:
    """Skip a '[...]' optional argument if one starts at `index`."""
    index = skip_spaces(text, index)
    if index < len(text) and text[index] == "[":
        depth = 0
        while index < len(text):
            if text[index] == "[":
                depth += 1
            elif text[index] == "]":
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
    return index


def read_group(text: str, index: int) -> tuple[str, int]:
    """Read a '{...}' argument at `index`. Returns (contents, index past it)."""
    index = skip_spaces(text, index)
    if index < len(text) and text[index] == "{":
        end = match_brace(text, index)
        return text[index + 1 : end - 1], end
    return "", index


def find_environment(text: str, name: str, start: int = 0) -> tuple[int, int, str] | None:
    """Find the next \\begin{name}...\\end{name}, respecting nesting.

    Returns (start_index, end_index, body) or None.
    """
    opener = "\\begin{%s}" % name
    closer = "\\end{%s}" % name
    begin = text.find(opener, start)
    if begin < 0:
        return None
    depth = 1
    cursor = begin + len(opener)
    while depth:
        next_open = text.find(opener, cursor)
        next_close = text.find(closer, cursor)
        if next_close < 0:
            return begin, len(text), text[begin + len(opener) :]
        if 0 <= next_open < next_close:
            depth += 1
            cursor = next_open + len(opener)
        else:
            depth -= 1
            cursor = next_close + len(closer)
    body_start = begin + len(opener)
    return begin, cursor, text[body_start : cursor - len(closer)]


def strip_comments(text: str) -> str:
    out = []
    for line in text.split("\n"):
        cleaned = re.sub(r"(?<!\\)((?:\\\\)*)%.*$", r"\1", line)
        out.append(cleaned)
    return "\n".join(out)


# ==========================================================================
# download and extract
# ==========================================================================


class NoSource(RuntimeError):
    """arXiv served no TeX for this paper: a PDF, an empty archive, or an error.

    Carries what the driver reports as `NO_ARXIV_SOURCE`. It is a fact about
    the submission, so no retry and no other paper answers it.
    """

    def __init__(self, message: str, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.reason = message


class PdfOnly(NoSource):
    """arXiv served a PDF: a PDF-only submission, which `lit/pdf_ingest.py` can convert."""

    def __init__(self, message: str, pdf: bytes) -> None:
        super().__init__(message)
        self.pdf = pdf


class MetadataUnavailable(RuntimeError):
    """arXiv did not answer for the paper, so its identity is unknown.

    Carries what the driver reports as `NETWORK_UNAVAILABLE`. It says nothing
    about the paper: the same request usually answers a minute later.
    """


class ParserFailure(RuntimeError):
    """The source parsed to no section, or to no chapter holding text.

    Carries what the driver reports as `PARSER_FAILURE`. Such a paper needs a
    conversion by hand, or none.
    """

    def __init__(self, message: str, main_tex: str = "", sections_found: int = 0) -> None:
        super().__init__(message)
        self.main_tex = main_tex
        self.sections_found = sections_found


def download_source(arxiv_id: str, work_dir: Path) -> Path:
    """Download the e-print, or take it from the source cache, and extract it.

    The cache keeps the payload as it arrived, a PDF included. A PDF raises
    `PdfOnly`, which carries it to the PDF conversion; so does a PostScript
    submission (no .tex, a .ps), converted to PDF by Ghostscript.
    """
    url = EPRINT_URL % arxiv_id
    payload = source_cache.load("arxiv", arxiv_id)
    if payload is None:
        try:
            payload = http.get(url, EPRINT_HOST, REQUEST_TIMEOUT_S)
        except urllib.error.HTTPError as error:
            raise NoSource(
                "arXiv returned HTTP %s for %s. The submission may be PDF-only, "
                "which carries no TeX source." % (error.code, url),
                http_status=error.code,
            )
        except (urllib.error.URLError, TimeoutError) as error:
            raise NoSource("download of %s failed: %s" % (url, error))
        if payload:
            source_cache.store("arxiv", arxiv_id, payload)

    if not payload:
        raise NoSource("arXiv served an empty source archive for %s" % arxiv_id)

    source_dir = work_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)

    if payload[:2] == b"\x1f\x8b":
        payload_plain = gzip.decompress(payload)
    else:
        payload_plain = payload

    if payload_plain[:5] == b"%PDF-":
        raise PdfOnly("arXiv served a PDF for %s, not TeX source" % arxiv_id, pdf=payload_plain)

    try:
        with tarfile.open(fileobj=io.BytesIO(payload_plain)) as archive:
            extract_safely(archive, source_dir)
    except tarfile.ReadError:
        name = "paper.ps" if payload_plain[:4] == b"%!PS" else "main.tex"
        (source_dir / name).write_bytes(payload_plain)
    postscript = sorted(source_dir.rglob("*.ps"), key=postscript_order)
    if postscript and not any(source_dir.rglob("*.tex")):
        raise PdfOnly("arXiv holds %s as PostScript, not TeX source" % arxiv_id,
                      pdf=postscript_to_pdf(postscript, work_dir / "postscript.pdf"))
    return source_dir


def postscript_order(path: Path) -> tuple[int, int]:
    """The text first: the file of most pages (its "%%Pages: 13"), then the largest."""
    with path.open("rb") as handle:
        pages = re.search(rb"^%%Pages:\s*(\d+)", handle.read(4096), re.M)
    return -int(pages.group(1)) if pages else 0, -path.stat().st_size


def postscript_to_pdf(files: list[Path], target: Path) -> bytes:
    """A PostScript submission as one PDF, in `postscript_order`."""
    try:
        convert_figures.run_tool(["gs", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dQUIET",
                                  "-sDEVICE=pdfwrite", "-sOutputFile=%s" % target]
                                 + [str(path) for path in files])
    except convert_figures.ConversionError as error:
        raise NoSource("the PostScript could not be converted to PDF: %s" % error)
    return target.read_bytes()


def extract_safely(archive: tarfile.TarFile, destination: Path) -> None:
    root = destination.resolve()
    for member in archive.getmembers():
        if member.issym() or member.islnk():
            continue
        target = (root / member.name).resolve()
        if not str(target).startswith(str(root) + os.sep) and target != root:
            raise RuntimeError("archive member escapes the extraction root: %s" % member.name)
    archive.extractall(destination)


def find_main_tex(source_dir: Path) -> Path:
    candidates = sorted(source_dir.rglob("*.tex"))
    if not candidates:
        raise NoSource("no .tex file in the downloaded source")

    full = []
    for path in candidates:
        text = read_text(path)
        if "\\documentclass" in text and "\\begin{document}" in text:
            full.append(path)
    if not full:
        # \documentclass may live in an input file (preamble.tex) while main.tex
        # holds \begin{document}: that file is the root, not the largest one.
        full = [p for p in candidates if "\\begin{document}" in read_text(p)]
    if not full:
        full = [max(candidates, key=lambda path: path.stat().st_size)]
    if len(full) == 1:
        return full[0]

    # Prefer a file that no other file inputs.
    included = set()
    for path in candidates:
        for match in re.finditer(r"\\(?:input|include)\s*\{([^}]*)\}", read_text(path)):
            included.add(Path(match.group(1)).stem)
    not_included = [path for path in full if path.stem not in included]
    pool = not_included or full
    # A conference template ships beside the paper (example_paper.tex) and can
    # be the larger file. The .bbl that arXiv needs is named after the file it
    # compiled, so it names the paper.
    compiled = [path for path in pool if path.with_suffix(".bbl").exists()]
    return max(compiled or pool, key=lambda path: path.stat().st_size)


def read_text(path: Path) -> str:
    for encoding in ("utf-8", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except (UnicodeDecodeError, OSError):
            continue
    return ""


def inline_inputs(text: str, base_dir: Path, source_dir: Path, depth: int = 0) -> str:
    """Recursively replace \\input{f} / \\include{f} with the file's content."""
    if depth > 8:
        return text

    def resolve(name: str) -> Path | None:
        name = name.strip()
        for candidate in (base_dir / name, source_dir / name):
            for path in (candidate, candidate.with_suffix(".tex")):
                if path.is_file():
                    return path
        matches = list(source_dir.rglob(Path(name).name + ".tex"))
        return matches[0] if matches else None

    def replace(match: re.Match) -> str:
        path = resolve(match.group(1))
        if path is None:
            return ""
        return "\n" + inline_inputs(
            strip_comments(read_text(path)), path.parent, source_dir, depth + 1
        ) + "\n"

    return re.sub(r"\\(?:input|include)\s*\{([^}]*)\}", replace, text)


# ==========================================================================
# structure: split the body into sections
# ==========================================================================

# Commands this conversion reads itself. A paper is free to redefine any of
# them — `\let\Oldsection\section` followed by
# `\renewcommand{\section}[1]{\Oldsection{\bf #1}}` is a common way to make
# headings bold — and the definition says nothing about the structure of the
# paper. Expanded, it renames every heading to a command no scan knows, and the
# paper arrives as one chapter of undivided text. So the name keeps its LaTeX
# meaning, and the redefinition is dropped.
STRUCTURAL_COMMANDS = frozenset({
    "part", "chapter", "section", "subsection", "subsubsection",
    "paragraph", "subparagraph", "appendix", "abstract",
    "caption", "label", "ref", "cite", "bibitem",
    "includegraphics", "input", "include", "begin", "end",
})


def collect_macros(preamble: str) -> dict:
    """Collect \\newcommand / \\def shorthands from the preamble.

    Returns `name -> (arity, body)`.

    Physics preambles define many zero-argument shorthands (\\dcp, \\nue,
    \\numu). Left alone they leave holes in the text. Macros that take
    arguments matter just as much: a paper that wraps its figures in
    `\\def\\rys#1#2#3{\\begin{figure}...\\includegraphics{#1}...}` hides every
    figure behind the macro, so the figure scan finds no `figure` environment
    and the paper arrives with no figures at all.

    Only mandatory `{...}` arguments are handled. A macro with an optional
    argument (`\\newcommand{\\x}[2][default]{...}`) or with delimiter tokens in
    its `\\def` parameter text is skipped: expanding those needs a real TeX
    engine, and getting them wrong is worse than leaving them alone.

    A redefinition of a command this conversion reads is skipped too — see
    `STRUCTURAL_COMMANDS`.
    """
    macros = {}
    pattern = re.compile(r"\\(?:newcommand|renewcommand|providecommand)\*?\s*")
    cursor = 0
    while True:
        match = pattern.search(preamble, cursor)
        if not match:
            break
        index = match.end()
        name = ""
        if index < len(preamble) and preamble[index] == "{":
            end = match_brace(preamble, index)
            name = preamble[index + 1 : end - 1].strip()
            index = end
        else:
            name_match = re.match(r"\\([a-zA-Z]+)", preamble[index:])
            if name_match:
                name = "\\" + name_match.group(1)
                index += name_match.end()
        cursor = index
        if not name.startswith("\\"):
            continue
        after = skip_spaces(preamble, index)
        arity = 0
        if after < len(preamble) and preamble[after] == "[":
            closing = preamble.find("]", after)
            if closing < 0:
                continue
            digits = preamble[after + 1 : closing].strip()
            if not digits.isdigit():
                continue
            arity = int(digits)
            after = skip_spaces(preamble, closing + 1)
            if after < len(preamble) and preamble[after] == "[":
                continue  # optional argument with a default value
        if after >= len(preamble) or preamble[after] != "{":
            continue
        end = match_brace(preamble, after)
        cursor = end
        if name[1:] in STRUCTURAL_COMMANDS:
            continue
        macros[name[1:]] = (arity, preamble[after + 1 : end - 1])

    for match in re.finditer(r"\\def\s*\\([a-zA-Z]+)\s*((?:#\d)*)\s*\{", preamble):
        params = match.group(2)
        # "#1#2#3" is a plain parameter list. Anything else is a delimited
        # parameter text, which this expander cannot honour.
        if params and not re.fullmatch(r"(?:#\d)+", params):
            continue
        if match.group(1) in STRUCTURAL_COMMANDS:
            continue
        end = match_brace(preamble, match.end() - 1)
        macros.setdefault(
            match.group(1), (len(params) // 2, preamble[match.end() : end - 1])
        )
    return macros


DEFINITION_COMMAND = re.compile(
    r"\\(newcommand|renewcommand|providecommand|DeclareRobustCommand)\*?\s*"
    r"|\\def\s*(?=\\[a-zA-Z]+)"
    r"|\\let\s*\\[a-zA-Z]+\s*=?\s*(?:\\[a-zA-Z]+|.)"
)


def drop_definitions(text: str) -> str:
    """Take the macro definitions out of the text they sit in.

    LaTeX lets a definition stand anywhere, and a paper that writes its
    `\\newcommand` block after `\\begin{document}` puts it in the body. Left
    there, the block reaches the reader as prose, and a bare `\\section` inside
    a `\\let` line is read as a heading, which opens a chapter holding nothing
    but definitions.

    The definitions are read before this runs — see `collect_macros`. Only the
    text of them goes.

    Every step hands the text it keeps to `pieces` before it advances, so a
    group this cannot read costs the definition alone, never the prose that
    ran up to it. A paper that types its bibliography out in the TeX carries
    its natbib preamble — `\\providecommand\\@ifxundefined [1]{…}` and kin —
    after its last section, and a definition left unread there once took the
    whole body with it, leaving the reference list standing for the paper.
    """
    pieces = []
    cursor = 0
    while True:
        match = DEFINITION_COMMAND.search(text, cursor)
        if not match:
            break
        index = match.end()
        if match.group(1) or match.group(0).startswith("\\def"):
            # The name, as `{\x}` or as `\x`, then the argument count, then the
            # body. A group this cannot read is one to leave in place: a half
            # cut definition is worse than a whole one, and the text up to it
            # is the paper, so it goes to `pieces` either way.
            if index < len(text) and text[index] == "{":
                index = match_brace(text, index)
            else:
                # A name may carry `@`, the internal marker of a package
                # preamble under `\makeatletter`: `\\@secondoftwo` is a word,
                # not a one-character command.
                name = re.match(r"\\[a-zA-Z@]+|\\.", text[index:])
                if not name:
                    pieces.append(text[cursor : match.end()])
                    cursor = match.end()
                    continue
                index += name.end()
            index = skip_spaces(text, index)
            parameters = re.match(r"(?:#\d)*", text[index:])
            index += parameters.end() if parameters else 0
            while index < len(text) and text[index] == "[":
                closing = text.find("]", index)
                if closing < 0:
                    break
                index = skip_spaces(text, closing + 1)
            if index >= len(text) or text[index] != "{":
                pieces.append(text[cursor : match.end()])
                cursor = match.end()
                continue
            index = match_brace(text, index)
        pieces.append(text[cursor : match.start()])
        cursor = index
    pieces.append(text[cursor:])
    return "".join(pieces)


def substitute_parameters(body: str, args: list[str]) -> str:
    """Replace #1..#9 in a macro body with the arguments it was called with."""

    def replace(match: re.Match) -> str:
        position = int(match.group(1))
        return args[position - 1] if 1 <= position <= len(args) else match.group(0)

    return re.sub(r"(?<!\\)#(\d)", replace, body)


def expand_macros(text: str, macros: dict, passes: int = 4) -> str:
    if not macros:
        return text
    pattern = re.compile(r"\\([a-zA-Z]+)(?![a-zA-Z])")
    for _ in range(passes):
        pieces = []
        cursor = 0
        changed = False
        for match in pattern.finditer(text):
            if match.start() < cursor:
                continue  # inside an argument already consumed
            entry = macros.get(match.group(1))
            if entry is None:
                continue
            arity, body = entry
            index = match.end()
            args = []
            for _ in range(arity):
                index = skip_spaces(text, index)
                if index >= len(text):
                    break
                if text[index] == "{":
                    end = match_brace(text, index)
                    args.append(text[index + 1 : end - 1])
                    index = end
                    continue
                # TeX lets an undelimited argument be a single token, and
                # papers use it: "\n q" passes q to a one-argument \n. Without
                # this the macro is left unexpanded and reaches the reader.
                token = re.match(r"\\[a-zA-Z]+|\\.|[^\\]", text[index:])
                if not token:
                    break
                args.append(token.group(0))
                index += token.end()
            if len(args) != arity:
                continue  # called with too few arguments; leave it alone
            pieces.append(text[cursor : match.start()])
            pieces.append(substitute_parameters(body, args) if arity else body)
            cursor = index
            changed = True
        if not changed:
            break
        pieces.append(text[cursor:])
        text = "".join(pieces)
    return text


def apply_cite_tags(text: str, key_tags: dict[str, list[str]]) -> str:
    """Put reference tags in place of the paper's own LaTeX keys.

    `[cite: Lipari:2002at,Katori:2016yel]` becomes
    `[cite: lipari_2002_..., katori_2018_...]`, each tag naming a row of
    REFERENCES.md. One key can stand for several works, when the bibliography
    packed several into one \\bibitem, so it can expand to several tags.

    The marker is what is stored. `litdb render` turns it into the link a reader
    follows, once the store has the author and year to label it with — see
    `render.resolve_citations`.

    A key the bibliography never defined keeps its original text: there is
    nothing to point it at, and leaving it visible is how that stays known.
    """
    def replace(match: re.Match) -> str:
        tags = []
        for key in match.group(1).split(","):
            key = collapse_whitespace(key)
            if key:
                tags.extend(key_tags.get(key) or [key])
        if not tags:
            return match.group(0)
        return "[cite: %s]" % ", ".join(tags)

    return reference_store.CITE_TAG.sub(replace, text)


def drop_bibliography(body: str) -> str:
    """Take the reference list out of the document.

    A paper that types its bibliography out in the TeX leaves it after the last
    \\section, so left alone it lands in that chapter, and a chapter on cross
    sections ends in "F.A. Brieva and J.R. Rook, Nuclear Physics A291".
    references.py has already read it by the time this runs, and the entries
    live in the reference store where a citation can reach them.

    The list is found by what it holds, not by what it is called. LaTeX's own
    name for it is `thebibliography`, and revtex — which typesets most of the
    older literature — calls it `references`. A paper whose list is under any
    other name keeps it here, and then the reference list is what the chapters
    are made of.
    """
    spans = references.bibliography_spans(body)
    for start, end in reversed(spans):
        body = body[:start] + body[end:]
    # Only the environments are cut out, never everything after them. A paper
    # that puts its references before its appendices — and plenty do — would
    # otherwise lose every appendix along with them.
    return re.sub(r"\\bibliography\s*\{[^}]*\}", "", body)


def extract_body(text: str) -> str:
    found = find_environment(text, "document")
    return found[2] if found else text


def extract_abstract(text: str) -> str:
    found = find_environment(text, "abstract")
    if found:
        return clean_text(found[2], figures=None, chapter="abstract")[0].strip()
    match = re.search(r"\\abstract\s*\{", text)
    if match:
        end = match_brace(text, match.end() - 1)
        body = text[match.end() : end - 1]
        return clean_text(body, figures=None, chapter="abstract")[0].strip()
    return ""


def section_positions_texsoup(body: str) -> list[int] | None:
    """Offsets of top-level \\section commands, found by TexSoup."""
    try:
        from TexSoup import TexSoup
    except ImportError:
        return None
    try:
        soup = TexSoup(body, tolerance=1)
        positions = []
        for node in soup.find_all(["section", "section*"]):
            position = getattr(node, "position", None)
            if position is None:
                return None
            backslash = body.rfind("\\", 0, position + 1)
            positions.append(backslash if backslash >= 0 else position)
        return sorted(set(positions))
    except Exception:
        return None


def section_positions_regex(body: str) -> list[int]:
    return [match.start() for match in re.finditer(r"\\section\*?\s*(?:\[|\{)", body)]


def split_sections(body: str, positions: list[int]) -> list[tuple[str, str]]:
    """Return [(section title, raw section body)] in document order."""
    sections = []
    if not positions:
        return [("Full text", body)]

    lead = body[: positions[0]].strip()
    if len(lead) > 200:
        sections.append(("Front matter", body[: positions[0]]))

    for index, start in enumerate(positions):
        end = positions[index + 1] if index + 1 < len(positions) else len(body)
        chunk = body[start:end]
        after_star = len("\\section*") if chunk.startswith("\\section*") else len("\\section")
        cursor = read_optional(chunk, after_star)
        title, cursor = read_group(chunk, cursor)
        sections.append((clean_inline(title), chunk[cursor:]))
    return sections


# ==========================================================================
# TeX -> text
# ==========================================================================


class Placeholder:
    """Holds verbatim chunks (math, tables) out of harm's way while cleaning.

    The sentinel around a key is a private-use character, U+E000 and U+E001. A
    key that escapes the restore is then still readable text. A NUL byte in its
    place makes `grep` read the whole file as binary, which hides every line of
    it, including the lines that are correct.
    """

    KEY = "PH%d"

    def __init__(self) -> None:
        self.items: dict[str, str] = {}
        self.counter = 0

    def stash(self, payload: str) -> str:
        self.counter += 1
        key = self.KEY % self.counter
        self.items[key] = payload
        return key

    def restore(self, text: str) -> str:
        """Put every payload back, the innermost key last.

        A payload holds only the keys of the chunks stashed before it: the
        maths of a table's cells is stashed before the table itself. Reverse
        insertion order therefore restores the outer payload first, and the key
        it carries is then still waiting for its own turn. The loop covers a
        nesting deeper than one level.
        """
        for _ in range(RESTORE_PASSES):
            for key, payload in reversed(list(self.items.items())):
                text = text.replace(key, payload)
            if SENTINEL_OPEN not in text:
                break
        return text


def sanitise(text: str) -> str:
    """Drop every character that has no place in a Markdown file.

    This runs last, just before a write, and it is the guarantee. The sentinel
    decides only what a leaked placeholder key looks like; this decides that
    nothing below U+0020 other than a newline or a tab reaches the disk.
    """
    text = CONTROL_CHARACTERS.sub("", text)
    return text.replace(SENTINEL_OPEN, "").replace(SENTINEL_CLOSE, "")


# A line that opens one of these carries its own break: a heading, a list item,
# a table row, an HTML block, a quote, a maths delimiter, or a block the
# conversion already knew the structure of.
LINE_BREAK_PREFIXES = ("#", "-", "*", "|", "<", ">", "$$", "```", blocks.BLOCK_OPEN)


def reflow(text: str) -> str:
    """Join the lines of each paragraph with one space.

    TeX hard-wraps its prose at about 70 characters, and the break lands
    wherever the author's editor put it. A phrase that crosses such a break
    answers no search for that phrase, and a reader then concludes, wrongly,
    that the paper does not hold it. The renderer wraps the long line again, so
    the page reads as it did.

    A break stays where it carries meaning: inside a fenced block, inside a
    `$$ ... $$` block, and on a line that opens one of LINE_BREAK_PREFIXES.
    """
    out: list[str] = []
    paragraph: list[str] = []
    in_fence = False
    in_math = False

    def flush() -> None:
        if paragraph:
            out.append(" ".join(paragraph))
            paragraph.clear()

    for line in text.split("\n"):
        stripped = line.strip()
        if in_fence:
            out.append(line)
            in_fence = not stripped.startswith("```")
        elif in_math:
            out.append(line)
            in_math = stripped != "$$"
        elif stripped.startswith("```"):
            flush()
            out.append(line)
            in_fence = True
        elif stripped == "$$":
            flush()
            out.append(line)
            in_math = True
        elif not stripped:
            flush()
            out.append("")
        elif stripped.startswith(LINE_BREAK_PREFIXES):
            flush()
            out.append(line)
        else:
            paragraph.append(stripped)
    flush()
    return "\n".join(out)


def paragraph_anchors(chapter_blocks: list[dict]) -> list[dict]:
    """Give every prose paragraph of a chapter its own address, as `pN`.

    A heading anchor addresses a section, and a section runs for pages. `#p12`
    addresses the paragraph that carries the claim. The count starts at `p1` in
    every file, so this runs after a long chapter is split, and the anchor is no
    target of a `\\ref`, so it stays out of the label map.

    A paragraph shorter than `PARAGRAPH_ANCHOR_MIN_CHARS` gets none. A block
    that short is a stub or a fragment the conversion left standing, and an
    address on it costs more noise than it earns. One that already carries an
    anchor keeps it: a label the paper wrote names the block better than a count
    of paragraphs does.
    """
    number = 0
    for block in chapter_blocks:
        if block.get("kind") != "paragraph" or block.get("anchor"):
            continue
        if len(block.get("text") or "") < PARAGRAPH_ANCHOR_MIN_CHARS:
            continue
        number += 1
        block["anchor"] = "p%d" % number
    return chapter_blocks


def fallback_anchors(chapter_blocks: list[dict]) -> list[dict]:
    """Give an address to every block that still has none, as `bN`.

    A block with no anchor cannot be cited, cannot be opened, and cannot be
    reported by a search that lands on it — the answer would name the chapter
    and leave the reader to find the block inside it. An unnumbered display
    equation is often the most quotable thing in a section, and until this it
    was the one thing in the section with no address.

    This runs after `paragraph_anchors` and takes what that left: mathematics
    the paper did not number, a code listing, a table with no label, a marker,
    and a paragraph too short for its own `pN`. The count is per file, as `pN`
    is, and a block that already carries an anchor keeps it — so the anchors a
    paper's own labels and the paragraph count produced do not move, and a
    report written before this still resolves.
    """
    number = 0
    for block in chapter_blocks:
        if block.get("anchor"):
            continue
        number += 1
        block["anchor"] = "b%d" % number
    return chapter_blocks


def clean_inline(text: str) -> str:
    """Clean a short fragment such as a section title or a caption."""
    return collapse_whitespace(clean_text(text, figures=None, chapter="")[0])


# ==========================================================================
# cross-references: numbering, anchors and links
# ==========================================================================

REF_TAG = re.compile(r"\[ref:\s*([^\]]*)\]")
# Environments whose rows are numbered one by one, as LaTeX numbers them.
ROW_NUMBERED_ENVIRONMENTS = frozenset(
    {"align", "align*", "eqnarray", "eqnarray*", "gather", "gather*",
     "flalign", "flalign*"}
)
LABEL_COMMAND = re.compile(r"\\label\s*\{([^}]*)\}")
PANEL_LETTERS = "abcdefghijklmnopqrstuvwxyz"


def anchor_slug(label: str) -> str:
    """An HTML id for a LaTeX label: `fig:f2compare` becomes `fig-f2compare`.

    Named after the label rather than the number so that the anchor survives a
    re-fetch that renumbers, and so a reader can grep for it.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", label.strip().lower()).strip("-")
    return slug or "ref"


class Numbering:
    """Numbers the objects a paper cross-references, and anchors each one.

    LaTeX resolves `\\ref{eq:ckmt}` against a counter that lives in the
    `\\label` and nowhere else, so a conversion that drops the label leaves the
    reader with `[ref: eq:ckmt]` and nothing anywhere to match it against. This
    walks the paper in the same order LaTeX does, hands each equation, figure,
    table and section its number, and remembers which chapter it landed in.
    `place_labels` then says which chapter file each label landed in, and the
    renderer turns every marker into a link.

    The numbers are recomputed, not read off the paper, so a document that
    renumbers by hand can end up one out. The link still lands on the right
    object; only the printed number is a guess.
    """

    def __init__(self) -> None:
        self.counts = {"equation": 0, "figure": 0, "table": 0}
        self.labels: dict[str, dict] = {}
        self.taken: set[str] = set()
        self.chapter_title = ""
        self.chapter_index = 0

    def start_chapter(self, index: int, title: str) -> None:
        self.chapter_index = index
        self.chapter_title = title

    def next_number(self, kind: str) -> str:
        self.counts[kind] += 1
        return str(self.counts[kind])

    def register(self, label: str, kind: str, number: str) -> str:
        """Record a label and return the anchor id to write next to the object."""
        label = collapse_whitespace(label)
        if not label:
            return ""
        if label in self.labels:
            return self.labels[label]["anchor"]
        anchor = anchor_slug(label)
        if anchor in self.taken:
            suffix = 2
            while "%s-%d" % (anchor, suffix) in self.taken:
                suffix += 1
            anchor = "%s-%d" % (anchor, suffix)
        self.taken.add(anchor)
        self.labels[label] = {
            "kind": kind,
            "number": number,
            "anchor": anchor,
            "chapter": self.chapter_title,
            "file": "",
        }
        return anchor

    def reserve(self, anchor: str) -> str:
        """Take an anchor that no label names, and return the unique form of it.

        A heading the source never labelled is no target of a `\\ref`, so it
        gets no entry in `self.labels`. It still needs an address: a citation
        that can name a file alone leaves the reader searching the file.
        """
        if not anchor:
            return ""
        if anchor in self.taken:
            suffix = 2
            while "%s-%d" % (anchor, suffix) in self.taken:
                suffix += 1
            anchor = "%s-%d" % (anchor, suffix)
        self.taken.add(anchor)
        return anchor

    def point_at(self, label: str, kind: str, number: str, anchor: str) -> None:
        """Register a label against an anchor another label already owns.

        A multi-panel figure carries one label for the whole figure and one per
        panel; the prose cites the whole-figure label, which has no block of
        its own to sit next to.
        """
        label = collapse_whitespace(label)
        if not label or label in self.labels:
            return
        self.labels[label] = {
            "kind": kind,
            "number": number,
            "anchor": anchor,
            "chapter": self.chapter_title,
            "file": "",
        }


def anchor_tag(anchor: str) -> str:
    return '\n\n<a id="%s"></a>\n' % anchor if anchor else ""


def split_math_rows(body: str) -> list[str]:
    """Split a multi-row maths body at its top-level `\\\\` row breaks.

    A `\\\\` inside a nested environment — a matrix, a cases block — ends a row
    of that, not of the equation, so nesting is tracked.
    """
    rows = []
    depth = 0
    start = 0
    index = 0
    while index < len(body):
        if body.startswith("\\begin{", index):
            depth += 1
            index += 7
            continue
        if body.startswith("\\end{", index):
            depth -= 1
            index += 5
            continue
        if body.startswith("\\\\", index):
            if depth <= 0:
                rows.append(body[start:index])
                index += 2
                # \\[2mm] carries a spacing argument that belongs to the break.
                index = read_optional(body, index)
                start = index
                continue
            index += 2
            continue
        if body[index] == "\\":
            index += 2
            continue
        index += 1
    rows.append(body[start:])
    return rows


def number_display_math(
    name: str, body: str, numbering: Numbering | None
) -> tuple[list[str], str]:
    """Number a display-maths body. Returns (the numbers, the anchor lines).

    LaTeX counts equations as it meets them, so the counting has to happen here,
    in document order, and the answer is stored. Writing the numbers back into
    the maths does not: `\\tag{5}` and `\\qquad (5)` are two ways of printing the
    same number, and which one a chapter needs is decided by the renderer that
    has to parse it. A row-numbered environment yields one entry per row, empty
    where that row is unnumbered; anything else yields at most one.
    """
    if numbering is None:
        return [], ""

    starred = name.endswith("*")
    anchors = []

    def take(label: str, unnumbered: bool) -> str:
        """A number for this row, and the anchor for its label."""
        if unnumbered and not label:
            return ""
        number = numbering.next_number("equation")
        if label:
            anchors.append(numbering.register(label, "equation", number))
        return number

    if name in ROW_NUMBERED_ENVIRONMENTS:
        numbers = []
        for row in split_math_rows(body):
            label_match = LABEL_COMMAND.search(row)
            label = label_match.group(1) if label_match else ""
            silent = bool(re.search(r"\\(?:nonumber|notag)(?![a-zA-Z])", row))
            numbers.append(take(label, starred or silent))
    else:
        label_match = LABEL_COMMAND.search(body)
        label = label_match.group(1) if label_match else ""
        # `displaymath`, `\[...\]` and `$$...$$` are unnumbered in LaTeX, and
        # arrive here with an empty name.
        unnumbered = starred or name in ("", "displaymath", "split")
        numbers = [take(label, unnumbered)]

    anchor_lines = "".join(anchor_tag(anchor) for anchor in anchors if anchor)
    return [number for number in numbers], anchor_lines


def number_headings(text: str, numbering: Numbering | None) -> str:
    """Turn `\\subsection{T}\\label{L}` into a numbered, anchored heading.

    The label has to be consumed here: by the time the heading rules run it has
    been separated from the heading it names, and `DROP_WITH_ARGS` deletes it.
    """
    if numbering is None:
        return text

    levels = {"subsection": 2, "subsubsection": 3}
    counters = {2: 0, 3: 0}
    pattern = re.compile(r"\\(subsubsection|subsection)\*?\s*(?=[\[{])")
    out = []
    cursor = 0
    while True:
        match = pattern.search(text, cursor)
        if not match:
            out.append(text[cursor:])
            break
        index = read_optional(text, match.end())
        if index >= len(text) or text[index] != "{":
            out.append(text[cursor : match.end()])
            cursor = match.end()
            continue
        end = match_brace(text, index)
        title = clean_inline(text[index + 1 : end - 1])

        level = levels[match.group(1)]
        counters[level] += 1
        if level == 2:
            counters[3] = 0
            number = "%d.%d" % (numbering.chapter_index, counters[2])
        else:
            number = "%d.%d.%d" % (numbering.chapter_index, counters[2], counters[3])

        # A label directly after the heading names the section, not whatever
        # follows it.
        anchor = ""
        after = skip_spaces(text, end)
        label_match = LABEL_COMMAND.match(text, after)
        if label_match:
            anchor = numbering.register(label_match.group(1), "section", number)
            end = label_match.end()
        else:
            # Named after the title, never after the number: an author who adds
            # a section renumbers every section after it, and a re-ingest must
            # not move an anchor a report already cites.
            anchor = numbering.reserve("sec-" + anchor_slug(title))

        out.append(text[cursor : match.start()])
        out.append("%s\n\n%s %s %s\n\n" % (anchor_tag(anchor), "#" * level, number, title))
        cursor = end
    return "".join(out)


def chapter_stems_by_title(chapters: list[dict]) -> dict[str, str]:
    """The file each section title ended up in, first piece wins when it split."""
    by_title: dict[str, str] = {}
    for chapter in chapters:
        by_title.setdefault(chapter["title"].split(" — ")[0], chapter["stem"])
    return by_title


def place_labels(chapters: list[dict], numbering: Numbering) -> list[str]:
    """Say which chapter file holds each label. Returns the labels with none.

    A `[ref: label]` marker stays a marker in the store, because what a link to
    it looks like is decided when the collection is rendered. What cannot be
    decided then is which file the target landed in, since that depends on where
    a long chapter was cut — so it is settled here and stored with the label.

    A label whose anchor never made it out of the conversion, because the object
    it named was dropped, falls back to the first file of the chapter it was
    numbered in. That is where a reader starts looking.
    """
    in_file = {}
    for chapter in chapters:
        for found in re.finditer(r'<a id="([^"]*)"></a>', chapter["text"]):
            in_file.setdefault(found.group(1), chapter["stem"])
    by_title = chapter_stems_by_title(chapters)
    for entry in numbering.labels.values():
        entry["file"] = in_file.get(entry["anchor"]) or by_title.get(
            entry["chapter"], ""
        )

    known = set(numbering.labels)
    missing: set[str] = set()
    for chapter in chapters:
        for found in REF_TAG.finditer(chapter["text"]):
            label = collapse_whitespace(found.group(1))
            if label and label not in known:
                missing.add(label)
    return sorted(missing)


def apply_figure_targets(
    figure_records: list[dict], chapters: list[dict], numbering: Numbering
) -> None:
    """Give every figure record the anchor and the chapter file that hold it.

    Runs after `place_labels`, which resolves each label to the file its anchor
    was written into. That file is not always the first file of the chapter the
    figure was numbered in, because a long chapter is split into several files
    and a figure in its later half lands in a later piece.
    """
    by_title = chapter_stems_by_title(chapters)
    for record in figure_records:
        entry = numbering.labels.get(record.get("label", ""))
        record["anchor"] = entry["anchor"] if entry else ""
        record["chapter_stem"] = (entry["file"] if entry else "") or by_title.get(
            record.get("chapter", ""), ""
        )


def sanitize_math(body: str) -> str:
    """Rewrite valid LaTeX that KaTeX cannot parse.

    KaTeX renders a subset of LaTeX, and one unknown control sequence fails the
    whole equation with "Undefined control sequence". These are the constructs
    the papers here actually use that it rejects.
    """
    body = MATH_NOISE.sub("", body)
    for pattern, replacement in MATH_REWRITES:
        body = pattern.sub(replacement, body)
    # \pmatrix{a & b} is plain TeX; KaTeX only knows the pmatrix environment.
    while True:
        found = re.search(r"\\(p|b|v|V|B)?matrix\s*\{", body)
        if not found:
            break
        end = match_brace(body, found.end() - 1)
        name = "%smatrix" % (found.group(1) or "")
        body = (
            body[: found.start()]
            + "\\begin{%s}%s\\end{%s}" % (name, body[found.end() : end - 1], name)
            + body[end:]
        )
    return body


def find_first_environment(
    text: str, names, start: int = 0
) -> tuple[str, int, int, str] | None:
    """The environment among `names` that begins first. Returns (name, ...).

    Figures, tables and equations are numbered as they are met, so they have to
    be met in the order the paper writes them — not one environment name after
    another, which would number every `figure*` before every `figure`.
    """
    best = None
    for name in names:
        found = find_environment(text, name, start)
        if found and (best is None or found[0] < best[1]):
            best = (name,) + found
    return best


def figure_block(
    file_name: str, caption: str, number: str = "", anchor: str = ""
) -> str:
    """A figure, as a stored block with the anchor that names it above.

    The file name here is the one the TeX gave; `copy_figures` settles what it
    is actually called once the conversion to PNG has run.
    """
    return anchor_tag(anchor) + blocks.sentinel(
        {
            "kind": "figure",
            "file": file_name,
            "caption": collapse_whitespace(caption),
            "number": number,
        }
    )


def clean_text(
    raw: str, figures: list | None, chapter: str, numbering: Numbering | None = None
) -> tuple[str, list[dict]]:
    """Convert a raw TeX fragment to readable text.

    Math is kept as TeX. Figures become a one-line marker and, when `figures`
    is a list, are appended to it as records.

    With a `Numbering`, every equation, figure, table and heading is numbered
    and anchored so that the paper's own cross-references can be linked back to
    it later. Without one — a caption, a title, the abstract — nothing is
    numbered, since those fragments are converted out of document order.
    """
    found_figures: list[dict] = []
    text = strip_comments(raw)
    holder = Placeholder()

    # A `\label` at the head of a section body names the section: the title
    # was consumed with the `\section` that split_sections cut at.
    chapter_anchor = ""
    if numbering is not None:
        opening = LABEL_COMMAND.match(text.lstrip())
        if opening:
            chapter_anchor = numbering.register(
                opening.group(1), "section", str(numbering.chapter_index)
            )
        else:
            chapter_anchor = numbering.reserve(
                "sec-" + anchor_slug(numbering.chapter_title)
            )

    # --- verbatim-ish environments, kept as fenced blocks -----------------
    for name in VERBATIM_ENVIRONMENTS:
        while True:
            found = find_environment(text, name)
            if not found:
                break
            start, end, body = found
            block = "\n\n```\n%s\n```\n\n" % body.strip("\n")
            text = text[:start] + holder.stash(block) + text[end:]

    # --- figures ----------------------------------------------------------
    while True:
        found = find_first_environment(text, FIGURE_ENVIRONMENTS)
        if not found:
            break
        _, start, end, body = found
        records = parse_figure(body, chapter)
        found_figures.extend(records)
        if records:
            number = numbering.next_number("figure") if numbering else ""
            marker = ""
            for index, record in enumerate(records):
                panel = number
                if number and len(records) > 1:
                    panel += PANEL_LETTERS[index % len(PANEL_LETTERS)]
                record["number"] = panel
                anchor = (
                    numbering.register(record["label"], "figure", panel)
                    if numbering else ""
                )
                if numbering and index == 0:
                    # The prose cites the figure as a whole; its label sits on
                    # the environment, not on any one panel.
                    whole = LABEL_COMMAND.search(body)
                    if whole:
                        numbering.point_at(
                            whole.group(1), "figure", number, anchor
                        )
                marker += figure_block(
                    record["file_hint"], record["caption"], panel, anchor
                )
        else:
            marker = "\n\n[FIGURE: unresolved]\n\n"
        text = text[:start] + holder.stash(marker) + text[end:]

    # --- tables, kept verbatim -------------------------------------------
    while True:
        found = find_first_environment(text, TABLE_ENVIRONMENTS)
        if not found:
            break
        _, start, end, body = found
        caption = extract_caption(body)
        anchor = ""
        number = ""
        if numbering:
            number = numbering.next_number("table")
            label = LABEL_COMMAND.search(body)
            if label:
                anchor = numbering.register(label.group(1), "table", number)
        block = anchor_tag(anchor) + blocks.sentinel(
            {
                "kind": "table",
                "tex": body.strip("\n"),
                "caption": caption,
                "number": number,
            }
        )
        text = text[:start] + holder.stash(block) + text[end:]

    # --- display math -----------------------------------------------------
    # The body is stored as the paper wrote it. Which environment a renderer can
    # accept, and how it prints a number, is a fact about that renderer.
    while True:
        found = find_first_environment(text, MATH_ENVIRONMENTS)
        if not found:
            break
        name, start, end, body = found
        numbers, anchors = number_display_math(name, body, numbering)
        text = (
            text[:start]
            + holder.stash(
                anchors
                + blocks.sentinel({"kind": "math", "env": name, "tex": body,
                                   "numbers": numbers})
            )
            + text[end:]
        )

    def bare_display(body: str) -> str:
        numbers, anchors = number_display_math("", body, numbering)
        return holder.stash(
            anchors
            + blocks.sentinel({"kind": "math", "env": "", "tex": body,
                               "numbers": numbers})
        )

    text = re.sub(
        r"\\\[(.+?)\\\]", lambda m: bare_display(m.group(1)), text, flags=re.DOTALL
    )
    text = re.sub(
        r"\$\$(.+?)\$\$", lambda m: bare_display(m.group(1)), text, flags=re.DOTALL
    )

    # --- inline math ------------------------------------------------------
    # Stashed so the command passes below leave it alone, and kept as the paper
    # wrote it: what a renderer has to rewrite is the renderer's own business.
    text = re.sub(
        r"(?<!\\)\$(.+?)(?<!\\)\$",
        lambda m: holder.stash("$%s$" % m.group(1)),
        text,
        flags=re.DOTALL,
    )
    text = re.sub(
        r"\\\((.+?)\\\)",
        lambda m: holder.stash("$%s$" % m.group(1).strip()),
        text,
        flags=re.DOTALL,
    )

    # --- headings ---------------------------------------------------------
    # Numbered first, which also takes the \label naming each heading; what is
    # left over is a heading no cross-reference points at.
    text = number_headings(text, numbering)
    text = replace_command_arg(text, "subsubsection", lambda arg: "\n\n### %s\n\n" % clean_inline(arg))
    text = replace_command_arg(text, "subsection", lambda arg: "\n\n## %s\n\n" % clean_inline(arg))
    text = replace_command_arg(text, "paragraph", lambda arg: "\n\n**%s** " % clean_inline(arg))
    text = replace_command_arg(text, "section", lambda arg: "\n\n## %s\n\n" % clean_inline(arg))

    # --- colour, which carries no meaning here ----------------------------
    text = re.sub(r"\\textcolor\s*\{[^}]*\}\s*", "", text)

    # --- references -------------------------------------------------------
    # Stashed, because a key is not prose: the character pass below would turn
    # the `&` of `ororbia&mali2019` into a space, and then no tag matches it.
    text = re.sub(
        r"\\(?:cite|citep|citet|citealp|citeauthor|citeyear|onlinecite)\s*(?:\[[^\]]*\])*\s*\{([^}]*)\}",
        lambda m: holder.stash("[cite: %s]" % collapse_whitespace(m.group(1))),
        text,
    )
    text = re.sub(
        r"\\(?:ref|eqref|autoref|cref|Cref|pageref|figref|tabref)\s*\{([^}]*)\}",
        lambda m: holder.stash("[ref: %s]" % collapse_whitespace(m.group(1))),
        text,
    )
    text = re.sub(
        r"\\(?:href|url)\s*(?:\{([^}]*)\})?\s*\{([^}]*)\}",
        lambda m: m.group(1) or m.group(2),
        text,
    )
    text = replace_command_arg(text, "footnote", lambda arg: " (footnote: %s)" % clean_inline(arg))

    # --- lists ------------------------------------------------------------
    text = re.sub(r"\\begin\{(itemize|enumerate|description)\}", "\n", text)
    text = re.sub(r"\\end\{(itemize|enumerate|description)\}", "\n", text)
    text = re.sub(r"\\item\s*(\[[^\]]*\])?\s*", "\n- ", text)

    # --- leftover commands -------------------------------------------------
    for name in DROP_WITH_ARGS:
        text = replace_command_arg(text, name, lambda arg: "")
    for _ in range(3):
        for name in UNWRAP:
            text = replace_command_arg(text, name, lambda arg: arg)
    text = re.sub(r"\\begin\{[^}]*\}(\s*\{[^}]*\})*(\s*\[[^\]]*\])*", "\n", text)
    text = re.sub(r"\\end\{[^}]*\}", "\n", text)
    for name in DROP_BARE:
        text = re.sub(r"\\%s\b\s?" % re.escape(name), "", text)
    # Any command still standing: keep its argument's text, drop the name.
    text = re.sub(r"\\[a-zA-Z]+\*?\s*\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\\[a-zA-Z]+\*?\s*", "", text)

    # --- characters --------------------------------------------------------
    text = text.replace("~", " ")
    # A bare & separates columns; an escaped one is the character.
    text = re.sub(r"(?<!\\)&", " ", text)
    text = re.sub(r"\\([%&_#$])", r"\1", text)
    text = text.replace("``", '"').replace("''", '"')
    text = text.replace("\\\\", "\n")
    text = re.sub(r"[{}]", "", text)

    text = holder.restore(text)

    # --- whitespace --------------------------------------------------------
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    # Last, and after the blank lines have settled: a paragraph is one line,
    # and reflow needs the blank line that ends one to be a blank line.
    text = reflow(text)

    if chapter_anchor:
        text = anchor_tag(chapter_anchor).lstrip("\n") + "\n" + text.lstrip("\n")

    if figures is not None:
        figures.extend(found_figures)
    return text.strip() + "\n", found_figures


def replace_command_arg(text: str, name: str, build) -> str:
    """Replace every `\\name[opt]{arg}` using build(arg)."""
    pattern = re.compile(r"\\%s\*?\s*(?=[\[{])" % re.escape(name))
    out = []
    cursor = 0
    while True:
        match = pattern.search(text, cursor)
        if not match:
            out.append(text[cursor:])
            break
        index = read_optional(text, match.end())
        if index >= len(text) or text[index] != "{":
            out.append(text[cursor : match.end()])
            cursor = match.end()
            continue
        end = match_brace(text, index)
        argument = text[index + 1 : end - 1]
        out.append(text[cursor : match.start()])
        out.append(build(argument))
        cursor = end
    return "".join(out)


def extract_caption(body: str) -> str:
    match = re.search(r"\\caption\*?\s*(?=[\[{])", body)
    if not match:
        return ""
    index = read_optional(body, match.end())
    if index >= len(body) or body[index] != "{":
        return ""
    end = match_brace(body, index)
    return clean_inline(body[index + 1 : end - 1])


def parse_figure(body: str, chapter: str) -> list[dict]:
    """Pull one record per included graphic out of a figure environment."""
    records = []
    label = ""
    match = re.search(r"\\label\s*\{([^}]*)\}", body)
    if match:
        label = collapse_whitespace(match.group(1))
    caption = extract_caption(body)

    # Subfigures each carry their own graphic, label and caption.
    sub_bodies = []
    for name in ("subfigure", "subfloat", "minipage"):
        cursor = 0
        while True:
            found = find_environment(body, name, cursor)
            if not found:
                break
            sub_bodies.append(found[2])
            cursor = found[1]

    graphics = [
        collapse_whitespace(match.group(1))
        for match in re.finditer(GRAPHIC_COMMAND, body)
    ]
    # \psfig and \epsfig name the file in a key=value list instead.
    graphics.extend(
        collapse_whitespace(match.group(1))
        for match in re.finditer(GRAPHIC_KEYVALUE, body)
    )
    if not graphics:
        return []

    letters = "abcdefghijklmnopqrstuvwxyz"
    for index, graphic in enumerate(graphics):
        sub_caption = ""
        sub_label = ""
        if len(graphics) > 1 and index < len(sub_bodies):
            sub_caption = extract_caption(sub_bodies[index])
            sub_match = re.search(r"\\label\s*\{([^}]*)\}", sub_bodies[index])
            if sub_match:
                sub_label = collapse_whitespace(sub_match.group(1))
        records.append(
            {
                "source": graphic,
                "file_hint": Path(graphic).name,
                "label": sub_label or (
                    label + letters[index] if label and len(graphics) > 1 else label
                ),
                "caption": " ".join(part for part in (caption, sub_caption) if part),
                "chapter": chapter,
            }
        )
    return records


# ==========================================================================
# writing the paper directory
# ==========================================================================


def split_long_chapter(text: str, limit: int) -> list[tuple[str, str]]:
    """Cut a chapter at its '## ' headings when it is too long to read at once."""
    if len(text.encode("utf-8")) <= limit:
        return []
    parts = re.split(r"\n(?=## )", text)
    if len(parts) < 2:
        return []
    # A heading may be preceded by the anchor its own label owns. The cut falls
    # between the two, so the anchor moves to the piece it names.
    trailing_anchor = re.compile(r'\n\s*(<a id="[^"]*"></a>)\s*\Z')
    for index in range(len(parts) - 1):
        moved = trailing_anchor.search(parts[index])
        if moved:
            parts[index] = parts[index][: moved.start()]
            parts[index + 1] = moved.group(1) + "\n" + parts[index + 1]

    pieces = []
    for part in parts:
        part = part.strip()
        anchor = ""
        anchor_match = re.match(r'<a id="[^"]*"></a>\s*\n', part)
        if anchor_match:
            anchor = anchor_match.group(0).strip()
            part = part[anchor_match.end() :].lstrip("\n")
        heading = part.split("\n", 1)[0]
        if heading.startswith("## "):
            # The heading number belongs to the chapter it came from; the piece
            # is named after the words alone.
            title = re.sub(r"\A\d+(?:\.\d+)*\s+", "", heading[3:].strip())
            part = part[len(heading) :].lstrip("\n")
            if anchor:
                part = anchor + "\n\n" + part
        else:
            title = "opening"
            # Drop the chapter heading; the caller writes its own.
            part = re.sub(r"\A# [^\n]*\n*", "", part)
        part = part.strip()
        if not part:
            continue  # a heading with nothing under it
        pieces.append((title, part + "\n"))
    return pieces


def copy_figures(
    records: list[dict], source_dir: Path, figures_dir: Path, warnings: list[str]
) -> tuple[list[dict], dict[str, str]]:
    """Stage the originals, then convert each one to a cropped PNG.

    The paper's own files land in `figures_raw/` and the PNGs in `figures/`.
    Returns the records with their final file names, and the map from original
    name to PNG name so the chapter text can be pointed at the right file.
    """
    raw_dir = figures_dir.parent / convert_figures.RAW_DIR_NAME
    staged = []
    for record in records:
        path = resolve_figure(record["source"], source_dir)
        if path is None:
            warnings.append("figure source not found: %s" % record["source"])
            record = dict(record)
            record["file"] = ""
            staged.append(record)
            continue
        raw_dir.mkdir(parents=True, exist_ok=True)
        target = raw_dir / path.name
        if not target.exists():
            shutil.copyfile(path, target)
        record = dict(record)
        record["file"] = target.name
        staged.append(record)

    figures_dir.mkdir(parents=True, exist_ok=True)
    renames = convert_figures.convert_directory(figures_dir, warnings)

    resolved = []
    for record in staged:
        record = dict(record)
        if record["file"]:
            record["file"] = renames.get(record["file"], record["file"])
        resolved.append(record)
    return resolved, renames


def resolve_figure(reference: str, source_dir: Path) -> Path | None:
    reference = reference.strip().strip('"')
    direct = source_dir / reference
    if direct.is_file():
        return direct
    for extension in FIGURE_EXTENSIONS:
        candidate = source_dir / (reference + extension)
        if candidate.is_file():
            return candidate
    stem = Path(reference).name
    for candidate in source_dir.rglob("*"):
        if not candidate.is_file():
            continue
        if candidate.name == stem or candidate.stem == stem:
            if candidate.suffix.lower() in FIGURE_EXTENSIONS:
                return candidate
    return None


def arxiv_only_publication(metadata: dict) -> dict:
    """What arXiv alone knows about the publication, which is usually nothing."""
    journal_ref = collapse_whitespace(metadata.get("journal_ref", ""))
    return {
        "source": "arxiv" if journal_ref else "none",
        "journal": journal_ref,
        "published_year": None,
        "doi": collapse_whitespace(metadata.get("doi", "")),
        "errata": [],
        "inspire_url": "",
    }


def resolve_publication(arxiv_id: str, metadata: dict, warnings: list[str]) -> dict:
    """Ask INSPIRE where the paper was published, and fall back to arXiv.

    arXiv's own `journal_ref` is written by the authors and is usually empty,
    so INSPIRE decides when it holds the paper. A lookup that fails is a
    warning, never an error: the TeX source is what the ingest is for.
    """
    record = inspire_lookup.lookup_by_arxiv(arxiv_id)
    if not record["found"] and metadata.get("doi"):
        record = inspire_lookup.lookup_by_doi(metadata["doi"])

    if record["found"] and record["journal"]:
        source, journal = "inspire", record["journal"]
    else:
        fallback = arxiv_only_publication(metadata)
        source, journal = fallback["source"], fallback["journal"]

    if not record["found"]:
        warnings.append(
            "INSPIRE-HEP gave no record for this paper (%s), so the journal and "
            "the year of publication come from arXiv alone" % record.get("reason", "")
        )
    elif not record["journal"]:
        warnings.append(
            "INSPIRE-HEP holds this paper but reports no journal publication; "
            "treat it as a preprint unless you find otherwise"
        )

    return {
        "source": source,
        "journal": journal,
        "published_year": record["published_year"],
        "doi": record["doi"] or collapse_whitespace(metadata.get("doi", "")),
        "errata": record["errata"],
        "inspire_url": record.get("inspire_url", ""),
    }


def fetch_metadata_by_id(arxiv_id: str) -> dict:
    """The arXiv record of one paper: its title, its authors and its date.

    It raises rather than answering with an empty record. The title, the authors
    and the submission year are what the slug, the index and the collection row
    are built from. A lookup that failed and answered `{}` used to put a paper
    on disk under `anon_nd`, with no title and no author, and the ingest still
    reported success. A paper whose identity nothing established must not enter
    the collection quietly.

    `read_feed` sends the request, so it retries and it waits at the gate.
    """
    try:
        feed = read_feed({"id_list": arxiv_id, "max_results": 1})
    except (RuntimeError, urllib.error.URLError, TimeoutError) as error:
        raise MetadataUnavailable(
            "arXiv did not answer for %s (%s), so the title, the authors and "
            "the year of the paper are unknown" % (arxiv_id, error)
        )

    try:
        entries = parse_entries(feed)
    except ET.ParseError as error:
        raise MetadataUnavailable("arXiv sent no readable record for %s (%s)"
                                  % (arxiv_id, error))
    if not entries:
        raise NoSource("arXiv holds no record for %s; check the identifier"
                       % arxiv_id)
    return entries[0]


# ==========================================================================
# main
# ==========================================================================


def build_parser() -> argparse.ArgumentParser:
    parser = cli.parser(__doc__)
    parser.add_argument("arxiv_id", help="arXiv identifier, for example 1706.03621")
    parser.add_argument("--slug", required=True, help="directory name under the literature root")
    cli.add_root_argument(parser)
    parser.add_argument("--max-chapter-bytes", type=int, default=DEFAULT_MAX_CHAPTER_BYTES)
    parser.add_argument("--force", action="store_true", help="overwrite an existing paper directory")
    parser.add_argument(
        "--no-inspire",
        action="store_true",
        help="skip the INSPIRE-HEP lookup; take the journal from arXiv alone",
    )
    parser.add_argument(
        "--no-references",
        action="store_true",
        help="skip the bibliography; citations keep the paper's own LaTeX keys",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the manifest, write nothing")
    parser.add_argument("--keep-source", type=Path, help="keep the extracted TeX source here")
    return parser


ANCHOR_TAG = re.compile(r'<a id="[^"]*"></a>')
HEADING_LINE = re.compile(r"^#+ .*$", re.MULTILINE)


def chapter_has_text(chapter: dict) -> bool:
    """Whether a chapter holds any of the paper under its headings.

    Headings and anchors do not count. A conversion that found the structure of
    a document and none of its words produces exactly those, and reporting that
    as a chapter would put an empty file into the collection.
    """
    body = HEADING_LINE.sub("", chapter.get("text", ""))
    return bool(ANCHOR_TAG.sub("", body).strip())


def convert(args) -> dict:
    """Fetch one paper and write its chapters. Returns the manifest.

    `args` is what `build_parser()` produces, or anything carrying the same
    attributes: `add_paper.py` calls this rather than the command line, so the
    manifest comes back as an object instead of as text on stdout.

    It raises `NoSource` when arXiv has no TeX for the paper, and
    `ParserFailure` when the source yields no chapter. Both are facts about the
    paper, and the driver reports each as its own exception code.
    """
    warnings: list[str] = []

    work_dir = Path(tempfile.mkdtemp(prefix="arxiv_fetch_"))
    try:
        metadata = fetch_metadata_by_id(args.arxiv_id)
        if args.no_inspire:
            publication = arxiv_only_publication(metadata)
        else:
            try:
                publication = resolve_publication(args.arxiv_id, metadata, warnings)
            except Exception as error:  # the TeX matters more than the journal
                publication = arxiv_only_publication(metadata)
                warnings.append("the INSPIRE-HEP lookup failed (%s)" % error)
        # The version the metadata names, downloaded by its name: the source
        # then matches the metadata, `paper.json` records which version was
        # read, and a conversion run again later reads the same text even
        # after arXiv has posted a newer one.
        version = metadata.get("version") or ""
        # No courtesy delay here: the gate paces every arXiv request, and this
        # one waits behind the metadata request above by itself.
        try:
            source_dir = download_source(
                split_id(args.arxiv_id)[0] + version if version else args.arxiv_id, work_dir)
        except PdfOnly as error:
            from lit import pdf_ingest, pdf_mineru  # pdf_ingest imports this module

            if not pdf_mineru.available():
                raise NoSource("%s. Install the [pdf] extra (MinerU) to convert the PDF."
                               % error.reason)
            return pdf_ingest.convert(args, metadata, publication, error.pdf, warnings, work_dir)

        main_tex = find_main_tex(source_dir)
        raw = inline_inputs(strip_comments(read_text(main_tex)), main_tex.parent, source_dir)
        # The whole file, and not the preamble alone: LaTeX lets a definition
        # sit after \begin{document}, and papers use that. A paper that defines
        # \beq there arrives with every display equation left in the prose,
        # stripped down to the letters of its symbols.
        macros = collect_macros(raw)
        body = expand_macros(drop_definitions(extract_body(raw)), macros)

        # The bibliography is read before the body is cut down to its sections,
        # since a paper that types its references out sits them after the last
        # \section and they would otherwise be split into that chapter.
        cited: list[dict] = []
        key_tags: dict[str, list[str]] = {}
        if not args.no_references:
            try:
                # The store is the collection's even when the paper is written
                # to a scratch root: its tags are what a new tag must not reuse.
                store_root = getattr(args, "store_root", None) or args.literature_root
                cited, key_tags = references.collect(
                    source_dir, body, args.arxiv_id, store_root, warnings
                )
            except Exception as error:  # the paper matters more than its bibliography
                warnings.append(
                    "the bibliography could not be resolved (%s); citations keep "
                    "their original keys" % error
                )
        body = drop_bibliography(body)

        # A \bibitem that survived the removal sits outside every environment
        # the search could see, which means the document was not read as a
        # document. Stored, its reference list passes for the paper's text;
        # refused, it is one paper that wants a conversion by hand.
        if re.search(r"\\bibitem\b", body):
            raise ParserFailure(
                "the reference list of %s survived the removal of the "
                "bibliography, so the body was not read as written; it needs a "
                "conversion by hand, or none" % args.arxiv_id,
                main_tex=str(main_tex.relative_to(source_dir)),
                sections_found=0,
            )

        positions = section_positions_texsoup(body)
        parser_used = "texsoup"
        if positions is None:
            positions = section_positions_regex(body)
            parser_used = "fallback"
            warnings.append(
                "TexSoup could not parse this source; sections were found by regex, "
                "so the chapter split may be less exact"
            )
        elif not positions:
            positions = section_positions_regex(body)
            if positions:
                parser_used = "fallback"

        abstract = extract_abstract(expand_macros(raw, macros))
        sections = split_sections(body, positions)

        chapters = []
        figure_records: list[dict] = []
        numbering = Numbering()
        for index, (title, section_body) in enumerate(sections, start=1):
            numbering.start_chapter(index, title)
            text, section_figures = clean_text(
                section_body, figure_records, title, numbering
            )
            if not text.strip():
                continue
            heading = "# %d. %s\n\n" % (index, title)
            content = heading + text
            subsections = [
                re.sub(r"\A\d+(?:\.\d+)*\s+", "", found)
                for found in re.findall(r"^## (.+)$", content, flags=re.MULTILINE)
            ]
            pieces = split_long_chapter(content, args.max_chapter_bytes)
            if pieces:
                for piece_index, (piece_title, piece_text) in enumerate(pieces, start=1):
                    chapters.append(
                        {
                            "stem": "%02d-%02d_%s"
                            % (index, piece_index,
                               slugify(piece_title, whole_words=True)),
                            "number": "%d.%d" % (index, piece_index),
                            "title": "%s — %s" % (title, piece_title),
                            "subsections": re.findall(
                                r"^### (.+)$", piece_text, flags=re.MULTILINE
                            ),
                            "text": "# %d.%d %s — %s\n\n%s"
                            % (index, piece_index, title, piece_title, piece_text),
                        }
                    )
            else:
                chapters.append(
                    {
                        "stem": "%02d_%s" % (index, slugify(title, whole_words=True)),
                        "number": str(index),
                        "title": title,
                        "subsections": subsections,
                        "text": content,
                    }
                )
            for record in section_figures:
                record["chapter"] = title

        # A chapter that is only its own heading holds none of the paper. A
        # source that yields nothing else converted to nothing, whatever the
        # section split found.
        if not any(chapter_has_text(chapter) for chapter in chapters):
            raise ParserFailure(
                "the source of %s produced no chapter holding text; it needs a "
                "conversion by hand, or none" % args.arxiv_id,
                main_tex=str(main_tex.relative_to(source_dir)),
                sections_found=len(sections),
            )

        if key_tags:
            for chapter in chapters:
                chapter["text"] = apply_cite_tags(chapter["text"], key_tags)
            for record in figure_records:
                record["caption"] = apply_cite_tags(record.get("caption", ""), key_tags)

        # The chapters are settled, so a cross-reference now knows which file
        # its target ended up in.
        unresolved_refs = place_labels(chapters, numbering)
        if unresolved_refs:
            warnings.append(
                "%d cross-reference label(s) had no target in the source and keep "
                "their [ref: ...] marker: %s"
                % (len(unresolved_refs), ", ".join(unresolved_refs[:10]))
            )
        residue = {
            chapter["stem"]: len(RESIDUE.findall(chapter["text"]))
            for chapter in chapters
            if RESIDUE.search(chapter["text"])
        }
        if residue:
            warnings.append(
                "%d placeholder residue match(es) in %d chapter(s), where the "
                "text now reads PH<number> instead of what the paper wrote: %s"
                % (sum(residue.values()), len(residue),
                   ", ".join(sorted(residue)[:10]))
            )
        apply_figure_targets(figure_records, chapters, numbering)

        if args.dry_run:
            return build_manifest(
                args, metadata, publication, cited, abstract, parser_used, chapters,
                [dict(record, file=record["file_hint"]) for record in figure_records],
                warnings, main_tex, source_dir, numbering, unresolved_refs)

        paper_dir = args.literature_root / args.slug
        if paper_dir.exists():
            shutil.rmtree(paper_dir)
        (paper_dir / blocks.TEXT_DIR).mkdir(parents=True)

        resolved, renames = copy_figures(
            figure_records, source_dir, paper_dir / "figures", warnings
        )
        changed = {old: new for old, new in renames.items() if old != new}
        # A figure block names the file as the TeX did, which may carry no
        # extension at all (\includegraphics{fig1} against fig1.eps on disk).
        for record in resolved:
            hint, final = record.get("file_hint"), record.get("file")
            if hint and final and hint != final:
                changed[hint] = final

        for chapter in chapters:
            # sanitise answers for what reaches disk; the block split and the
            # paragraph numbers both count the file that holds them, so they run
            # after a long chapter has been cut into its pieces.
            chapter_blocks = fallback_anchors(
                paragraph_anchors(blocks.parse(sanitise(chapter["text"])))
            )
            for block in chapter_blocks:
                if block.get("kind") == "figure":
                    block["file"] = changed.get(block.get("file", ""), block.get("file", ""))
            path = blocks.write(
                paper_dir / blocks.TEXT_DIR / (chapter["stem"] + blocks.SUFFIX),
                chapter_blocks,
            )
            chapter["bytes"] = path.stat().st_size
            chapter["blocks"] = len(chapter_blocks)
            chapter["words"] = sum(
                len(blocks.words(block).split()) for block in chapter_blocks
            )
            chapter["anchors"] = blocks.anchors(chapter_blocks)

        if args.keep_source:
            shutil.copytree(source_dir, args.keep_source, dirs_exist_ok=True)

        for chapter in chapters:
            chapter.pop("text", None)

        # `paper.json` is written by the caller, not here. The slug is derived
        # from the metadata this conversion just brought, so a driver converts
        # into a scratch directory and moves the paper to its name afterwards —
        # a record written now would name the scratch directory it sat in.
        return build_manifest(
            args, metadata, publication, cited, abstract, parser_used, chapters, resolved,
            warnings, main_tex, source_dir, numbering, unresolved_refs)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main() -> int:
    args = cli.parse(build_parser())
    rate_gate.use_root(args.literature_root)

    paper_dir = args.literature_root / args.slug
    if paper_dir.exists() and not args.force and not args.dry_run:
        fail("%s already exists; pass --force to replace it" % paper_dir)
        return 1

    try:
        manifest = convert(args)
    except (NoSource, ParserFailure, MetadataUnavailable) as error:
        fail(str(error))
        return 1

    cli.emit(manifest)
    return 0


def build_manifest(
    args, metadata, publication, cited, abstract, parser_used, chapters, figures, warnings,
    main_tex, source_dir, numbering=None, unresolved_refs=None
) -> dict:
    for chapter in chapters:
        chapter.pop("text", None)
    return {
        "arxiv_id": args.arxiv_id,
        # The version whose source was converted, `v3`; empty for a paper
        # ingested before this was recorded.
        "arxiv_version": metadata.get("version") or "",
        "slug": args.slug,
        "paper_dir": str(args.literature_root / args.slug),
        "title": metadata.get("title", ""),
        "authors": metadata.get("authors", []),
        "year": metadata.get("year"),
        # The arXiv submission year, which the slug and the index order use.
        # `publication.published_year` is the year the journal carried it.
        "submitted_year": metadata.get("year"),
        "abs_url": metadata.get("abs_url", "https://arxiv.org/abs/%s" % args.arxiv_id),
        "journal_ref": metadata.get("journal_ref", ""),
        "doi": metadata.get("doi", ""),
        "publication": publication,
        "abstract": abstract or metadata.get("summary", ""),
        "ingested": date.today().isoformat(),
        "parser": parser_used,
        "main_tex": str(main_tex.relative_to(source_dir)) if main_tex else "",  # none for a PDF
        "chapters": [
            {
                # The stem is shared by the stored text, `text/<stem>.jsonl`,
                # and by every rendering of it, `chapters/<stem>.md`. One name
                # addresses both, whatever the collection is rendered as.
                "stem": chapter["stem"],
                "number": chapter["number"],
                "title": chapter["title"],
                "bytes": chapter.get("bytes", 0),
                "blocks": chapter.get("blocks", 0),
                "words": chapter.get("words", 0),
                "anchors": chapter.get("anchors", []),
                "subsections": chapter.get("subsections", []),
            }
            for chapter in chapters
        ],
        "figures": [
            {
                "file": record.get("file", ""),
                "label": record.get("label", ""),
                "number": record.get("number", ""),
                "chapter": record.get("chapter", ""),
                "chapter_stem": record.get("chapter_stem", ""),
                "anchor": record.get("anchor", ""),
                "caption": record.get("caption", ""),
            }
            for record in figures
        ],
        # What the paper's own \ref commands now point at: one entry per label,
        # naming the file and anchor a reader lands on.
        "labels": numbering.labels if numbering else {},
        # Labels the source never defined; their [ref: ...] markers stayed put.
        "unresolved_refs": unresolved_refs or [],
        # Every work this paper cites, tagged. update_references.py folds these
        # into the store; until it runs, the tags in the chapters name rows
        # that REFERENCES.md does not have yet.
        "references": cited,
        "warnings": warnings,
    }


def fail(message: str) -> None:
    cli.emit({"error": message})


if __name__ == "__main__":
    sys.exit(main())
