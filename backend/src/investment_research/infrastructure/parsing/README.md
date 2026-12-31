# Parsing infrastructure

This package keeps media parsing and transport details behind the application-owned
`DocumentParser` port. The trusted worker may access canonical stores; the isolated parser may
only receive bounded bytes and non-secret parsing metadata.

## Files

| File                  | Responsibility                                                                                          |
| --------------------- | ------------------------------------------------------------------------------------------------------- |
| `__init__.py`         | Declares the parsing infrastructure package without import-time work.                                   |
| `pypdf.py`            | Preserves the historical bounded PDF page extractor used by protocol v1 and for the way back.          |
| `pdfium.py`           | Bounded PDFium adapter for new PDFs (ADR-0027). Loads native code only inside a child.                  |
| `pdfium_text.py`      | PDFium spacing, hyphen, raised-digit and footnote rules. Also used by the offline acceptance checks.    |
| `pdfium_page.py`      | Renders one page and marks an unambiguous passage. Inactive under ADR-0028.                             |
| `pdfium_images.py`    | Finds images without readable text and renders pages for OCR. Inactive under ADR-0029.                  |
| `rapidocr.py`         | Reads one page image. Runs only in a child of the OCR service. Inactive under ADR-0029.                 |
| `ocr_client.py`       | Sends one page image to the OCR service and validates the untrusted response.                           |
| `media.py`            | Decodes canonical UTF-8 text and divides PDF pages or pasted text into exact bounded source blocks.     |
| `isolation.py`        | Runs each v2 parse in a terminable spawn child with bounded concurrency and a hard deadline.             |
| `http_protocol.py`    | Defines separate v1/v2 private paths, allowed media types, the metadata header, and its size limit.      |
| `http_service.py`     | Checks binary requests and answers them in a child, for the parser and the OCR service.                 |
| `client.py`           | Selects v1/v2 from the recorded parser profile and validates the complete untrusted HTTP response.       |
| `../../parser_app.py` | Hosts both private protocols in the credential-free parser container and owns child-process execution. |
| `../../ocr_app.py`    | Hosts the credential-free OCR service. Compose starts it only with the profile `image-text`.            |

## Trust boundary

```mermaid
flowchart LR
    S3[(Canonical original)] --> WORKER[Trusted worker]
    WORKER -->|bounded PDF or text bytes<br/>media type, versions, and limits only| CLIENT[HttpDocumentParser]
    CLIENT -->|private parser network| APP[parser_app]
    APP -->|v1 PDF| PYPDF[PypdfDocumentParser]
    APP -->|v2 one request| CHILD[Terminable spawn child]
    CHILD --> MEDIA[MediaAwareDocumentParser]
    MEDIA --> PYPDF
    CHILD -->|typed exact blocks| APP
    APP -->|ParserResponseV1 or V2| CLIENT
    CLIENT -->|validated pages or source blocks| WORKER
    WORKER --> PG[(Canonical ProcessingRun and output)]
```

The worker validates the authorized immutable original before opening this boundary. It never sends
an object key, workspace identifier, database identifier, credential, provider configuration, or
arbitrary target URL. `HttpDocumentParser` always calls the fixed endpoint from validated worker
settings and does not follow redirects.

The parser validates the request media type, metadata size, protocol version, parser version,
configuration version, requested limits, declared body size, and observed body size before parsing.
For v2 it then acquires one bounded execution slot and starts a fresh child. The parent terminates
and reaps that child at its server-owned deadline, which is shorter than the worker HTTP timeout.
It validates actual output counts again before serialization. The worker treats the entire response
as untrusted and independently validates schema, versions, media kind, block order, ranges, page
count, extracted-character count, and block size. For pasted text it also verifies every returned
slice against the canonical original bytes.

## PDFium profile

`parser_for_profile` maps the recorded parser and configuration versions to one parser.
PDFium also returns `value_edges`: the printed right edge of every number and dash, in parts of the
page width. `word_spans` holds the place in the text and both edges of every group of words that does
not start on the left side, because such words can name table columns. Both stay out of the text and
are stored with the block. pypdf returns none.
PDFium always uses blocks of up to 3,000 characters. pypdf keeps its blocks. Mixed
combinations are rejected. `PDF_PROCESSING_PROFILE` selects PDFium for new PDFs. The service rejects its
profile unless pypdfium2 5.16.1 is installed. The backend images contain it.

On Linux a PDFium child may use at most 256 MiB of data memory. Two children and their
parent then fit into the 640 MiB container. A native abort ends only the child. The
worker receives a transport error and applies its bounded retries. See
[ADR-0027](../../../../../docs/adr/0027-pdfium-as-single-pdf-library.md) for the gates.

## Inactive page view

`POST /internal/v1/page-view` returns one PNG and the regions of a cited passage. The
passage must occur exactly once and be fully visible. Otherwise the page has no mark.
The child uses the same slots, deadline and memory limit as PDFium parsing. Only
`HttpDocumentParser.view_page` calls it, from an optional worker task that is off by
default. See
[ADR-0028](../../../../../docs/adr/0028-pdf-page-citation-view.md).

## Inactive text in images

```mermaid
flowchart LR
    W[Worker] -->|PDF| S["/internal/v1/image-survey"]
    S -->|pages and regions| W
    W -->|PDF, page, size| P["/internal/v1/page-image"]
    P -->|PNG| W
    W -->|PNG only| O["/internal/v1/image-text"]
    O -->|lines, boxes, signs| W
```

The first two paths belong to the parser, the third to the separate OCR service. An image is
unread if it holds fewer than five native words and all such images cover at least 5% of the
page. The same image on three or more pages counts as a logo.

Each request runs in its own child. A PDFium child may use 256 MiB of data memory, an OCR child
1,280 MiB. The OCR service reads one image at a time. Both services reject these requests
unless the exact package version is installed. The rules for the text are in the
[processing module](../../modules/processing/README.md#text-in-pdf-images). See
[ADR-0029](../../../../../docs/adr/0029-ocr-for-images-in-pdfs.md).

## Safe failures

| Condition                                                                                   | Application-owned error    |
| ------------------------------------------------------------------------------------------- | -------------------------- |
| PDF, page, text, block, request, or response limit exceeded                                 | `ParserLimitExceededError` |
| Parser rejects malformed PDF, invalid UTF-8, non-canonical text, or unsupported media       | `DocumentParserError`      |
| Child deadline/capacity, refused connection, interrupted response, or internal parser error | `ParserTransportError`     |
| Wrong media type, malformed JSON, unknown schema, mismatched version, or excessive response | `ParserProtocolError`      |

HTTP bodies contain only a bounded success contract or one fixed `ParserFailureV1`/
`ParserFailureV2` code. Exception messages, document text, and implementation details are not
included in failure responses.

## Active M1 boundary

Protocol v1 remains unchanged for historical M0.0 PDF runs. Newly captured M1 PDF and pasted-text
runs record the M1 media-aware parser profile and use protocol v2. The trusted worker constructs
only `HttpDocumentParser`; `parser_app.py` is the sole runtime composition root for concrete parser
implementations. Container isolation tests continue to verify that the parser receives no canonical
credentials and cannot reach Redis or external networks. Process-level tests additionally prove
that a hanging v2 child is terminated and that the following request can use the released slot.
