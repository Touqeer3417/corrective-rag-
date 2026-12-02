# Deployment & operations

Single-host production with Docker Compose (`docker-compose.prod.yml`). The same images work on Kubernetes /
ECS / Nomad — the app is configured purely through environment variables and secret files.

```


Internet ──443/80──▶ proxy (Nginx: SPA + /api)  ──▶ backend (API)  ┐
                         │ app network                              ├─▶ postgres ┐
                         └──────────────────────▶ worker (RQ)  ─────┤   redis    ├ internal network
                                                                     └─▶ qdrant   │ (no outside route,
                                                                         minio/S3 ┘  no published ports)
```

## 1. Prerequisites

* Docker Engine 24+ with Compose v2, a DNS name pointing at the host, ports 80/443 open.
* A TLS certificate chain + key (Let's Encrypt, your CA, …). If a load balancer terminates TLS instead, build the
  proxy with `NGINX_CONF=http` and skip the `deploy/certs` mount.
* An LLM key (OpenAI or Groq) — or the local ML image (`INSTALL_ML=true`, see below).

## 2. Configuration

```bash
cp .env.production.example .env.production        # non-secret settings; edit PUBLIC_HOST, CORS_ORIGINS, ...
mkdir -p secrets deploy/certs && chmod 700 secrets
```

### Secrets

Each secret is one file in `./secrets` (git-ignored) mounted at `/run/secrets/<name>`; the backend reads them
automatically (`SECRETS_DIR`). **Nothing secret goes in `.env.production`, in the image or in the frontend.**

| File | Content |
|---|---|
| `secret_key` | `python -c "import secrets; print(secrets.token_urlsafe(48))"` — signs login tokens (rotating it signs everyone out) |
| `postgres_password` | random password for the `crag` DB user |
| `database_url` | `postgresql://crag:<postgres_password>@postgres:5432/crag` |
| `redis_password` | random password |
| `redis_url` | `redis://:<redis_password>@redis:6379/0` |
| `qdrant_api_key` | random token (also protects Qdrant) |
| `s3_access_key_id`, `s3_secret_access_key` | managed bucket key **scoped to one bucket**, or MinIO root creds for the `local-s3` profile |
| `openai_api_key`, `groq_api_key` | provider keys; create an **empty file** for a provider you do not use |
| `bootstrap_admin_password` | ≥ 12 chars; used once to create the first admin |
| `metrics_token` | bearer token for the Prometheus scraper |

TLS: place `fullchain.pem` and `privkey.pem` in `deploy/certs/` (git-ignored).

Validate before starting: `python scripts/validate_deploy_config.py` (also checks that `.env.production.example`
is itself a valid production configuration) and `docker compose -f docker-compose.prod.yml --env-file .env.production config`.

## 3. Start

```bash
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --build
# self-hosted S3 instead of a managed bucket:  ... --profile local-s3 up -d --build
```

Order (enforced by health checks): postgres/redis/qdrant → `migrate` (one-shot `alembic upgrade head`) →
`backend` (becomes healthy when `/api/v1/ready` is 200, i.e. models are loaded **and** every dependency answers) →
`worker`, `proxy`. The backend refuses to start with an unsafe configuration and logs every problem.

First admin: created from `bootstrap_admin_password` at first start. More users:

```bash
docker compose -f docker-compose.prod.yml run --rm backend python -m app.cli users create --username alice --role editor
```

### Image variants

* **Lean** (`INSTALL_ML=false`, default): OpenAI/Groq models, `RERANKER_ENABLED=false`.
* **ML** (`INSTALL_ML=true`): adds `sentence-transformers`/`torch`/`transformers` for `EMBEDDING_PROVIDER=local`
  and/or `RERANKER_ENABLED=true`. Use `TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu` for a much smaller
  CPU-only torch. The app verifies the installed packages against the configuration at startup.

## 4. Alternative: frontend on Vercel

`frontend/vercel.json` provides SPA rewrites, caching and security headers. Set `VITE_API_URL=https://api.example.com/api/v1`
as a build variable (public; never a secret), add the Vercel origin to the backend's `CORS_ORIGINS`, and add the API
origin to `connect-src` in `vercel.json`. Same-origin hosting (the Nginx image) is simpler and needs no CORS.

### Public instance without login (optional)

Set `AUTH_ENABLED=false` **and** `ALLOW_ANONYMOUS_IN_PRODUCTION=true` on the backend. The frontend then opens straight
into the app with no login screen. Every visitor acts as an admin: anyone with the URL can upload, **delete** and chat,
and spends your LLM budget. What still applies: per-IP rate limits (anonymous callers are keyed by client IP; behind a
proxy set `FORWARDED_ALLOW_IPS` so that is the real visitor IP) and `USER_DAILY_TOKEN_LIMIT`, which all anonymous
visitors share as one daily budget. `/metrics` stays closed (use `METRICS_TOKEN`). Without the opt-in the backend refuses
to start with `AUTH_ENABLED=false` in production.

## 5. Upgrades and migrations

* Schema changes are Alembic migrations in `backend/alembic/versions` — additive, idempotent and never destructive
  (the baseline *adopts* an existing `documents` table; a downgrade that would drop it is refused).
* Production does **not** migrate automatically: `docker compose ... up -d --build` re-runs the `migrate` service
  before the new API starts. Roll back the app by re-deploying the previous image (migrations are additive).
* **Moving from the old SQLite/local layout:** `python -m app.cli db copy-from-sqlite --source sqlite:///./data/sqlite/crag.db`
  (idempotent copy into the configured PostgreSQL) and, for S3, `python -m app.cli storage push-local`
  (copies uploads and the legacy BM25 JSON; never pickles). Vectors live in Qdrant and are unaffected.
* **Changing the embedding model/dimension:** the app refuses to touch an existing collection (the old code deleted it).
  Point `QDRANT_COLLECTION` at a new name, then re-index (`python -m app.cli jobs requeue --document-id …` per document,
  or re-upload).

## 6. Scaling

* **Workers**: `docker compose ... up -d --scale worker=3`. They coordinate through Redis; RQ's unique job ids and the
  database claim make duplicate delivery harmless. Index writes are serialized by a Redis lock.
* **API replicas**: stateless (state is in Postgres/Redis/Qdrant/S3); every replica sees BM25 changes within
  `BM25_REFRESH_INTERVAL_SECONDS`. Put an external load balancer in front (Nginx here resolves `backend` once at start).
* Route traffic on `/api/v1/ready` (503 until warm), not on `/health`.

## 7. Observability & alerts

Scrape `GET /metrics` on the API (bearer `metrics_token`, not exposed by the public proxy) and the worker (`WORKER_METRICS_PORT`).
Suggested alerts:

| Signal | Query / condition |
|---|---|
| API errors | `sum(rate(crag_http_requests_total{status=~"5.."}[5m])) / sum(rate(crag_http_requests_total[5m])) > 0.02` |
| Chat latency | `histogram_quantile(0.95, sum(rate(crag_chat_duration_seconds_bucket[5m])) by (le)) > 20` |
| Indexing backlog | `crag_ingestion_queue_depth > 20` for 10 min, or `crag_ingestion_workers == 0` with depth > 0 |
| Indexing failures | `increase(crag_ingestion_jobs_total{outcome="failed"}[1h]) > 0`, `crag_documents{status="error"} > 0` |
| Upstream trouble | `increase(crag_pipeline_errors_total[10m])` by `stage`; `crag_llm_requests_total{outcome="error"}` |
| Spend | `increase(crag_llm_cost_usd_total[1d])` (estimate; set `LLM_PRICE_*` if your model is not in the table) |
| Abuse | `rate(crag_rate_limit_rejections_total[5m])`, `rate(crag_auth_events_total{event="login_failure"}[5m])` |
| Cache | hit rate = `sum(rate(crag_cache_requests_total{result="hit"}[1h])) by (layer) / sum(rate(crag_cache_requests_total[1h])) by (layer)` |
| Redis degraded | `increase(crag_rate_limit_backend_errors_total[5m]) > 0` (limiter fell back to per-process counters) |

Logs are JSON lines on stdout with `request_id`, `user_id`, route and latency; secrets are redacted.
A user-reported problem: ask for the `reference` shown in the UI (the `request_id`) and search the logs.

## 8. Backups

* **PostgreSQL** (`documents`, `ingestion_jobs`, `users`): `docker compose exec postgres pg_dump -U crag crag | gzip > crag-$(date +%F).sql.gz`, or managed snapshots.
* **Object storage** (originals + BM25 index): enable bucket versioning / replication. The originals are the source of truth: everything else can be rebuilt by re-indexing.
* **Qdrant**: periodic snapshots (`POST /collections/company_documents/snapshots`) or the volume.
* Redis holds the queue and rate-limit counters only; losing it loses queued job *messages*, which the recovery sweep re-creates from the database.

## 9. Runbook

| Symptom | Check / action |
|---|---|
| `/ready` is 503 | `curl -s https://host/api/v1/ready` lists `database`, `redis`, `queue`, `object_store`, `vector_store`, `models` as `ok / failed / pending`. `models: pending` = still warming up (first start downloads local models); `failed` → see logs. |
| Documents stay `pending` | No worker running (`crag_ingestion_workers == 0`; the dashboard shows a banner) or Redis down. The recovery sweep re-queues orphaned documents every `MAINTENANCE_INTERVAL_SECONDS`; run it now: `python -m app.cli jobs recover`. |
| Document stuck in `processing` | A worker died. After `INGEST_STALE_AFTER_SECONDS` (35 min) the sweep re-queues it (or marks `error` after `INGEST_MAX_ATTEMPTS`). |
| Document in `error` | The UI shows the reason; fix the file and use **Retry** (or `POST /documents/{id}/reindex`). |
| Delete returned 503 | Qdrant/BM25 cleanup failed; the document is `deleting` and nothing is orphaned — retry the delete. |
| Everyone logged out | `secret_key` changed, or the 12 h session cap passed. |
| Locked out of the admin | `python -m app.cli users set-password --username admin` (or create another admin). |
| 429 from chat | per-user rate limit or daily token quota (`USER_DAILY_TOKEN_LIMIT`); the response says which and how long to wait. |
| Cost spike | `crag_llm_cost_usd_total` by stage/model; tighten `REQUEST_MAX_TOKENS`, `REQUEST_MAX_COST_USD`, `USER_DAILY_TOKEN_LIMIT`. |

## 10. What has and has not been verified

Verified in this repository (see the CI workflow): the full backend test-suite (auth, rate limiting, error handling,
upload validation, durable indexing with retries and recovery, RQ against `fakeredis`, S3 against `moto`, migrations
on a legacy SQLite schema), the RAG regression gate, frontend type-check/tests/production build, and static validation of
the Compose files, Nginx templates, lockfiles and environment templates. CI additionally runs `docker compose config`,
`nginx -t` (HTTP and HTTPS) and builds both images.

**Not exercised by these tests** (needs your infrastructure): a real PostgreSQL server (SQLAlchemy/psycopg code paths and
the migrations are dialect-aware but were run on SQLite), a real Redis server, a real Qdrant server, a real S3/MinIO
endpoint, TLS certificates, and live LLM/embedding providers. Run the CI pipeline plus a smoke test (login → upload →
indexed → chat) on staging before production, and `python -m evals.run --llm live --judge llm` with your models.
