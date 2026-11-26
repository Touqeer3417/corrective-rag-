#!/usr/bin/env python3
"""Fail when the repository tracks things that must never be committed.

    python scripts/check_repo_hygiene.py

Looks at everything Git would commit (tracked files + untracked files that are not ignored):
  * Python bytecode / __pycache__ directories
  * environment files other than the *.example templates
  * runtime data (uploads, databases, vector/BM25 indexes), private keys and certificates
  * key-shaped strings (OpenAI / Groq / AWS / GitHub / Slack / private-key blocks) inside text files
  * a .gitignore that is not clean UTF-8 or repeats entries
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_PATH = [
    (re.compile(r"(^|/)__pycache__/"), "Python bytecode cache"),
    (re.compile(r"\.py[co]$"), "Python bytecode"),
    (re.compile(r"(^|/)(backend/)?data/"), "runtime data directory"),
    (re.compile(r"\.(pem|key|p12|pfx)$"), "private key / certificate"),
    (re.compile(r"(^|/)secrets/"), "secrets directory"),
    (re.compile(r"\.(sqlite3?|db)$"), "database file"),
    (re.compile(r"(^|/)node_modules/"), "node_modules"),
    (re.compile(r"(^|/)(\.venv|venv)/"), "virtualenv"),
]

SECRET_PATTERNS = [
    (re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{32,}"), "OpenAI-style API key"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{32,}"), "Groq API key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key id"),
    (re.compile(r"\bghp_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "Slack token"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "private key block"),
]
# Obvious placeholders such as gsk_xxxxxxxx... are not secrets.
PLACEHOLDER = re.compile(r"(x{8,}|X{8,}|\.{3}|<[^>]+>|your[-_]|example|placeholder|changeme)", re.I)

SKIP_CONTENT = {".lock", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".pdf", ".docx"}
SKIP_NAMES = {"package-lock.json"}


def is_env_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (name == ".env" or name.startswith(".env.") or name.endswith(".env")) and not name.endswith(".example")


def tracked_files() -> list:
    """Everything `git add -A` would commit: tracked files plus untracked-but-not-ignored ones."""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def main() -> int:
    problems = []
    for path in tracked_files():
        if is_env_file(path):
            problems.append(f"{path}: environment file (only *.example templates may be committed)")
        for pattern, label in FORBIDDEN_PATH:
            if pattern.search(path):
                problems.append(f"{path}: {label}")
        file = ROOT / path
        if file.suffix in SKIP_CONTENT or file.name in SKIP_NAMES or not file.is_file() or file.stat().st_size > 2_000_000:
            continue
        try:
            text = file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary
        for pattern, label in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                if not PLACEHOLDER.search(match.group(0)):
                    line = text.count("\n", 0, match.start()) + 1
                    problems.append(f"{path}:{line}: looks like a {label}")

    gitignore = ROOT / ".gitignore"
    raw = gitignore.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        problems.append(".gitignore: starts with a UTF-8 BOM")
    try:
        lines = [l.strip() for l in raw.decode("utf-8").splitlines() if l.strip() and not l.strip().startswith("#")]
    except UnicodeDecodeError:
        problems.append(".gitignore: not valid UTF-8 (garbled bytes)")
        lines = []
    duplicates = sorted({l for l in lines if lines.count(l) > 1})
    if duplicates:
        problems.append(f".gitignore: duplicate entries {duplicates}")
    if not any(l in (".env", "*.env", ".env.*") for l in lines):
        problems.append(".gitignore does not ignore .env files")

    for problem in problems:
        print(f"FAIL  {problem}")
    print(f"\nrepo hygiene: {'OK' if not problems else f'{len(problems)} problem(s)'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
