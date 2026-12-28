# Docling as a local service with its models. For tests, not approved for the application.
# The official image contains Docling 2.159.0. Version 2.159.1 corrects table values that
# land under the wrong heading, and pypdfium2 5.16.1 contains the fix for CVE-2026-153142.
FROM ghcr.io/astral-sh/uv:0.12.7@sha256:95f2aa1fe59274951cfe9b0cbc7972e879ff1004bc8945d130a32eb0dbd85945 AS uv
FROM ghcr.io/docling-project/docling-serve-cpu:v1.43.0@sha256:1e16b2a58b0c54aece1b2fbed1f6fa6c9934d6b35222fd4678dd4f92aaecb731
USER 0
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    uv pip install --python /opt/app-root/bin/python --no-cache --only-binary :all: \
        --exclude-newer 2026-12-19 --exclude-newer-package pypdfium2=2026-12-27T00:00:00Z \
        docling-slim==2.159.1 'docling-ibm-models>=4.0.6,<5' pypdfium2==5.16.1
USER 1001
