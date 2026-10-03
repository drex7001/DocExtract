# Data sent to LLM providers, and subprocessors

DocExtract reads documents with large language models (ARCHITECTURE.md §10, §17). This page says what leaves the
instance, to whom, and how to keep it from leaving at all. Operators of DocExtract Cloud publish the list below as their
subprocessor list; self-hosters decide it themselves through `llm.yaml`.

## What is sent, per document

For every LLM call (`classify`, `extract`, `escalate` — one to three per document, each attempt recorded in
`llm_calls`):

- the **document**: page images (JPEG, at most 2,000 px on the long edge) and, for PDFs with a text layer, the text;
- the **template**: its fields, their types and descriptions, as a JSON Schema, and the extraction instructions;
- DocExtract's system prompt (`backend/src/docextract/pipeline/prompts/`).

Not sent: the organization's name, users, API keys, other documents, file names, metadata or webhook settings.

## Providers and their settings

| Provider (llm.yaml type) | What DocExtract sets | Provider terms to check |
|---|---|---|
| OpenAI (`openai`) | Responses API with **`store: false`** (no stored response, no conversation state) | API data usage and retention: [openai.com/enterprise-privacy](https://openai.com/enterprise-privacy), zero data retention on request |
| Anthropic (`anthropic`) | Messages API, nothing stored by DocExtract's request | [Commercial terms and retention](https://www.anthropic.com/legal/commercial-terms), zero data retention by agreement |
| Google Gemini (`gemini`) | Gemini API (paid tier) | [Gemini API terms](https://ai.google.dev/gemini-api/terms) — paid-tier data isn't used to improve products; use Vertex AI for regional processing |
| OpenAI-compatible (`openai_compat`) | whatever server `base_url` names | yours: vLLM, Ollama or a gateway you run — nothing leaves your network |

API providers state that they don't train on API data by default; their retention for abuse monitoring varies (check
the terms above for the current periods) and some offer zero retention by agreement. The route in `llm.yaml` decides
which providers can receive a document: a provider that isn't listed never does, and fallbacks only go to listed
entries.

## Keeping documents in your own hands

- **Self-host with local models**: route `classify` / `extract` / `escalate` to an `openai_compat` provider pointing at
  vLLM or Ollama in your network ([llm.md](llm.md)).
- **Organizations' own keys** (BYO LLM, M10): an organization stores its own provider keys (encrypted, D-042); with
  "keys only" its documents never use the platform's accounts — the organization's own agreement with the provider
  applies.
- **No provider at all**: without any configured provider a self-hosted instance answers with the Fake provider (empty
  results for unknown documents, everything goes to review) — useful for trials, never for production.

## DocExtract Cloud subprocessors

| Subprocessor | Purpose | Data | Location |
|---|---|---|---|
| Amazon Web Services | hosting (compute, database, object storage, email delivery, CDN) | everything stored | the region of the deployment |
| OpenAI | document extraction | documents in transit (see above) | United States |
| Anthropic | document extraction (fallback) | documents in transit | United States |
| Google | document extraction (fallback) | documents in transit | United States / global |
| Paddle | payments (merchant of record) | billing contact, organization id | United Kingdom / United States |

*The Cloud list is the operator's to confirm before launch (regions, data processing agreements, the order of
providers); it mirrors the shipped `llm.yaml` routes.*
