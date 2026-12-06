# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Production image for the SPA: optimized static build served by Nginx.
# (The previous image ran `npm run dev` - the Vite development server.)
#
#   docker build -t crag-frontend --build-arg NGINX_CONF=http  ./frontend   # HTTP only (TLS terminated upstream)
#   docker build -t crag-frontend --build-arg NGINX_CONF=https ./frontend   # terminates TLS itself
# ---------------------------------------------------------------------------

# ---- 1. build ---------------------------------------------------------------
FROM node:25-alpine AS build
WORKDIR /app

# Dependency layer: cached until package.json / the lockfile change.
# `npm ci` installs EXACTLY what package-lock.json pins (and fails if it disagrees with package.json).
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY . .
# Same-origin by default: Nginx proxies /api to the backend, so the bundle needs no API origin and
# no CORS. Only override for a split deployment. NEVER pass secrets here: VITE_* ends up in public JS.
ARG VITE_API_URL=/api/v1
ENV VITE_API_URL=${VITE_API_URL}
RUN npm run build

# ---- 2. runtime -------------------------------------------------------------
FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime

ARG NGINX_CONF=http
COPY nginx/security-headers.conf /etc/nginx/security-headers.conf
COPY nginx/default.${NGINX_CONF}.conf.template /etc/nginx/templates/default.conf.template
COPY nginx/locations.conf.template /etc/nginx/templates/snippets/locations.conf.template
COPY --from=build /app/dist /usr/share/nginx/html

# Rendered by the image's entrypoint (envsubst) at container start.
ENV BACKEND_UPSTREAM=http://backend:8000 \
    CLIENT_MAX_BODY_SIZE=210m \
    SERVER_NAME=_ \
    NGINX_ENVSUBST_FILTER=^(BACKEND_UPSTREAM|CLIENT_MAX_BODY_SIZE|SERVER_NAME|TLS_CERT|TLS_KEY)$

EXPOSE 8080 8443
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
# runs as the unprivileged `nginx` user (uid 101) from the base image
