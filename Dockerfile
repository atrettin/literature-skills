# `litdb serve` for a group: the collection as web pages and an MCP endpoint.
# docs/server.md says how to run it.
FROM python:3.12-slim

# Figure conversion during an ingest: gs for EPS/PS/PDF, rsvg-convert for SVG.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ghostscript librsvg2-bin \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY lit lit
# The rerank model goes into the image, so a fresh container ranks from its first search.
# `--build-arg PDF=1` adds MinerU and its models, for papers arXiv holds only as
# a PDF. The image grows from about 0.8 GB to about 12 GB, most of it torch
# with its CUDA libraries, which a GPU host needs.
ARG PDF=0
RUN pip install --no-cache-dir ".[server,rerank$([ "$PDF" = 1 ] && echo ,pdf)]" \
    && python -c "import sys; from lit import rerank; sys.exit(rerank.download_model())" \
    && if [ "$PDF" = 1 ]; then mineru-models-download --tier basic; fi

ENV LITERATURE_ROOT=/data/literature LITERATURE_SOURCE_CACHE=/data/source-cache HOST=0.0.0.0 PORT=8000
VOLUME /data
EXPOSE 8000

# `init` creates the collection on the first start, in the flavor the server
# reads; on every later start it refuses, as the collection exists.
CMD ["sh", "-c", "litdb init --flavor vscode > /dev/null; exec litdb serve"]
