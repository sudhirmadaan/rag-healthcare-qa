# rag-healthcare-qa

A small retrieval-augmented question-answering system over public ABDM (Ayushman Bharat Digital Mission) and FHIR documentation. Ask a question, get an answer with numbered citations back to the source page, or an explicit refusal when the documents don't contain the answer.

Built as a hands-on project to show end-to-end ownership of an AI feature: ingestion, retrieval, generation, and, most importantly, a way to measure whether it works.

> Status: proof of concept. Live demo: https://rag-healthcare-app-dch5dk7mv9geuuc5qbkahp.streamlit.app/

## What it does

- Answers questions from five public documents found online and saved as PDFs (see `data/README.md` for details): ABDM Sandbox docs (PHR Framework, Requesting Consent), the FHIR Implementation Guide for ABDM v6.5.0 (Home, Profiles), and the NRCeS FHIR adoption guide.
- Cites sources as `[n]`, mapped to document and page.
- Replies "I can't find that in the documents." when retrieval doesn't support an answer.

## Architecture

```
PDFs -> clean -> chunk (1,200 chars, 200 overlap, per page)
     -> embed locally (BAAI/bge-small-en-v1.5, 384-dim, normalized)
     -> Postgres + pgvector (Supabase), HNSW index, cosine distance

question -> embed (query prefix) -> top-8 chunks by cosine distance
         -> Gemini (OpenAI-compatible endpoint) answers from those chunks only, with [n] citations
         -> retry 3x with backoff, then fall back to a lighter model
```

| Piece | Choice | Why |
|---|---|---|
| Embeddings | bge-small-en-v1.5, local | Free, fast, no data leaves the machine at ingest/query embedding time |
| Vector store | Postgres + pgvector (HNSW, cosine) | One boring database instead of a separate vector service |
| Generation | Gemini via OpenAI-compatible API, with fallback model | Provider swappable by config; fallback handles 429/503 |
| Retrieval | top_k = 8 | See "What the evaluation found" |

![Architecture](docs/architecture.svg)

## Web UI

`streamlit run app.py` opens a single page: a question box with example questions, the answer with `[n]` citations, an expandable list of the source passages (marked cited or not cited), and a run-details panel with latency, tokens and estimated cost.

Limits that protect the free-tier quota of a public demo, set in `app.py` and overridable with environment variables:

- 10 questions per visitor session (`APP_SESSION_CAP`)
- 200 questions per day across all visitors (`APP_DAILY_CAP`), counted in memory and reset when the app restarts
- 300 characters per question

Error handling and saved answers:

- **Specific errors.** The page tells the visitor what kind of failure happened (model service busy, database connection, database permissions, missing setting, unexpected) and offers a collapsed "Technical details" panel with the error type and message. Passwords and keys are redacted before anything is shown or logged.
- **Saved answers.** A sidebar switch serves answers saved earlier for the four example questions, with no live model call. They are also shown automatically, with a note, when the live model service is busy and the question is one of the examples. Generate them while the model is healthy with `python make_cache.py`, read them, and commit `saved_answers/examples.json`.

Deployment on Streamlit Community Cloud: point it at this repo with `app.py` as the entry file, and put the secrets in the app's secrets settings, not in the repo:

```toml
DATABASE_URL = "postgresql://..."
GEMINI_API_KEY = "..."
```

For a public deployment, use the read-only database role described at the end of `schema.sql`, so a leaked connection string cannot change or delete data.

Live demo: https://rag-healthcare-app-dch5dk7mv9geuuc5qbkahp.streamlit.app/ (runs on Streamlit Community Cloud's free tier; if the language-model service is busy, try again in a minute).

## Evaluation

Quality is measured with a golden set of 12 questions (`eval/questions.json`): 10 answerable, 2 deliberately unanswerable (one out-of-domain, one in-domain but not in the documents).

Run it with `python run_eval.py`. Each run writes a Markdown and JSON report to `eval/`.

For each question the harness records:

- **Retrieval hit and gold rank.** Gold chunks are found offline by searching the database for a short phrase that must appear in the right passage. This labels retrieval only. It is not used in the live pipeline.
- **Citation checks.** Whether the answer cites a gold chunk, and whether every `[n]` points to a real retrieved chunk.
- **Refusal.** Whether unanswerable questions are refused.
- **LLM judge.** SUPPORTED / PARTIAL / UNSUPPORTED against the cited text. Same model family as the generator, so it is lenient and noisy; treat it as a flag, not ground truth.
- **Warnings.** For example, gold phrases that match too many chunks (labels too loose).

### What the evaluation found

| Run | Auto-pass | What happened |
|---|---|---|
| Baseline | 9/12 | Failures on Q7, Q8, Q10 |
| After ingestion fix | 11/12 | Q7 and Q8 fixed |
| After `top_k` 5 -> 8 and chunker dedupe | 11/12 | Q10 now retrieved; remaining failure is a judge PARTIAL |

1. **Data cleaning beat retrieval tuning.** Print headers and page footers from the PDFs (timestamps, URLs, "Page x of y") had been chunked as content and were outranking real passages. Stripping them at ingestion fixed two failing questions with no change to the model or the search. Chunks: 120 -> 110.
2. **"Supported" is not "complete".** Q10 ("What is the HIE-CM for?") was judged SUPPORTED while missing the headline function, because the defining chunk mixed two topics (ABHA numbers and the HIE-CM definition), diluting its embedding, and it wasn't in the top 5. The judge checks faithfulness, not coverage. Raising `top_k` to 8 pulled the chunk in (rank 6) and the answer became complete.
3. **Chunker fix.** The last chunk of a page could be a near-duplicate of the previous one. A short tail is now absorbed into the final chunk. Chunks: 110 -> 103.

## Known limitations

- **Q10 still flagged PARTIAL.** The model adds one unsupported detail (revocation notification) beyond the cited text. Fix options: stricter prompt, or a post-generation faithfulness check.
- **Loose gold labels** for Q4 to Q9 (phrases match 4 to 11 chunks). Retrieval hit rate for these questions is therefore optimistic.
- **Small, easy golden set.** 12 questions is enough to catch regressions, not to claim accuracy. Next: add harder cases (multi-chunk answers, near-miss unanswerable, numeric details, paraphrased wording) and an `expected_points` completeness check.
- **No relevance cutoff yet.** On this set, top-1 distance separates answerable (about 0.30 or lower) from the in-domain unanswerable question (0.374), but the sample is too small to set a threshold.
- **Pure vector search.** Questions that quote a heading would likely benefit from hybrid keyword + vector search.

## Setup

You need a Postgres database with the pgvector extension (this project uses Supabase) and a Google AI Studio API key.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env      # then fill in DATABASE_URL and GEMINI_API_KEY
# create the table once: run schema.sql in the Supabase SQL editor (or psql)
python smoke_test.py      # checks the database connection and the Gemini key
python ingest.py          # clean, chunk, embed, load into pgvector
python ask.py "What is a Health Information Provider (HIP) in ABDM?"
streamlit run app.py   # web UI (see "Web UI" below)
python run_eval.py        # writes eval/results-<timestamp>.md and .json
```

## Repo layout

```
app.py             Streamlit web UI
examples.py        the four example questions, shared by the app and make_cache.py
make_cache.py      saves live answers to the examples (saved_answers/examples.json)
ingest.py          clean, chunk, embed, load
ask.py             retrieve and generate with citations, timing and retry logic
run_eval.py        golden-set evaluation
smoke_test.py      checks the database connection and the Gemini key
requirements.txt   runtime dependencies (used by the deployed app)
requirements-dev.txt  full pinned development environment
schema.sql         table and index definition for pgvector
.env.example       environment variables to set (copy to .env)
eval/              questions.json, baseline and run reports, diagnostic scripts
data/              source PDFs and data/README.md (sources)
docs/              architecture.svg and step-by-step build notes (step_1 to step_5)
logs/              per-call latency and cost log (git-ignored)
```

## Roadmap

- Containerise and deploy on Azure or AWS (the demo currently runs on Streamlit Community Cloud)
- Hybrid (keyword + vector) retrieval
- Larger golden set with completeness checks
- Agent step with tracing; model routing and per-request cost caps