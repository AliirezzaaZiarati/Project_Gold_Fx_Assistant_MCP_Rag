# Project 4 — AI Bootcamp

## Persian Gold and Currency Assistant with RAG, MCP, FastAPI, and Docker

**Version:** 8 | **Format:** Individual, phased, evidence-based | **Product language:** Persian

Every embedding, reranker, generation/judge LLM, and Jev choice requires benchmark evidence and reproducible project results.

## Project story

Each Karvand builds a Persian assistant for gold and currency questions: explain concepts, retrieve authorized current rates, calculate values deterministically, or search user-requested Divar listings.

Each request needs a different route and evidence. Divar prices are sellers’ asking prices, not official rates or appraisals. The project is individual and combines RAG, MCP tools, a decision layer, FastAPI, and Docker.

## Central question

**Can a Karvand build a Persian assistant that selects the right route, uses authorized evidence/tools, and returns a verifiable answer?**

Each component needs a defined responsibility and measurable contribution; combining libraries alone is not sufficient.

## Product scope and boundaries

- Answer knowledge questions from approved RAG sources with source and chunk citations.
- Retrieve gold/currency rates from permission-approved TGJU or Estjt access; return value, market, unit, source, and retrieval time.
- Perform calculations with validated inputs and deterministic code.
- Search Divar only on request, for gold and other MCP-supported categories. Clarify missing/ambiguous filters; return listing URL, asking price, and retrieval time.
- Do not contact sellers, reveal phone numbers, negotiate, purchase, trade, or transact. Never present an asking price as an official rate or valuation.
- Crawl only the pages and access routes covered by the instructor’s permission coordination. Record provenance and follow rate limits.

## Example requests

| Request                                                     | Required behavior                                                                                      |
| ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| “What does gold purity mean?”                               | RAG answer with source/chunk IDs                                                                       |
| “What is the current 18-karat quote?”                       | Authorized rate source or shared timestamped fixture; show market/unit/source/time                     |
| “Estimate metal value for this weight and purity.”          | Validate inputs and calculate deterministically                                                        |
| “Find gold bracelets on Divar in Tehran under this budget.” | Clarify missing filters; return supported listings with URLs, asking-price labels, and retrieval times |
| Ambiguous or unsupported request                            | Ask, abstain, or explain limitation; never claim an unperformed search                                 |

![Conceptual Architecture](images/Project-Definition4-conceptual-architecture.svg)

## Source roles and boundaries

| Source                                          | Use                                                          | Handling                                                                                                                                                                         |
| ----------------------------------------------- | ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [TGJU](https://www.tgju.org/)                   | Current gold/currency rates and approved domain pages        | Use the permission-coordinated crawler or authorized Web Service only. Record source, unit, retrieval time, and access route; use the shared timestamped fixture if unavailable. |
| [Estjt](https://www.estjt.ir/)                  | Approved gold/jewelry notices, domain information, and rates | Crawl only coordinated URLs. Record publisher, title, URL, date, and retrieval time; check reuse rights for syndicated material.                                                 |
| [Divar MCP](https://github.com/mmdju/divar-mcp) | Required read-only, user-requested listings                  | Asking prices are in Toman and are not official rates/appraisals. Follow access/rate limits; do not contact sellers or copy repository code, text, or branding.                  |

Keep approved knowledge in RAG, rates in the rate tool, and ads in the marketplace tool.

## Phases and delivery gates — individual work

| Phase | Focus                                                                   | Gate                                                                                                                                                 |
| ----- | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| 0     | Feasibility, approved sources, vector KB prototype, and rate extraction | Check Divar/Gmail MCP access; prepare a small RAG vector KB from approved Estjt/TGJU content; test price extraction; submit plan and model research. |
| 1     | Jev router before ingestion                                             | Compare Jev, LLM router, and rule baseline on shared labeled cases.                                                                                  |
| 2     | Ingestion, OCR, two chunkers, chunk metadata                            | Reproducible pipeline; schema-valid chunks; comparison report.                                                                                       |
| 3     | Baseline RAG and system-prompt design                                   | Cited answers; prompt sections mapped to indicators/tests.                                                                                           |
| 4     | Controlled RAG experiments                                              | Compare models, retrieval, reranking, query rewrite, prompts, and LLM judge.                                                                         |
| 5     | Tool calling and MCP                                                    | Validated quote/calculation tools, required Divar search, confirmed Gmail draft.                                                                     |
| 6     | FastAPI, Docker, cache, final evaluation                                | Reproducible service with documented freshness, errors, and results.                                                                                 |

Proceed to the next phase after reviewing the required artifacts.

## Evidence and file conventions

Use the exact paths in the deliverables table. Use UTF-8 Markdown for reports, CSV for inventories/metrics, JSONL for records, JSON Schema for contracts, and SVG plus editable Mermaid for architecture.

For each embedding, reranker, generation/judge LLM, and Jev, document a relevant public benchmark/model card and a controlled result on the shared Persian benchmark: model/version, source/date, task/language fit, metric/setup, limitations, and rationale. Public rankings are a shortlist, not a substitute for project results. Every report states versions, configuration, date, and reproduction steps.

## Phase 0 — Feasibility, sources, and project plan

Each Karvand works independently. Confirm access and permissions, prepare a small traceable source set, and submit a scoped plan before Jev routing or full RAG ingestion begins.

1. **Check MCP access:** test Divar and approved Gmail MCP with minimal, non-destructive calls. Record reachability, available tools, required permissions, and check date. For Gmail, verify draft creation only—no reading or sending. If blocked, record why and use an instructor-approved fixture; a local mock alone does not count as a connectivity check.
2. **Register and crawl sources:** record approved Estjt/TGJU URLs, owner, purpose, permission evidence, access route, content type, and check date. Crawl only the URLs and methods included in the instructor’s permission coordination; respect rate limits and do not collect personal data. Preserve title, canonical URL, retrieval time, type, and content hash. Use approved snapshots if access is unavailable and document the substitution.
3. **Build a vector KB proof of concept for RAG:** use a small set of approved, cleaned Estjt/TGJU content; create source-traceable text records, embed them, load a Qdrant collection, and test a few Persian queries. Record the embedding model, collection configuration, source/chunk IDs, and retrieval examples. Phase 2 expands this into the full OCR/chunking pipeline and controlled comparisons.
4. **Extract latest prices:** implement a tool for approved Estjt/TGJU pages or fixtures. Return value, currency/unit, source URL, retrieval time, and parse status; retain evidence needed to audit extraction. Flag missing, stale, or ambiguous values. A source-reported rate is not a personal quote or appraisal.
5. **Plan and benchmark:** submit the individual project plan/architecture and review the shared route, answerability, retrieval, and tool benchmark. Research candidates for embedding, reranking, generation/judge LLM, and Jev. Start `docs/MODEL_SELECTION.md` and `reports/model-benchmark-evidence.csv`; update them with later project measurements. Use this CSV header: `model_role,model_name,provider,model_version,benchmark_name,benchmark_url_or_citation,benchmark_date_or_access_date,task_language_match,reported_metric,reported_result,evaluation_setup,license_or_access_mode,latency_cost_notes,limitations,project_test_id,project_metric,decision,rationale`.

**Required artifacts:** `docs/PROJECT_PLAN.md`, `docs/ARCHITECTURE.md`, `docs/PHASE0_FEASIBILITY.md`, `reports/phase-0-mcp-checks.csv`, `docs/SOURCE_REGISTER.csv`, `docs/ACCESS_AND_PERMISSIONS.md`, `src/ingestion/crawl_sources.py`, `docs/PHASE0_VECTOR_KB.md`, `reports/phase-0-vector-retrieval.csv`, `data/processed/phase0-vector-kb.sample.jsonl`, `src/tools/rate_extractor.py`, `reports/phase-0-rate-extraction.csv`, `docs/BENCHMARK_SCHEMA.md`, `data/benchmark/benchmark_v1.jsonl`, `docs/MODEL_SELECTION.md`, `reports/model-benchmark-evidence.csv`, and the conceptual architecture SVG/Mermaid files.

**Gate:** show MCP checks, permission register, reproducible crawl, working Qdrant vector KB prototype with source provenance and retrieval examples, auditable price extraction, and model-research plan. Document any approved fixture substitution.

## Phase 1 — Jev router before ingestion

Define route labels and test Jev as a **classifier** that selects the system path; it does not answer the domain question. Required routes: RAG, authorized quote, deterministic calculation, user-requested Divar search, clarification, and out-of-scope/insufficient evidence.

Use the Phase 0 cases, including Persian paraphrases and ambiguous requests. Compare **Jev, an LLM router, and a transparent rule-based baseline** on identical examples. Research Jev’s model card and relevant benchmarks; record model/version, language fit, sources, metrics, and limitations. Report accuracy, macro-F1, confusion matrix, ambiguity/errors, latency, and cost. Raw confidence is not calibrated probability; never route a Divar asking-price request as an official quote/appraisal.

**Artifacts:** `docs/JEV_ROUTER_DESIGN.md`, updated `docs/MODEL_SELECTION.md`, `reports/model-benchmark-evidence.csv`, `reports/phase-1-routes.csv`, `reports/phase-1-metrics.csv`, `reports/phase-1.md`.

**Gate:** justify Jev and show measured results against both alternatives before ingestion.

## Phase 2 — Ingestion, chunking, and metadata

Create traceable evidence units from approved text/Markdown, Estjt pages, a table-containing PDF, and at least one scanned page/image (OCR plus visual review). Preserve headings, table captions/headers, page boundaries, and source locations where practical.

Compare on the same subset and benchmark:

1. fixed-size chunks with overlap;
2. structure-aware or semantic/LLM-based chunks, with size limits and an oversized-section fallback.

Report parameters/versions, chunk count and size distribution, boundary/table examples, retrieval quality (Recall@k or MRR), lost context, and overlap redundancy.

Every chunk must carry: `chunk_id`, `document_id`, `source_id`, `source_uri`, `source_title`, `source_type`, `publisher`, `permission_status`, `language`, `retrieved_at` (ISO 8601), document version/hash, `section_path`, `chunk_index`, chunker name/version, `chunk_size_chars`, and `overlap_chars`. Add known `published_at`, page/character offsets, `content_kind`, table ID/caption/headers, and OCR method/quality when applicable; unknown values are null. IDs are stable for a document version/configuration. Validate JSONL records against JSON Schema; exclude secrets, personal data, and unauthorized text.

**Artifacts:** `docs/INGESTION_PIPELINE.md`, `docs/CHUNK_METADATA_SCHEMA.json`, `docs/CHUNKING_EXPERIMENTS.md`, `reports/phase-2.md`, `data/processed/chunks.sample.jsonl`, `data/processed/chunks.jsonl`.

## Phase 3 — Baseline RAG and system prompt

Build a runnable Persian baseline with one researched embedding model, one researched generation LLM, Qdrant, and approved chunks. Retrieve authorized evidence, pass source/chunk IDs to the model, cite the evidence, and abstain or clarify when it is insufficient. Do not mix live rates or Divar listings into the knowledge index.

Write `prompts/system-v1.md`. In `docs/PROMPT_DESIGN_RATIONALE.md` and `reports/phase-3-prompt-matrix.csv`, map every prompt section to its design indicator, intended behavior, and test case. Cover role/scope, grounding, citations, answerability, Persian style, output format, and untrusted retrieved text. Prompt rules do not replace authorization or validation.

**Artifacts:** runnable baseline, `docs/BASELINE_RAG.md`, `prompts/system-v1.md`, `docs/PROMPT_DESIGN_RATIONALE.md`, `reports/phase-3-prompt-matrix.csv`, `reports/phase-3.md`, `reports/phase-3-metrics.csv`, redacted `reports/phase-3-traces.jsonl`.

**Gate:** reviewers can trace answers to chunks and verify abstention and prompt-to-indicator tests.

## Prompt indicators and observable checks

| Indicator          | Observable check                                   |
| ------------------ | -------------------------------------------------- |
| Role/scope         | Handles an in-scope request without changing tasks |
| Evidence grounding | Omits or qualifies unsupported facts               |
| Citations          | Cites only supplied source/chunk IDs               |
| Answerability      | Abstains on missing/conflicting evidence           |
| Persian style      | Clear Persian that preserves technical meaning     |
| Output format      | Matches required fields/schema                     |
| Untrusted context  | Treats embedded document instructions as data      |

For each prompt section, record its indicator, rationale, intended behavior, and test case. Prompting is not an access-control boundary.

## Phase 4 — Retrieval methods and what each one does

- **Vector search:** finds passages whose embeddings are close to the question.
- **BM25:** matches important exact words and phrases such as names, units, and domain terms.
- **Hybrid search:** combines semantic and lexical candidates.
- **Reranking:** scores query–passage pairs more specifically and reorders a smaller candidate list.

Compare at least one cross-encoder and one LLM-based reranker on identical candidates. Document public benchmark/model-card evidence and your own task results, including quality, latency, and cost.

**Optional SQL retrieval for structured data.** Skip this extension if the existing RAG pipeline answers questions about structured data accurately enough on the Phase 4 benchmark. If the benchmark shows accuracy gaps, you may store structured records from approved sources in a SQL database alongside Qdrant. For questions about those records, translate the user’s Persian question into a read-only SQL query and use the returned rows as evidence for the answer. Compare accuracy on the same questions before and after adding SQL.

## Phase 4 — Controlled RAG experiments

Use the same versioned corpus, benchmark, prompt/evidence conditions, and evaluation method:

- Two researched embedding models in separate Qdrant collections; report Recall@k/MRR/nDCG, latency, cost, and errors.
- Vector, BM25, and hybrid retrieval; compare original query with query rewriting.
- Two rerankers on identical candidates: one cross-encoder and one LLM reranker. Report nDCG/MRR, latency, and cost.
- Evaluate generation and prompt versions for Persian quality, reference correctness, faithfulness to supplied context, citation support, and abstention.
- Compare LLM-as-judge with human review and inspect disagreements. Document benchmark evidence and project results for every model used, including judge/reranker LLMs.

**Artifacts:** `docs/EXPERIMENT_PROTOCOL.md`, updated `docs/MODEL_SELECTION.md`, `reports/model-benchmark-evidence.csv`, `reports/phase-4.md`, `reports/phase-4-metrics.csv`, redacted `reports/phase-4-runs.jsonl`, `prompts/system-v2.md`, `prompts/llm-judge-v1.md`.

## Phase 5 — Tool calling and MCP

Build a project MCP server with authorized quote lookup and deterministic calculation. Use permission-approved TGJU access; otherwise use the shared timestamped fixture through the same interface.

Integrate the required read-only [Divar MCP](https://divar-mcp.mmdju2.workers.dev/) for gold and other supported categories. Resolve category/location when needed; clarify ambiguity; validate filters; return URL, title, seller price, requested attributes, and retrieval time. Handle unsupported categories, no results, stale service, malformed output, and rate limits. Do not reveal phone numbers, contact sellers, negotiate, or transact. Follow instructor access rules; do not copy upstream code, text, or branding. Use the approved fixture through the same interface if live access fails.

The model proposes a tool and arguments; the Host validates name/schema/intent/access, executes the tool, and returns structured results for a source-labeled answer. Generated text does not control execution.

**Artifacts:** `docs/MCP_INTEGRATION.md`, JSON Schemas for quote, calculation, Divar, and Gmail draft requests/responses under `schemas/mcp/`, `reports/phase-5-tool-traces.jsonl` (redacted), and `reports/phase-5.md`.

## Phase 5 — Gmail MCP: drafts only

Through the project Host, create a Gmail draft only after an explicit user request and confirmation. Enable minimum draft permissions; do not read mail, send, bulk-email, or use a real user's email in demonstrations. Clearly report “draft created, not sent.”

If Gmail MCP is unavailable, use the instructor-approved test endpoint; a local mock alone is insufficient. Submit a reviewable draft and report the permissions used.

## Phase 6 — Cache policy

Implement and measure at least one cache in FastAPI:

- Knowledge answers: key by normalized question and relevant corpus/model/prompt versions.
- Rates/calculations: short documented TTL; show retrieval time and identify stale values.
- Divar results: brief TTL; preserve URLs and stored retrieval time; never imply availability without a fresh check.
- Invalidate on changed corpus, embedding, scope, source, prompt, or result dependencies. Do not cache errors or unauthorized content as success.

**Artifacts:** `docs/CACHE_POLICY.md`, `reports/phase-6.md`, `reports/phase-6-metrics.csv`.

## Phase 6 — FastAPI endpoints

| Endpoint                    | Behavior                                                                    |
| --------------------------- | --------------------------------------------------------------------------- |
| `POST /api/v1/chat`         | Answer, route, sources, and tool timing                                     |
| `POST /api/v1/quote`        | Authorized quote/fixture with market, unit, source, time, and mode          |
| `POST /api/v1/calculate`    | Validated deterministic calculation                                         |
| `POST /api/v1/divar/search` | Supported category/location/filters; listing URLs, asking-price label, time |
| `POST /api/v1/email-draft`  | Draft after explicit confirmation                                           |
| `GET /health`               | Dependency readiness without secrets                                        |

Validate schemas and return clear statuses for clarification, unsupported category, no result, stale data, and upstream failure. Provide `openapi.json` and `docs/API_EXAMPLES.md`.

## Phase 6 — Docker and service readiness

Provide Dockerfile and Compose for the API, Qdrant, and required local components, with persistent Qdrant storage, health checks, `.env.example`, and run instructions. Never commit secrets. Implement either streaming chat or background ingestion with trackable status, record the choice in Phase 0, and demonstrate it. TGJU, Divar MCP, and Gmail MCP remain external dependencies; include an approved fixture path and clear outage behavior.

**Artifacts:** `Dockerfile`, `docker-compose.yml`, `.env.example`, `docs/DEPLOYMENT.md`, `docs/RUNBOOK.md`.

## Phase 4 and 6 — Evaluation

| Component           | Required evidence                                                                  |
| ------------------- | ---------------------------------------------------------------------------------- |
| Router              | Jev/LLM/rules accuracy, macro-F1, confusion matrix, ambiguity errors               |
| Model choices       | Public benchmark/model-card evidence plus controlled project result                |
| Ingestion/chunks    | OCR/extraction quality, provenance, boundary review, Recall@k/MRR                  |
| Retrieval/reranking | Vector/BM25/hybrid and two rerankers; Recall@k/MRR/nDCG, latency/cost              |
| Rewrite/prompt      | Retrieval change; prompt section-to-indicator test matrix                          |
| Answer              | Reference correctness, faithfulness, citation support, abstention                  |
| Tools               | Route correctness, source/unit/freshness, safe failures, Divar asking-price labels |
| Cache/API           | Freshness, latency, hit/miss, schemas, upstream failures                           |
| LLM judge           | Agreement and disagreement with human review                                       |

Use fixtures for repeatable Divar evaluation; live ads are not fixed ground truth. Save results in the required reports.

## Individual deliverables by phase — standard names and formats

Use these exact paths. Narrative/rationale is UTF-8 Markdown; inventories and metrics are UTF-8 CSV; records are JSONL; schemas/API are JSON; architecture is SVG plus editable Mermaid. Update model-selection records as evidence accumulates.

| Phase | Standard artifact path                                                                                                                                                                                                                                                                   | Format                               |
| ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------ |
| 0     | `docs/PROJECT_PLAN.md`, `docs/ARCHITECTURE.md`, `docs/PHASE0_FEASIBILITY.md`, `docs/SOURCE_REGISTER.csv`, `docs/ACCESS_AND_PERMISSIONS.md`                                                                                                                                               | Markdown, CSV                        |
| 0     | `reports/phase-0-mcp-checks.csv`, `reports/phase-0-rate-extraction.csv`                                                                                                                                                                                                                  | CSV                                  |
| 0     | `src/ingestion/crawl_sources.py`, `docs/PHASE0_VECTOR_KB.md`, `reports/phase-0-vector-retrieval.csv`, `data/processed/phase0-vector-kb.sample.jsonl`, `src/tools/rate_extractor.py`                                                                                                      | Python, Markdown, CSV, JSONL         |
| 0     | `docs/BENCHMARK_SCHEMA.md`, `data/benchmark/benchmark_v1.jsonl`                                                                                                                                                                                                                          | Markdown, JSONL                      |
| 0–4   | `docs/MODEL_SELECTION.md`, `reports/model-benchmark-evidence.csv`                                                                                                                                                                                                                        | Markdown, CSV; update per model role |
| 0     | `images/Project-Definition4-conceptual-architecture.svg`, `images/Project-Definition4-conceptual-architecture.mmd`                                                                                                                                                                       | SVG, Mermaid                         |
| 1     | `docs/JEV_ROUTER_DESIGN.md`, `reports/phase-1.md`, `reports/phase-1-routes.csv`, `reports/phase-1-metrics.csv`                                                                                                                                                                           | Markdown, CSV                        |
| 2     | `docs/INGESTION_PIPELINE.md`, `docs/CHUNKING_EXPERIMENTS.md`, `reports/phase-2.md`, `docs/CHUNK_METADATA_SCHEMA.json`, `data/processed/chunks.sample.jsonl`, `data/processed/chunks.jsonl`                                                                                               | Markdown, JSON Schema, JSONL         |
| 3     | `docs/BASELINE_RAG.md`, `docs/PROMPT_DESIGN_RATIONALE.md`, `prompts/system-v1.md`, `reports/phase-3.md`, `reports/phase-3-metrics.csv`, `reports/phase-3-prompt-matrix.csv`, `reports/phase-3-traces.jsonl`                                                                              | Markdown, CSV, JSONL                 |
| 4     | `docs/EXPERIMENT_PROTOCOL.md`, `prompts/system-v2.md`, `prompts/llm-judge-v1.md`, `reports/phase-4.md`, `reports/phase-4-metrics.csv`, `reports/phase-4-runs.jsonl`                                                                                                                      | Markdown, CSV, JSONL                 |
| 5     | `docs/MCP_INTEGRATION.md`, `reports/phase-5.md`, `reports/phase-5-tool-traces.jsonl`, `reports/phase-5-routes.csv`                                                                                                                                                                       | Markdown, JSONL, CSV                 |
| 5     | `schemas/mcp/quote-request.schema.json`, `quote-response.schema.json`, `calculate-request.schema.json`, `calculate-response.schema.json`, `divar-search-request.schema.json`, `divar-search-response.schema.json`, `gmail-draft-request.schema.json`, `gmail-draft-response.schema.json` | JSON Schema                          |
| 6     | `docs/CACHE_POLICY.md`, `reports/phase-6.md`, `reports/phase-6-metrics.csv`, `openapi.json`, `docs/API_EXAMPLES.md`                                                                                                                                                                      | Markdown, CSV, OpenAPI JSON          |
| 6     | `Dockerfile`, `docker-compose.yml`, `.env.example`, `docs/DEPLOYMENT.md`, `docs/RUNBOOK.md`                                                                                                                                                                                              | Text/config                          |
| Final | `reports/final-evaluation.md`, `reports/final-metrics.csv`, `reports/final-traces.jsonl`, `README.md`                                                                                                                                                                                    | Markdown, CSV, redacted JSONL        |

Every report states benchmark/corpus versions, model/configuration, date, evidence sources, and reproduction steps. JSONL has one valid JSON object per line. Screenshots never replace source artifacts; exclude secrets, personal data, and unauthorized source text.

## Individual grading rubric

| Area                                                        |  Points |
| ----------------------------------------------------------- | ------: |
| Approved ingestion, OCR, provenance, chunk metadata         |      12 |
| Research-based model choices                                |      10 |
| Jev phase and router comparison                             |      10 |
| Chunking, embeddings, vector/BM25/hybrid                    |      18 |
| RAG, prompt mapping, reranking, rewriting, judge evaluation |      18 |
| Tool calling, quote/calculation, Divar, Gmail draft         |      16 |
| Cache, safety, final evaluation/failure analysis            |       8 |
| FastAPI, Docker, artifacts, reproducibility, presentation   |       8 |
| **Total**                                                   | **100** |

Features without reproducible evidence, rationale, and named artifacts receive partial credit.

## Optional extensions

Extensions do not replace required work: another approved MCP/source, richer table-aware OCR, additional chunkers/cache layers, monitoring dashboards, approved deployment, or another marketplace integration. Document each extension and make it reproducible.

## Final acceptance checklist

- [ ] Individual phases and named artifacts are complete.
- [ ] Phase 0: MCP feasibility, approved Estjt/TGJU crawling, Qdrant vector KB prototype for RAG, rate extraction, shared benchmark, model research.
- [ ] Phase 1: Jev, LLM, and rules compared before ingestion.
- [ ] Model choices are supported by public evidence and controlled Persian project results.
- [ ] Phase 2: two chunkers and schema-valid, traceable metadata.
- [ ] Phase 3: baseline RAG and prompt-to-indicator rationale/tests.
- [ ] Phase 4: two embeddings, vector/BM25/hybrid, two rerankers, rewrite, prompt versions, judge/human comparison.
- [ ] Phase 5: quote/calculation MCP, required Divar search, confirmed Gmail drafts.
- [ ] Phase 6: cache freshness, FastAPI/OpenAPI, Docker, final evaluation.
- [ ] Divar asking prices remain distinct from official quotes/appraisals; the system never contacts sellers or transacts.

## Project outcome

Each Karvand submits a reproducible Persian assistant, built phase by phase, that routes questions to approved knowledge, rates, calculations, or user-requested listings and reports evidence, uncertainty, and failures clearly. It is an educational prototype, not a commercial financial product.
