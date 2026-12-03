from pathlib import Path

from lit.arxiv_fetch import find_main_tex


def test_documentclass_in_an_input_file(tmp_path: Path):
    """main.tex has \\begin{document}; \\documentclass is in preamble.tex."""
    (tmp_path / "preamble.tex").write_text("\\documentclass{article}\n")
    (tmp_path / "main.tex").write_text(
        "\\input{preamble}\n\\begin{document}\n\\input{body}\n\\end{document}\n"
    )
    (tmp_path / "body.tex").write_text("\\section{A}\n" + "text " * 500)
    assert find_main_tex(tmp_path).name == "main.tex"
