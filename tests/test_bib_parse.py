from pathlib import Path

from lit.references import read_bibliography


def test_percent_inside_a_value_keeps_entries_apart(tmp_path: Path):
    """`%2F` in a URL and `%%CITATION` are text, not comments, in a .bib."""
    (tmp_path / "refs.bib").write_text(
        "@article{gradcam,\n"
        "  url = {https://doi.org/10.1007%2Fs11263},\n"
        "  Slaccitation = {%%CITATION = CPHCB,140,45;%%},\n"
        "  title = {Grad-CAM},\n"
        "  doi = {10.1007/s11263}\n"
        "}\n"
        "% @article{dropped, title = {Commented out}}\n"
        "@misc{ff, title = {Forward-Forward}, eprint = {2301.01452}}\n"
    )
    bib, _ = read_bibliography(tmp_path, "")
    assert bib["gradcam"]["title"] == "Grad-CAM"
    assert bib["gradcam"]["doi"] == "10.1007/s11263"
    assert "eprint" not in bib["gradcam"]
    assert bib["ff"]["eprint"] == "2301.01452"
    assert "dropped" not in bib
