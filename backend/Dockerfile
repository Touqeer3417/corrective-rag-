# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Backend image (API, indexing worker and migration job all use it).
#
#   Lean (default; OpenAI/Groq models, no reranker):
#       docker build -t crag-backend ./backend
#   With the local ML stack (sentence-transformers + CrossEncoder reranker / local embeddings):
#       docker build -t crag-backend-ml --build-arg INSTALL_ML=true ./backend
#       (add --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu for a much smaller CPU-only torch)
#
# The image's contents MUST match the runtime configuration: the app refuses to start (and says why)
# when e.g. RERANKER_ENABLED=true but sentence-transformers is not installed.
# Dependencies come from the hash-pinned lockfiles in requirements/.
# ---------------------------------------------------------------------------
ARG PYTHON_VERSION=3.11

# ---- builder: resolve nothing, just install the locked set ------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
ARG INSTALL_ML=false
ARG TORCH_INDEX_URL=
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
WORKDIR /build
COPY requirements/ requirements/

# --require-hashes: every wheel is verified against the lockfile (supply-chain integrity).
RUN set -eux; \
    if [ "$INSTALL_ML" = "true" ]; then \
        if [ -n "$TORCH_INDEX_URL" ]; then \
            TORCH_VERSION="$(sed -n 's/^torch==\([0-9][0-9.]*\).*/\1/p' requirements/ml.lock | head -n1)"; \
            pip install --index-url "$TORCH_INDEX_URL" "torch==${TORCH_VERSION}"; \
        fi; \
        pip install --require-hashes -r requirements/ml.lock; \
    else \
        pip install --require-hashes -r requirements/base.lock; \
    fi

# ---- runtime -----------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app \
    HF_HOME=/app/data/huggingface

# Non-root user with a fixed uid so volume permissions are predictable.
RUN groupadd --system --gid 10001 app \
 && useradd  --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app app/ app/
COPY --chown=app:app alembic/ alembic/
COPY --chown=app:app alembic.ini ./
RUN mkdir -p /app/data && chown app:app /app/data

USER app
EXPOSE 8000

# Liveness only (cheap). Orchestrators should route traffic on /api/v1/ready.
HEALTHCHECK --interval=15s --timeout=5s --start-period=90s --retries=5 \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3).status == 200 else 1)"

# Behind Nginx: trust X-Forwarded-* only from the proxy network (FORWARDED_ALLOW_IPS, a comma separated
# list of IPs/CIDRs; defaults to 127.0.0.1 so a directly exposed container cannot be IP-spoofed).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header"]
