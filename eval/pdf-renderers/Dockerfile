FROM ghcr.io/astral-sh/uv:0.12.7@sha256:95f2aa1fe59274951cfe9b0cbc7972e879ff1004bc8945d130a32eb0dbd85945 AS uv
FROM python:3.14.7-slim-trixie@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 AS tools
COPY --from=uv /uv /usr/local/bin/uv
RUN uv venv --python /usr/local/bin/python /opt/render && \
    uv pip install --python /opt/render/bin/python --only-binary :all: \
        --exclude-newer 2026-12-19 pypdfium2==5.15.2 pymupdf==2.3

FROM python:3.14.7-slim-trixie@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
COPY --from=tools /opt/render /opt/render
WORKDIR /benchmark
COPY fixtures/p3_1b/*.pdf fixtures/p3_1b/visual-v1.json ./
COPY backend/scripts/compare_pdf_renderers.py ./render.py
ENV HOME=/tmp OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
USER 65532:65532
ENTRYPOINT ["/opt/render/bin/python", "-I", "-B", "render.py"]
