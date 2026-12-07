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


def test_template_beside_the_paper(tmp_path: Path):
    """A larger conference template loses to the file the .bbl was compiled from."""
    (tmp_path / "example_paper.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n" + "template " * 500 + "\\end{document}\n"
    )
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{intro}\n\\end{document}\n"
    )
    (tmp_path / "main.bbl").write_text("\\begin{thebibliography}{1}\\end{thebibliography}\n")
    (tmp_path / "intro.tex").write_text("\\section{A}\n" + "text " * 500)
    assert find_main_tex(tmp_path).name == "main.tex"
