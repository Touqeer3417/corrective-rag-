<div align="center">

# Corrective RAG — Company Document Search

**Self-correcting retrieval-augmented generation over your own documents, with authentication, durable indexing and a measurable quality gate.**

<p>
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white"/>
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white"/>
  <img src="https://img.shields.io/badge/React_18-61DAFB?style=flat-square&logo=react&logoColor=black"/>
  <img src="https://img.shields.io/badge/LangGraph-1C3C3C?style=flat-square"/>
  <img src="https://img.shields.io/badge/Qdrant-FF6B6B?style=flat-square"/>
  <img src="https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&logo=postgresql&logoColor=white"/>
  <img src="https://img.shields.io/badge/Redis%20%2B%20RQ-DC382D?style=flat-square&logo=redis&logoColor=white"/>
</p>

</div>

---

## What it does

Users upload PDF / DOCX / TXT / Markdown files and ask questions in a chat. A **Corrective RAG** pipeline
(LangGraph) retrieves candidate passages with hybrid search (dense vectors in Qdrant + BM25, fused with
Reciprocal Rank Fusion), **grades** their relevance, **rewrites the query** and retries when retrieval is poor,
optionally **reranks** with a cross-encoder, and streams a grounded answer with **source citations**
(document + page). When the documents do not contain the answer it says so instead of guessing.

## Architecture

```mermaid
flowchart LR
    U[Browser<br/>React SPA] -->|HTTPS| N[Nginx<br/>static build + /api proxy]
    N --> A[FastAPI API<br/>auth · rate limits · RAG]
    A --> PG[(PostgreSQL<br/>documents · jobs · users)]
    A --> R[(Redis<br/>queue · rate limits · cache · locks)]
    A --> Q[(Qdrant<br/>vectors)]
    A --> S3[(S3-compatible storage<br/>uploads · BM25 index)]
    A -->|enqueue| R
    R --> W[Indexing workers<br/>python -m app.jobs.worker]
    W --> PG
    W --> Q
    W --> S3
    A -->|LLM / embeddings| L[OpenAI · Groq · local]
```

Upload → **validate synchronously** (type, size, content) → store in object storage → record document + job
in PostgreSQL → enqueue in Redis → **worker** parses, chunks, embeds and indexes → status is polled by the UI.
Job state lives in the database, so jobs survive restarts and a recovery sweep re-queues anything that got stuck.

```mermaid
flowchart TD
    Q1[Question] --> H[Hybrid retrieval<br/>dense + BM25 + RRF]
    H --> G{Grade chunks<br/>embedding pre-filter · fast path · 1 batched LLM call}
    G -->|relevant| RR[Rerank]
    G -->|poor| T[Rewrite query] --> H
    G -->|nothing usable| X[Insufficient evidence]
    RR --> P[Prompt builder<br/>retrieved text = untrusted data block]
    P --> LLM[LLM] --> C[Answer + citations]
```

## Quick start

### A. Docker Compose (full stack: PostgreSQL, Redis, Qdrant, MinIO, API, worker, web)

```bash
cp .env.example .env            # fill in SECRET_KEY, BOOTSTRAP_ADMIN_PASSWORD, POSTGRES_PASSWORD,
                                # MINIO_ROOT_PASSWORD and an LLM key (OPENAI_API_KEY or GROQ_API_KEY)
docker compose up --build
```

Open <http://localhost:5173> and sign in with `BOOTSTRAP_ADMIN_USERNAME` / `BOOTSTRAP_ADMIN_PASSWORD`.
Only `127.0.0.1` ports are published (web 5173, API 8000, Qdrant dashboard 6333, MinIO console 9001).

### B. Local development (no Docker)

```bash
# backend  (Python 3.11)
cd backend
python -m venv .venv && .venv/Scripts/activate        # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt                       # exact, hash-pinned versions (API + local ML + test tools)
cp .env.example .env                                  # then edit (LLM key, admin password, ...)
uvicorn app.main:app --reload                         # http://localhost:8000/docs (development only)

# frontend  (Node 20+)
cd frontend
npm ci
npm run dev                                           # http://localhost:5173 ; /api is proxied to :8000
```

Development defaults need no infrastructure: SQLite, local files, embedded Qdrant, and an in-process
indexing thread pool (`JOB_QUEUE_BACKEND=inline`). Set `REDIS_URL` + `JOB_QUEUE_BACKEND=rq` and run
`python -m app.jobs.worker` (Linux/macOS/WSL/Docker — RQ forks) to use the real queue.

> **Upgrading an existing install?** (1) **Stop the old server** and back up `backend/data/` (a copy is all
> you need). (2) On first start the new version runs its Alembic migrations in development; they *adopt* your
> current `crag.db` in place and keep every row (verified on a copy of a real database), and existing uploads
> keep working. (3) Authentication is on by default, so create a login: set `BOOTSTRAP_ADMIN_PASSWORD` in
> `backend/.env`, or run `python -m app.cli users create --username you --role admin`.

## Security model

| Concern | What is implemented |
|---|---|
| Authentication | Username + password (Argon2id) → short-lived JWT bearer token (default 60 min, absolute session cap 12 h). Logout revokes the token; deactivation, role change and password change take effect immediately. No secret is ever shipped to the browser. |
| Authorization | Roles `viewer` (chat, read) < `editor` (+ upload, re-index) < `admin` (+ delete, user management, metrics). Enforced server-side on every endpoint; the UI hides what you cannot do. |
| Abuse / cost | Redis-backed sliding-window rate limits (chat, upload, delete, login per IP **and** per user), body-size limits applied *before* multipart parsing (anonymous uploads are rejected before a byte is read), per-request LLM-call / token / estimated-cost budgets, optional per-user daily token quota, timeouts on LLM, embeddings, Qdrant, Redis and the chat request. |
| Uploads | Allow-listed type, MIME/extension consistency, magic bytes, DOCX structure + zip-bomb checks, text sanity, PDF page cap, sanitised names, validated **before** the 202 response. |
| Prompt injection | Retrieved text is untrusted: sanitised, escaped, wrapped in a per-request boundary block, repeated rules after the context, heuristic flagging (`PROMPT_INJECTION_ACTION=flag\|drop\|off`), strict validation of the grader's JSON. |
| Errors | Clients get `{"detail", "code", "request_id"}`; stack traces and exception text stay in structured server logs (secrets redacted). |
| Transport / browser | Swagger/ReDoc/OpenAPI disabled in production; CORS limited to `CORS_ORIGINS`; trusted hosts; HSTS, CSP, `nosniff`, `frame-ancestors 'none'`. |
| Data safety | A dimension mismatch no longer **silently deletes the whole vector collection**; deletes fail loudly instead of orphaning searchable vectors; no `pickle` is read from Redis or disk. |
| Secrets | Environment variables or Docker/Kubernetes secret files (`SECRETS_DIR`); `.env*` is git-ignored; CI scans for key-shaped strings. |

## Configuration

All settings are validated (see `backend/app/config.py`). Templates: [`backend/.env.example`](backend/.env.example)
(local), [`.env.example`](.env.example) (Compose), [`.env.production.example`](.env.production.example) (production).
With `APP_ENV=production` the process **refuses to start** with an insecure or inconsistent configuration and
prints every problem.

| Variable | Default | Notes |
|---|---|---|
| `APP_ENV` | `development` | `development` \| `test` \| `production` |
| `SECRET_KEY` | — | ≥ 32 random chars in production (signs login tokens) |
| `AUTH_ENABLED` | `true` | `false` = no login screen; every visitor acts as an admin (upload, delete, chat). Refused in production unless `ALLOW_ANONYMOUS_IN_PRODUCTION=true` |
| `ALLOW_ANONYMOUS_IN_PRODUCTION` | `false` | deliberate opt-in for a public, login-free production instance (`/metrics` then needs `METRICS_TOKEN`) |
| `BOOTSTRAP_ADMIN_USERNAME/PASSWORD` | — | creates the first admin if missing; never overwrites |
| `LLM_PROVIDER` | `openai` | `openai` \| `groq` \| `local` |
| `EMBEDDING_PROVIDER` | `openai` | `openai` \| `local` \| `huggingface` (`hashing` = tests/eval only) |
| `RERANKER_ENABLED` | `true` | needs the ML dependency layer |
| `DATABASE_URL` | SQLite file | PostgreSQL required in production |
| `JOB_QUEUE_BACKEND` | `inline` | `rq` required in production |
| `STORAGE_BACKEND` | `local` | `s3` (any S3-compatible) required in production |
| `REDIS_URL` | — | rate limits, queue, cache, locks; required in production |
| `QDRANT_URL` / `QDRANT_HOST` | embedded (dev) | server required in production |
| `CORS_ORIGINS`, `ALLOWED_HOSTS` | localhost / `*` | explicit https origins / hosts in production |
| `RATE_LIMIT_*` | e.g. `20/minute` | chat, upload, delete, login |
| `REQUEST_MAX_*`, `USER_DAILY_TOKEN_LIMIT` | see example | per-request tokens / calls / cost, daily quota |
| `MAX_FILE_SIZE_MB`, `MAX_BATCH_FILES` | `50`, `20` | upload limits |

### Dependencies match the configuration

Python dependencies are layered and hash-pinned: [`requirements/base.lock`](backend/requirements) (API + worker),
`ml.lock` (adds `sentence-transformers`, `torch`, `transformers`), `dev.lock` (tests/lint). The code needs the
ML layer only for `EMBEDDING_PROVIDER=local|huggingface`, `RERANKER_ENABLED=true` or `LLM_PROVIDER=local`;
at startup the app verifies this and exits with a clear message otherwise (previously the lean "production"
requirements lacked `sentence-transformers` while the reranker defaulted to **on**, so every chat request failed).
Docker: `INSTALL_ML=true` builds the ML variant. Regenerate locks with `python scripts/lock_requirements.py`.

## API

Base path `/api/v1`. `Authorization: Bearer <token>` is required except for `/auth/login`, `/health`, `/ready`.

| Method & path | Role | Purpose |
|---|---|---|
| `POST /auth/login` · `/refresh` · `/logout` · `GET /auth/me` | — / any | session handling |
| `GET/POST/PATCH /auth/users`, `POST /auth/change-password` | admin / self | user administration |
| `POST /chat` | viewer | full answer + `citations` + `generation_metadata.usage` |
| `POST /chat/stream` | viewer | SSE: `status`, `token`, `citation`, `metadata`, `error`, `done` |
| `POST /documents/upload`, `/upload-batch` | editor | validate → store → queue; returns `document_id`, `job_id` (HTTP 202; 200 for a duplicate upload) |
| `GET /documents`, `/documents/stats`, `/documents/{id}` | viewer | list (with real `total`), dashboard numbers, status + latest job |
| `POST /documents/{id}/reindex` | editor | retry a failed document |
| `DELETE /documents/{id}` | admin | removes metadata, vectors, BM25 entries and the stored file |
| `GET /health` · `GET /ready` | public | liveness · readiness (**503** until models + dependencies are ready) |
| `GET /system/status` · `/system/stats` | viewer / admin | readiness + queue depth, cache hit rates |
| `GET /metrics` | admin or `METRICS_TOKEN` | Prometheus |

Streaming example: `data: {"type":"token","content":"Employees get "}` … `data: {"type":"citation","data":{"document_name":"hr.pdf","page_number":2,"pages":[2,3],…}}` … `data: {"type":"done"}`.

## Observability

Prometheus metrics (`/metrics`, worker on `WORKER_METRICS_PORT`) and one structured `chat_completed` log line per
request: per-stage latency (`dense`, `sparse`, `retrieval`, `grading`, `query_transform`, `rerank`,
`generation`, `generation_ttft`), LLM tokens and **estimated** cost per stage/model (price table + env override;
unknown models report `null`, never an invented number), errors by stage, cache hit/miss per layer, rate-limit
rejections, auth events, prompt-injection flags, ingestion outcomes/durations, queue depth, workers, documents
by status. Each chat response also carries its own `usage` summary.

## Testing, CI and RAG evaluation

```bash
cd backend  && pytest                                   # API, auth, rate limit, errors, jobs/recovery, storage, eval harness
cd backend  && python -m evals.run && python -m evals.check_regression   # RAG quality gate
cd frontend && npm run typecheck && npm test && npm run build
python scripts/validate_deploy_config.py                # compose / nginx / lockfile / env validation
python scripts/check_repo_hygiene.py                    # no bytecode, no .env, no secrets
```

GitHub Actions (`.github/workflows/ci.yml`) runs all of the above plus `docker compose config`, a real `nginx -t`
and image builds. **RAG evaluation** ([`backend/evals`](backend/evals/README.md)): 46 questions over a 9-document
corpus (factoid, paraphrase, numeric, multi-document, page-specific, unanswerable, prompt-injection) measuring
Recall@K / hit-rate / MRR, citation precision/recall/page accuracy, answer accuracy, abstention accuracy and
faithfulness. The CI gate runs *offline and deterministically* (hashing embedder + extractive LLM) and fails
the build when a metric drops below `baseline.json` (or a hard floor). It protects retrieval, chunking, citation
and prompt plumbing; **real-LLM faithfulness** is measured with `python -m evals.run --llm live --judge llm`
(manual / weekly workflow, costs API credits).

## Deployment

See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md): production Compose stack (only the proxy is published, Docker
secrets, internal data network, TLS), Vercel option, migrations, backups, scaling, alerts and a runbook.

## Project structure

```
backend/app/
  api/            routers (auth, chat, documents, health), middleware, error handlers
  core/           config helpers: auth, rate limiting, budgets, cache, metrics, tracing, locks, lifecycle
  db/             SQLAlchemy models + Alembic helpers        backend/alembic/  migrations
  ingestion/      loaders, cleaner, chunker (page-exact for PDFs)
  jobs/           queue (RQ / inline), tasks, worker, recovery sweep
  rag/            LangGraph graph, nodes, prompt builder (injection hardening), LLM providers
  retrieval/      embeddings, dense, BM25 (shared index), hybrid RRF, reranker
  services/       chat, upload, ingestion, documents          storage/  stores (SQL, S3/local, Qdrant)
backend/evals/    dataset, corpus builder, metrics, runner, regression gate
backend/tests/    unit · api · integration · evals
frontend/src/     pages · components (upload/, ErrorBoundary, Toast, …) · services (one API client) · stores · hooks
frontend/nginx/   production Nginx templates (HTTP / HTTPS)        scripts/   validators, lock tooling
```

## Known limitations

* BM25 is rebuilt in memory from a shared JSON index on every write: fine for tens of thousands of chunks, not millions.
* `rank-bm25`'s Okapi IDF is ≤ 0 for terms present in half or more of a **1–2 chunk** corpus, so BM25 contributes nothing there (dense search still works).
* RQ workers need a POSIX OS (Docker/Linux/WSL); on Windows use `JOB_QUEUE_BACKEND=inline` for development.
* Behind `docker compose --scale backend=N`, Nginx resolves `backend` once at start; use an external load balancer for multiple API replicas.
* Redis, PostgreSQL, S3 and Docker paths are covered by `fakeredis`, SQLite, `moto` and static/CI validation in this repository's tests; run the CI pipeline (or the live evaluation) against your own infrastructure before relying on them.

## License

MIT
