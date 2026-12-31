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

# Approved exception to the seven-day release age for this test image only. It contains
# the fix for CVE-2026-153142. The hashes admit only the reviewed Linux wheels.
FROM text-tools AS pdfium-tools
RUN printf '%s\n' 'pypdfium2==5.16.1 \' \
        '--hash=sha256:79cdfe0c2eb9c51748742f644530493199f7e3714a4eff906e895ac2b7c447cc \' \
        '--hash=sha256:d0267f03985910f8e43e7b59047a8e89a26c64d842c7f30e3328f560edcb2f98' \
        > /tmp/pdfium.txt && \
    uv pip install --python /opt/render/bin/python --only-binary :all: --no-deps --require-hashes \
        --exclude-newer 2026-12-19 --exclude-newer-package pypdfium2=2026-12-27T00:00:00Z \
        -r /tmp/pdfium.txt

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

# Build on the local B.2.2 comparison image and replace its PDFium build.
FROM investment-research-pdf-comparison:b2-text AS archive
USER 0:0
RUN rm -rf /opt/render
COPY --from=pdfium-tools /opt/render /opt/render
USER 65532:65532
COPY backend/src/investment_research/infrastructure/parsing/pypdf.py backend/src/investment_research/infrastructure/parsing/pdfium.py backend/src/investment_research/infrastructure/parsing/pdfium_page.py backend/src/investment_research/infrastructure/parsing/pdfium_text.py backend/src/investment_research/infrastructure/parsing/pdfium_images.py backend/src/investment_research/infrastructure/parsing/rapidocr.py investment_research/infrastructure/parsing/
COPY backend/src/investment_research/modules/identity/domain.py investment_research/modules/identity/
COPY backend/src/investment_research/modules/documents/domain.py investment_research/modules/documents/
COPY backend/src/investment_research/modules/processing/*.py investment_research/modules/processing/
COPY backend/scripts/pdf_text_probe.py backend/scripts/pdf_number_proof.py backend/scripts/pdfium_layout.py backend/scripts/pdfium_extractor.py backend/scripts/pdf_page_proof.py backend/scripts/pdf_image_probe.py backend/scripts/pdf_image_text_probe.py scripts/
ENTRYPOINT ["/opt/render/bin/python", "-B", "-m", "scripts.pdf_text_probe"]

# Local OCR candidates of B.2.3. Test image only, not approved for the application.
FROM pdfium-tools AS ocr-tools
RUN uv pip install --python /opt/render/bin/python --only-binary :all: \
        --exclude-newer 2026-12-19 --exclude-newer-package pypdfium2=2026-12-27T00:00:00Z \
        rapidocr==3.10.1 onnxruntime==1.32.0 'omegaconf>=2.4'

FROM archive AS ocr
USER 0:0
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/* /opt/render
COPY --from=ocr-tools /opt/render /opt/render
COPY backend/scripts/pdf_ocr_probe.py scripts/
USER 65532:65532
# Fail the build if a tool cannot start or its models would need a download.
RUN --network=none tesseract --version && \
    /opt/render/bin/python -B -c "from rapidocr import RapidOCR; RapidOCR()"

# Production path for text in images. It has both native tools, but not Tesseract.
FROM archive AS image-text
USER 0:0
RUN rm -rf /opt/render
COPY --from=ocr-tools /opt/render /opt/render
USER 65532:65532
# Fail the build if the adapters cannot be imported or a model would need a download.
RUN --network=none /opt/render/bin/python -B -c "import scripts.pdf_image_text_probe; from rapidocr import RapidOCR; RapidOCR()"

# Text table comparison of B.2.3. Test image only. PyMuPDF is a benchmark, not a candidate.
FROM archive AS cells
USER 0:0
COPY backend/scripts/pdf_ocr_probe.py backend/scripts/pdf_cell_probe.py scripts/
USER 65532:65532
RUN --network=none /opt/render/bin/python -B -m scripts.pdf_cell_probe

# Table structure candidates of B.2.3. Test images only, not approved for the application.
# The tools need different OpenCV builds, which overwrite each other in one environment.
# The overrides replace them with builds that need no display libraries.
FROM pdfium-tools AS img2table-tools
RUN echo "opencv-contrib-python; python_version < '3'" > /tmp/overrides.txt && \
    uv pip install --python /opt/render/bin/python --only-binary :all: \
        --overrides /tmp/overrides.txt \
        --exclude-newer 2026-12-19 --exclude-newer-package pypdfium2=2026-12-27T00:00:00Z \
        img2table==2.0.0 opencv-contrib-python-headless

# RapidTable imports tqdm without declaring it.
FROM pdfium-tools AS rapidtable-tools
RUN echo "opencv-python; python_version < '3'" > /tmp/overrides.txt && \
    uv pip install --python /opt/render/bin/python --only-binary :all: \
        --overrides /tmp/overrides.txt \
        --exclude-newer 2026-12-19 --exclude-newer-package pypdfium2=2026-12-27T00:00:00Z \
        rapid-table==3.0.2 onnxruntime==1.32.0 'omegaconf>=2.4' opencv-python-headless tqdm

FROM archive AS img2table
USER 0:0
RUN rm -rf /opt/render
COPY --from=img2table-tools /opt/render /opt/render
COPY backend/scripts/pdf_ocr_probe.py backend/scripts/pdf_table_probe.py scripts/
USER 65532:65532
RUN --network=none /opt/render/bin/python -B -m scripts.pdf_table_probe

FROM archive AS rapidtable
USER 0:0
RUN rm -rf /opt/render
COPY --from=rapidtable-tools /opt/render /opt/render
# The import creates the first folder, which the later user must not do. ADD would give a
# new second folder the file mode, and that user could not open it.
RUN mkdir -p /opt/render/lib/python3.14/site-packages/rapid_table/models /opt/models
# The wheel contains no model. The checksum is the one published in default_models.yaml.
ADD --chmod=644 --checksum=sha256:d57a942af6a2f57d6a4a0372573c696a2379bf5857c45e2ac69993f3b334514b \
    https://www.modelscope.cn/models/RapidAI/RapidTable/resolve/v2.0.0/slanet-plus.onnx \
    /opt/models/slanet-plus.onnx
COPY backend/scripts/pdf_ocr_probe.py backend/scripts/pdf_table_probe.py scripts/
USER 65532:65532
RUN --network=none /opt/render/bin/python -B -m scripts.pdf_table_probe

FROM base AS render
COPY --from=tools /opt/render /opt/render
COPY backend/scripts/compare_pdf_renderers.py ./render.py
ENTRYPOINT ["/opt/render/bin/python", "-I", "-B", "render.py"]
