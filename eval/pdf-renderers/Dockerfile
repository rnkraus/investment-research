FROM ghcr.io/astral-sh/uv:0.12.7@sha256:95f2aa1fe59274951cfe9b0cbc7972e879ff1004bc8945d130a32eb0dbd85945 AS uv
FROM python:3.14.7-slim-trixie@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 AS tools
COPY --from=uv /uv /usr/local/bin/uv
RUN uv venv --python /usr/local/bin/python /opt/render && \
    uv pip install --python /opt/render/bin/python --only-binary :all: \
        --exclude-newer 2026-12-19 pypdfium2==5.15.2 pymupdf==2.3

FROM tools AS text-tools
RUN uv pip install --python /opt/render/bin/python --only-binary :all: \
        --exclude-newer 2026-12-19 --exclude-newer-package pypdf=2026-12-20 \
        pypdf==7.4.2 pydantic==2.13.5 pdfplumber==0.11.11

FROM python:3.14.7-slim-trixie@sha256:cad9a2c871761c413caa6fdd6441c783451e740a48aaeba60ae62a8b53525ef6 AS base
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils fonts-liberation \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /benchmark
COPY fixtures/p3_1b/*.pdf fixtures/p3_1b/visual-v1.json ./
ENV HOME=/tmp OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
USER 65532:65532

FROM base AS text
COPY --from=text-tools /opt/render /opt/render
COPY backend/src/investment_research/infrastructure/parsing/pypdf.py investment_research/infrastructure/parsing/
COPY backend/src/investment_research/modules/identity/domain.py investment_research/modules/identity/
COPY backend/src/investment_research/modules/documents/domain.py investment_research/modules/documents/
COPY backend/src/investment_research/modules/processing/*.py investment_research/modules/processing/
COPY backend/scripts/compare_pdf_text.py backend/scripts/compare_pdf_renderers.py backend/scripts/pdf_financial_fixtures.py scripts/
ENTRYPOINT ["/opt/render/bin/python", "-B", "-m", "scripts.compare_pdf_text"]

# Build offline on top of the local B.2.2 comparison image.
FROM investment-research-pdf-comparison:b2-text AS archive
COPY backend/src/investment_research/infrastructure/parsing/pypdf.py investment_research/infrastructure/parsing/
COPY backend/scripts/pdf_text_probe.py backend/scripts/pdf_number_proof.py backend/scripts/pdfium_layout.py backend/scripts/pdfium_extractor.py backend/scripts/pdf_page_proof.py scripts/
ENTRYPOINT ["/opt/render/bin/python", "-B", "-m", "scripts.pdf_text_probe"]

FROM base AS render
COPY --from=tools /opt/render /opt/render
COPY backend/scripts/compare_pdf_renderers.py ./render.py
ENTRYPOINT ["/opt/render/bin/python", "-I", "-B", "render.py"]
