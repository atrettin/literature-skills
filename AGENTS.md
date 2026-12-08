# AGENTS.md

This file provides guidance to OpenCode agents working in this repository.

## Key Commands

- **Installation**: Run `./install.sh --for claude` (or `--for opencode`, `--for both`) to install the `litdb` command, symlink the skills, and write the agents for that backend. The agents are generated from `agents/` with a per-backend header. Use `PYTHON=~/.venvs/tools/bin/python ./install.sh --for claude` to specify a Python environment. For OpenCode, `--small`/`--large` name the subagents' models; omit them for model inheritance.
- **Testing**: Run `.venv/bin/python -m pytest` for unit tests. Use `.venv/bin/python -m pytest -m network` for network-dependent tests. After a change to the conversion, run `.venv/bin/python -m pytest -m reingest` (optionally `-k <slug>`) to convert the local collection again and compare it with what is stored.
- **PDF Conversion Benchmark**: `.venv/bin/python -m lit.pdf_bench fetch`, then `run --converter module:function` scores a PDF converter against the stored TeX conversions, on the text PDFs and on scanned copies of them (see `docs/developing.md`).
- **Type Checking**: Run `.venv/bin/python -m pyright` to verify type correctness.

## Repository Structure

- **`lit/`**: Core package containing all commands and shared utilities.
- **`tests/`**: Unit tests covering critical functionality (queries, ranking, citations, etc.).
- **`docs/`**: Detailed documentation for commands, research workflows, and development.
- **`skills/`**: OpenCode skills for literature management tasks.

## Development Workflow

1. **Environment Setup**: Use `.venv` for development. Install dependencies with:
   ```bash
   python3 -m venv .venv
   .venv/bin/python -m pip install --editable ".[rerank,dev]"
   ```

2. **Testing**: Run tests with `pytest`. Network-dependent tests are opt-in via `-m network`.

3. **Type Checking**: Use `pyright` to ensure type safety. Configuration is in `pyrightconfig.json`.

## Critical Notes

- **Rate Limiting**: The arXiv and INSPIRE-HEP APIs enforce rate limits. `lit/rate_gate.py` ensures compliance across processes. Avoid parallel API calls.
- **PDF-only Papers**: With the `[pdf]` extra (MinerU, large), `add-paper` converts a paper that arXiv holds only as a PDF or as PostScript (`lit/pdf_ingest.py`, `parser: mineru`). Without it, the paper ends in `NO_ARXIV_SOURCE`.
- **Literature Directory**: Git ignores `literature/` and `*.pdf`/`*.eps` files. Papers are copyrighted and must not be committed.
- **Flavor Rendering**: The collection is rendered in a specific flavor (`vscode` or `obsidian`). `litdb init --flavor` records it when a collection starts; use `litdb render --flavor` to change it.
- **Scope Handling**: Commands use `--scope` to target specific papers or chapters. Defaults vary by command.

## Common Pitfalls

- **Exit Codes Through Pipes**: `litdb <cmd> | head` reports the exit status of `head`, not of `litdb`. When a command's exit status matters (0 answered, 1 absent, 2 judgement), capture it without a pipe, e.g. `litdb <cmd> > /dev/null; echo $?`.
- **Missing Converters**: Figures may require `ghostscript` or `librsvg`. Install them separately if needed.
- **API Dependencies**: Network tests require arXiv/INSPIRE-HEP access. Use mock data in `tests/data/` for offline testing.
- **Flavor Mismatch**: Reports cite anchors specific to the rendered flavor. Ensure consistency with `litdb render`.

## Documentation

- **`README.md`**: Overview of skills and installation.
- **`docs/commands.md`**: Detailed command reference.
- **`docs/developing.md`**: Development guidelines and module layout.
- **`docs/server.md`**: The literature server (`litdb serve`): Docker, users, connecting an agent.
- **`TUNING.md`**: Parameters affecting answer quality.

## Testing Quirks

- **Network Tests**: Deselected by default. Use `-m network` to run them.
- **Re-ingest Check**: `-m reingest` is deselected by default. It reads the collection under `LITERATURE_ROOT`, and downloaded sources come from the source cache (`LITERATURE_SOURCE_CACHE`, see `docs/ingest.md`).
- **Collection Fixtures**: Tests use `tests/data/collection_fixture/` (not `literature/`).
- **No LaTeX Conversion Tests**: Verify end-to-end via ingestion and reference checks.
