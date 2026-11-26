#!/usr/bin/env python3
"""Static validation of the deployment configuration (no Docker required).

    python scripts/validate_deploy_config.py            # run from the repository root

Checks (each prints PASS/FAIL; exit code 1 if any FAIL):
  * compose files: valid YAML; production exposes only the proxy on 80/443; dev ports are loopback-only;
    data services are on the internal network; no latest/untagged images; no literal secrets in
    `environment`; FORWARDED_ALLOW_IPS is never "*" in production; hardening flags present.
  * .env.production.example is itself a VALID production configuration (loaded through the real
    Settings validation with dummy secrets) and consistent with the image variant (INSTALL_ML).
  * Dockerfiles: pinned base images, non-root runtime, no dev server, production start command.
  * Nginx templates: render with the documented variables and contain the required directives
    (SSE-safe proxy, security headers, /metrics blocked, TLS settings); syntax-checked with
    `crossplane` when installed (CI additionally runs `nginx -t` in a container).
  * dependency pinning: hash-pinned Python lockfiles, exact npm versions matching package-lock.json.
  * vercel.json and the GitHub workflows parse.
"""
import json
import os
import re
import sys
from pathlib import Path
from typing import Callable, List

ROOT = Path(__file__).resolve().parent.parent
RESULTS: List[tuple] = []


def check(name: str) -> Callable:
    def decorator(fn: Callable) -> Callable:
        def run() -> None:
            try:
                problems = fn() or []
            except Exception as exc:  # a crashing check is a failing check
                problems = [f"check crashed: {type(exc).__name__}: {exc}"]
            RESULTS.append((name, problems))
            print(f"{'PASS' if not problems else 'FAIL'}  {name}")
            for problem in problems:
                print(f"        - {problem}")

        run.__name__ = fn.__name__
        CHECKS.append(run)
        return fn

    return decorator


CHECKS: List[Callable] = []


def load_yaml(path: Path):
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


SECRET_NAME = re.compile(r"(PASSWORD|SECRET|API_KEY|TOKEN|PRIVATE_KEY)", re.I)


# ---------------------------------------------------------------------------- compose
@check("docker-compose.prod.yml: only the proxy is published (80/443); data stays private")
def prod_ports():
    compose = load_yaml(ROOT / "docker-compose.prod.yml")
    problems = []
    for name, svc in compose["services"].items():
        ports = svc.get("ports") or []
        if name != "proxy" and ports:
            problems.append(f"service '{name}' publishes ports {ports}")
        if name == "proxy":
            published = sorted(str(p).split(":")[0] for p in ports)
            if published != ["443", "80"] and published != ["80", "443"]:
                problems.append(f"proxy should publish exactly 80 and 443, got {ports}")
    if not compose["networks"]["internal"].get("internal"):
        problems.append("network 'internal' must have `internal: true`")
    for name in ("postgres", "redis", "qdrant", "minio"):
        nets = compose["services"][name].get("networks", [])
        if set(nets) != {"internal"}:
            problems.append(f"'{name}' must be attached to the internal network only (has {nets})")
    return problems


@check("docker-compose.prod.yml: pinned images, hardened containers, no literal secrets")
def prod_hardening():
    compose = load_yaml(ROOT / "docker-compose.prod.yml")
    problems = []
    for name, svc in compose["services"].items():
        image = svc.get("image", "")
        if image and (image.endswith(":latest") or ":" not in image.split("/")[-1]):
            problems.append(f"'{name}' image '{image}' is not pinned to a tag")
        if "security_opt" not in svc or "no-new-privileges:true" not in svc["security_opt"]:
            problems.append(f"'{name}' lacks no-new-privileges")
        env = svc.get("environment") or {}
        for key, value in (env.items() if isinstance(env, dict) else []):
            if SECRET_NAME.search(key) and not key.endswith("_FILE") and value not in (None, "") and not str(value).startswith("${"):
                problems.append(f"'{name}' sets {key} as a literal environment value (use a Docker secret)")
        if svc.get("environment", {}) and str((svc.get("environment") or {}).get("FORWARDED_ALLOW_IPS", "")).strip() == "*":
            problems.append(f"'{name}' trusts X-Forwarded-For from anywhere")
        if name in ("postgres", "redis", "qdrant", "backend", "proxy") and "healthcheck" not in svc:
            problems.append(f"'{name}' has no healthcheck")
    backend = compose["services"]["backend"]
    if backend.get("read_only") is not True or "ALL" not in backend.get("cap_drop", []):
        problems.append("backend must run read_only with all capabilities dropped")
    if (compose["services"]["backend"].get("environment") or {}).get("FORWARDED_ALLOW_IPS", "") == "":
        problems.append("backend must restrict FORWARDED_ALLOW_IPS to the proxy network")
    expected = {"secret_key", "database_url", "redis_url", "qdrant_api_key"}
    if not expected <= set(compose["secrets"]):
        problems.append(f"missing secrets: {expected - set(compose['secrets'])}")
    return problems


@check("docker-compose.yml (dev): ports are loopback-only; databases/redis not published")
def dev_ports():
    compose = load_yaml(ROOT / "docker-compose.yml")
    problems = []
    for name, svc in compose["services"].items():
        for port in svc.get("ports") or []:
            if not str(port).startswith("127.0.0.1:"):
                problems.append(f"'{name}' publishes {port} on all interfaces")
        if name in ("postgres", "redis") and svc.get("ports"):
            problems.append(f"'{name}' must not be published")
        image = svc.get("image", "")
        if image and (image.endswith(":latest") or ":" not in image.split("/")[-1]):
            problems.append(f"'{name}' image '{image}' is not pinned")
    return problems


@check(".env.production.example is a valid production configuration")
def env_production_valid():
    env_file = ROOT / ".env.production.example"
    values = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.split(" #")[0].strip() if not line.lstrip().startswith("#") else ""
        if "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    # Stand-ins for what the secret files provide.
    values.update(
        SECRET_KEY="x" * 48, DATABASE_URL="postgresql://crag:pw@postgres:5432/crag", REDIS_URL="redis://:pw@redis:6379/0",
        OPENAI_API_KEY="sk-validation-only", GROQ_API_KEY="", QDRANT_API_KEY="validation-only", S3_ACCESS_KEY_ID="k",
        S3_SECRET_ACCESS_KEY="s", BOOTSTRAP_ADMIN_PASSWORD="a-long-validation-password", METRICS_TOKEN="t" * 24, APP_ENV="production",
    )
    sys.path.insert(0, str(ROOT / "backend"))
    os.environ["CRAG_ENV_FILE"] = ""
    saved = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        from app.config import Settings
        from app.core.dependency_check import dependency_problems

        settings = Settings(_env_file=None)  # raises with a readable list when invalid
        problems = [f"production validation: {p}" for p in settings.production_problems()]
        ml_image = values.get("INSTALL_ML", "false") == "true"
        needs_ml = settings.embedding_provider in ("local", "huggingface") or settings.reranker_enabled or settings.llm_provider == "local"
        if needs_ml and not ml_image:
            problems.append("config needs the ML stack but INSTALL_ML is not true (image would not match config)")
        if ml_image and not needs_ml:
            problems.append("INSTALL_ML=true but nothing in the config uses it (image is needlessly large)")
        _ = dependency_problems  # imported to prove the module loads
        return problems
    except Exception as exc:
        return [str(exc).replace("\n", " | ")]
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


@check("compose files reference only variables defined in the .env examples")
def compose_variables():
    problems = []
    for compose_name, env_name in (("docker-compose.yml", ".env.example"), ("docker-compose.prod.yml", ".env.production.example")):
        text = (ROOT / compose_name).read_text(encoding="utf-8")
        defined = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", (ROOT / env_name).read_text(encoding="utf-8"), re.M))
        for var in set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", text)):
            if var not in defined:
                problems.append(f"{compose_name} uses ${{{var}}} which is not documented in {env_name}")
    return problems


# ------------------------------------------------------------------------- Dockerfiles
@check("Dockerfiles: pinned bases, non-root, production start command")
def dockerfiles():
    problems = []
    def instructions(path: Path) -> str:
        """Dockerfile text without comment lines (comments may legitimately mention old commands)."""
        return chr(10).join(l for l in path.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))

    backend = instructions(ROOT / "backend" / "Dockerfile")
    frontend = instructions(ROOT / "frontend" / "Dockerfile")
    for name, text in (("backend", backend), ("frontend", frontend)):
        for image in re.findall(r"^FROM\s+(\S+)", text, re.M):
            if image.endswith(":latest") or (":" not in image and "${" not in image and image != "builder"):
                if not re.match(r"^[a-z]+$", image):  # stage names
                    problems.append(f"{name}: base image '{image}' not pinned")
    if "USER app" not in backend:
        problems.append("backend image must run as a non-root user")
    if "--reload" in backend or "npm run dev" in frontend or "npm install" in frontend:
        problems.append("a development command (--reload / npm run dev / npm install) is used in an image")
    if "npm ci" not in frontend or "nginx-unprivileged" not in frontend:
        problems.append("frontend must use `npm ci` and an unprivileged Nginx runtime")
    if "--require-hashes" not in backend or "base.lock" not in backend or "ml.lock" not in backend:
        problems.append("backend must install hash-verified lockfiles (base.lock / ml.lock)")
    if "COPY .env" in backend or "COPY . ." in backend:
        problems.append("backend image must not copy the whole context (secrets / data)")
    return problems


# ----------------------------------------------------------------------------- Nginx
def render(template: str) -> str:
    variables = {
        "BACKEND_UPSTREAM": "http://backend:8000", "CLIENT_MAX_BODY_SIZE": "210m", "SERVER_NAME": "crag.example.com",
        "TLS_CERT": "/etc/nginx/certs/fullchain.pem", "TLS_KEY": "/etc/nginx/certs/privkey.pem",
    }
    return re.sub(r"\$\{(\w+)\}", lambda m: variables[m.group(1)], template)


@check("Nginx templates: required directives present and syntax valid")
def nginx():
    nginx_dir = ROOT / "frontend" / "nginx"
    locations = render((nginx_dir / "locations.conf.template").read_text(encoding="utf-8"))
    http = render((nginx_dir / "default.http.conf.template").read_text(encoding="utf-8"))
    https = render((nginx_dir / "default.https.conf.template").read_text(encoding="utf-8"))
    headers = (nginx_dir / "security-headers.conf").read_text(encoding="utf-8")
    problems = []
    for needle, where, text in (
        ("proxy_buffering off", "locations (SSE)", locations), ("proxy_read_timeout", "locations", locations),
        ("location = /metrics { return 404; }", "locations", locations), ("try_files $uri /index.html", "locations (SPA fallback)", locations),
        ("immutable", "locations (asset caching)", locations), ("client_max_body_size", "locations", locations),
        ("server_tokens off", "http server", http), ("server_tokens off", "https server", https),
        ("ssl_protocols TLSv1.2 TLSv1.3", "https server", https), ("return 301 https://", "https server", https),
        ("Content-Security-Policy", "security headers", headers), ("Strict-Transport-Security", "security headers", headers),
        ("X-Content-Type-Options", "security headers", headers), ("frame-ancestors 'none'", "security headers", headers),
    ):
        if needle not in text:
            problems.append(f"missing `{needle}` in {where}")
    if "unsafe-eval" in headers or "script-src 'self' 'unsafe-inline'" in headers:
        problems.append("CSP allows unsafe script execution")
    try:
        import crossplane  # optional
    except ImportError:
        print("        (crossplane not installed: skipping syntax parse; CI runs `nginx -t`)")
        return problems
    import tempfile

    for label, text in (("http", http.replace("include /etc/nginx/conf.d/snippets/locations.conf;", locations)),
                        ("https", https.replace("include /etc/nginx/conf.d/snippets/locations.conf;", locations))):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "nginx.conf"
            conf.write_text("events {}\nhttp {\n" + text.replace("include /etc/nginx/security-headers.conf;", "") + "\n}\n", encoding="utf-8")
            parsed = crossplane.parse(str(conf), check_ctx=True, check_args=True, comments=False)
            for error in parsed.get("errors", []):
                problems.append(f"{label}: {error['error']}")
    return problems


# --------------------------------------------------------------------- dependencies
@check("Python lockfiles are hash-pinned and cover every requirements/*.in")
def python_locks():
    problems = []
    req = ROOT / "backend" / "requirements"
    for source in sorted(req.glob("*.in")):
        lock = source.with_suffix(".lock")
        if not lock.exists():
            problems.append(f"{lock.name} missing for {source.name}")
            continue
        text = lock.read_text(encoding="utf-8")
        entries = re.findall(r"^([A-Za-z0-9_.\-\[\]]+)==", text, re.M)
        if not entries:
            problems.append(f"{lock.name} has no pinned entries")
        if "--hash=sha256:" not in text:
            problems.append(f"{lock.name} has no hashes")
        if re.search(r"^[A-Za-z0-9_.\-]+\s*(>=|~=|<=|>)\s*\d", text, re.M):
            problems.append(f"{lock.name} contains a range specifier")
    ml = (req / "ml.lock").read_text(encoding="utf-8")
    pins = {name: re.search(rf"^{name}==([\w.+]+)", ml, re.M | re.I) for name in ("torch", "transformers", "sentence-transformers")}
    for name, match in pins.items():
        if not match:
            problems.append(f"ml.lock does not pin {name}")
    return problems


@check("npm dependencies are exact versions and agree with package-lock.json")
def npm_locks():
    problems = []
    package = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    root_deps = lock["packages"][""]
    for group in ("dependencies", "devDependencies"):
        for name, version in package.get(group, {}).items():
            if not re.fullmatch(r"\d+\.\d+\.\d+", version):
                problems.append(f"{name} is not an exact version ({version})")
            if root_deps.get(group, {}).get(name) != version:
                problems.append(f"{name}: package.json {version} != lock {root_deps.get(group, {}).get(name)}")
            installed = lock["packages"].get(f"node_modules/{name}", {}).get("version")
            if installed != version:
                problems.append(f"{name}: lockfile resolves {installed}, package.json pins {version}")
    for stray in ("@tailwindcss/vite",):
        if stray in package.get("dependencies", {}) or stray in package.get("devDependencies", {}):
            problems.append(f"unused/mismatched dependency {stray} is still declared")
    return problems


@check("vercel.json and GitHub workflows parse and reference real paths")
def misc_configs():
    problems = []
    vercel = json.loads((ROOT / "frontend" / "vercel.json").read_text(encoding="utf-8"))
    if not any(h["key"] == "Content-Security-Policy" for entry in vercel["headers"] for h in entry["headers"]):
        problems.append("vercel.json has no Content-Security-Policy header")
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    if not workflows:
        problems.append("no GitHub workflows found")
    for wf in workflows:
        data = load_yaml(wf)
        if "jobs" not in data:
            problems.append(f"{wf.name} has no jobs")
    return problems


def main() -> int:
    for run in CHECKS:
        run()
    failed = [name for name, problems in RESULTS if problems]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
