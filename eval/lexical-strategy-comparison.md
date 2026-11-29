# Lexical retrieval comparison across 44 cases

Weighted OR had the highest evidence coverage of the three strategies tested on
November 29–30, 2026. It retrieved all eight expected archive passages and placed all
50 expected passages in the final RAG contexts for the 30 answerable questions.

## Test setup

- **Archive Keyword search:** Eight discovery cases ran against a 131-document local
  corpus. The three strategies received the same queries and metadata filters, for
  24 requests. Seven cases specified eight expected passages in total. The eighth
  checked exact ticker lookup separately.
- **RAG retrieval:** The evaluation replayed 30 answerable cases and six cases designed
  to check abstention. Each question reused its saved, ranked Pinecone candidates and
  its original company-based scope of 3–14 documents across all three strategies.
  The RRF fusion, context expansion, and preflight checks were the same. Scoring used the
  final context of up to eight chunks, after preflight.
- **Scoring:** A passage matched when it satisfied a reviewed source, location, and
  evidence marker. A complete RAG context contained a match for every expected target
  for that question. A timeout left the affected targets unevaluated.

The comparison made zero new provider calls. The RAG replay measured retrieval and
context preparation. Answer generation, evidence validation, and abstention behavior
were outside its scope.

## Results

| Keyword strategy | Archive targets in top 8 | Archive targets in top 20 | Archive timeouts | RAG questions with all targets | RAG targets in final context |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Weighted OR** | **7/8** | **8/8** | 0/8 | **30/30** | **50/50** |
| Simple OR | 1/8 observed | 4/8 observed | 4/8 | 28/30 | 47/50 |
| Websearch | 0/8 | 0/8 | 0/8 | 25/30 | 44/50 |

All three strategies returned the exact ticker match. Simple OR reached the 45-second
client timeout in four archive cases. The four expected passages in those requests
remain unevaluated. All 36 RAG retrieval cases finished with each strategy.

| Keyword strategy | Archive Keyword median for completed requests | RAG replay median |
| --- | ---: | ---: |
| Weighted OR | 4.83 s | 97 ms |
| Simple OR | 98 ms (4 of 8 requests completed) | 118 ms |
| Websearch | 36 ms | 85 ms |

Weighted OR archive requests took 25–47 ms in the three cases with company filters.
Requests without a company filter took about five seconds. Archive timings cover local
HTTP requests. RAG timings cover local retrieval and context preparation with saved
vectors and narrower scopes. These timings describe separate workloads.

## Interpretation

Weighted OR improved final RAG context coverage by six evidence targets and five
complete questions compared with Websearch on this catalog. The archive results exposed
a latency trade-off when the search covered more documents. These measurements apply
to the reviewed questions and configured scopes in this run. They leave generalization
to other corpora and end-to-end answer quality open.
