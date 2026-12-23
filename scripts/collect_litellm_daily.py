#!/usr/bin/env python3
"""
LiteLLM Daily Radar — Data Collector & Markdown Renderer.

Stdlib-only Python 3.12 script that collects authoritative daily engineering
activity for BerriAI/litellm (with deep Rust tracking) and companion Rust repo
BerriAI/lens, writes structured JSON reports (`data/reports/YYYY-MM-DD.json`),
rebuilds `data/index.json`, and renders Chinese Markdown digests
(`reports/YYYY-MM-DD.md`).

Uses read-only `gh api` when `gh` is available, with automatic fallback to
`urllib.request` using `GH_TOKEN` / `GITHUB_TOKEN`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants & Configuration
# ---------------------------------------------------------------------------

REPO_OWNER = "BerriAI"
REPO_NAME = "litellm"
REPO_FULL = f"{REPO_OWNER}/{REPO_NAME}"

LENS_OWNER = "BerriAI"
LENS_NAME = "lens"
LENS_FULL = f"{LENS_OWNER}/{LENS_NAME}"

TZ_SHANGHAI = timezone(timedelta(hours=8))
TIMEZONE_NAME = "Asia/Shanghai"

# Anchor Rust migration discussion to keep surfaced even on quiet discussion days
RUST_MIGRATION_DISCUSSION_NUMBER = 48869

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
REPORTS_JSON_DIR = DATA_DIR / "reports"
REPORTS_MD_DIR = ROOT_DIR / "reports"
INDEX_JSON_PATH = DATA_DIR / "index.json"

# ---------------------------------------------------------------------------
# 3-Tier Rust Path Patterns (Authoritative — NEVER rely on labels/titles)
# ---------------------------------------------------------------------------

RE_RUST_WORKSPACE = re.compile(
    r"(^litellm/rust/|\.rs$|(^|/)Cargo\.(toml|lock)$)"
)
RE_RUST_CRATE = re.compile(r"^litellm/rust/crates/([^/]+)/")

RE_RUST_BRIDGE = re.compile(
    r"^("
    r"litellm/rust_bridge/|"
    r"litellm/router_rust/|"
    r"litellm/proxy/rust_forward/|"
    r"litellm/packaging/litellm-proxy/|"
    r"litellm/repositories/rust_database\.py$"
    r")"
)

RE_RUST_OTHER_EXACT = re.compile(
    r"^("
    r"tests/(test_litellm_rust|unit/rust_bridge|unit/router_rust|unit/proxy/rust_forward|rust-python-harness)/|"
    r"\.github/workflows/test-rust|"
    r"\.github/actions/(build-rust-bridge|restore-rust-bridge|rust-bridge|cache-cargo-build)|"
    r"\.github/scripts/(smoke_test_native_wheel|verify_linux_native_wheel|setup_rust_environment)"
    r")"
)

RE_MATURIN_WHEEL_HINT = re.compile(
    r"\b(maturin|pyo3|native[-_ ]?wheel|published wheel|wheel.*admin ui|admin ui.*wheel|abi3|rust[-_ ]?wheel)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# 8 Mutually-Exclusive Theme Categories
# ---------------------------------------------------------------------------

CATEGORIES_ORDER: list[tuple[str, str]] = [
    ("mcp_agents", "MCP、Agents 与发现"),
    ("core_gateway", "核心网关、路由与 API"),
    ("providers_models", "供应商、模型与 Cost Map"),
    ("admin_auth_ui", "Proxy 管理、RBAC、Auth 与 UI"),
    ("security_breaking", "安全修复与破坏性变更"),
    ("guardrails_obs", "Guardrails、可观测性与日志"),
    ("tests_ci_chore", "测试、打包、CI 与杂项"),
    ("rust_perf", "Rust 专项与性能优化"),
]
CATEGORY_NAME_MAP = dict(CATEGORIES_ORDER)

# Conventional Commit header regex: type(scope)!: description
RE_CC = re.compile(
    r"^(?P<type>[a-zA-Z][a-zA-Z0-9_-]*)(?:\((?P<scope>[^)]+)\))?(?P<bang>!)?:\s*(?P<desc>.+)$"
)

# Security signals
RE_SECURITY_TITLE = re.compile(
    r"("
    r"\bcve[-\s]?\d|\bcve\b|\bghsa\b|\bosv\b|\bxss\b|\bssrf\b|\bcsrf\b|\bsqli\b|"
    r"sql injection|vulnerab|takeover|privilege escalat|escape.*sandbox|"
    r"wolfi.*glibc|glibc.*2\.|stop leaking|leak(?:ing|s)?\s+(?:the\s+)?[a-z0-9_]*api[_ ]?key|"
    r"stop sending .*key to other|check where .*send.*credential|"
    r"mask(?:ing|s)?\s+credential|redact(?:ing|s)?\s+(?:secret|credential|token|key)|"
    r"unauthenticat|deny a jwt|re-encrypt|egress destination|blocked url|"
    r"allowed_ips|empty\s+.*scope.*claim|validate.*token_url|"
    r"refuse.*from non-admin|auth.*bypass|budget.*bypass|security.*bypass|"
    r"credential.*leak|secret.*leak|injection"
    r")",
    re.IGNORECASE,
)
RE_SECURITY_DEPRECATION = re.compile(
    r"(\beol\b|end[- ]of[- ]life|deprecat(?:e|ed|ing|ion)|remove(?:d|s)?\s+.*assistants api)",
    re.IGNORECASE,
)

SCOPES_RUST_PERF = {
    "rust", "rust-bridge", "rust_bridge", "router-rust", "router_rust",
    "gateway-rust", "cargo", "pyo3", "perf", "performance", "benchmarks",
}
SCOPES_TESTS_CI = {
    "ci", "test", "tests", "testing", "packaging", "docker", "deps",
    "release", "docs", "doc", "chore", "lint", "mypy", "ruff", "build",
    "integration", "e2e", "unit", "github", "workflows",
}
SCOPES_MCP_AGENTS = {
    "mcp", "agent", "agents", "a2a", "skill", "skills", "discovery",
    "agent-discovery", "agent_discovery", "memory", "mcp-catalog",
    "mcp_catalog", "mcp-oauth", "mcp_oauth", "tools", "tool-hub",
}
SCOPES_GUARDRAILS_OBS = {
    "guardrail", "guardrails", "safeguard", "safeguards", "logging", "logger",
    "logs", "prometheus", "otel", "opentelemetry", "langfuse", "datadog",
    "callback", "callbacks", "observability", "metrics", "tracing", "telemetry",
    "spend", "spend-log", "spend_log", "audit", "alerts", "alerting",
    "presidio", "lakera", "bedrock-guardrail", "posthog", "helicone",
    "braintrust", "weave", "arize", "mlflow", "sentry", "s3-logging",
    "clickhouse", "gcs-logging",
}
SCOPES_ADMIN_AUTH_UI = {
    "ui", "admin", "admin-ui", "dashboard", "auth", "authn", "authz", "rbac",
    "sso", "saml", "oidc", "jwt", "oauth", "scim", "ldap", "key", "keys",
    "virtual-key", "team", "teams", "user", "users", "org", "organization",
    "customer", "customers", "budget", "budgets", "secret", "secrets",
    "secret-managers", "secret_managers", "vault", "terraform", "iac", "helm",
    "k8s", "kubernetes", "enterprise", "billing", "portal", "invite", "roles",
    "spiffe", "credential", "credentials", "control-plane", "control_plane",
    "auth-aws", "iam", "access-group", "access_groups",
}
SCOPES_PROVIDERS_MODELS = {
    "cost-map", "cost_map", "costmap", "model-catalog", "model_catalog",
    "models", "model", "provider", "providers", "openai", "anthropic",
    "bedrock", "vertex", "vertex_ai", "vertex-ai", "gemini", "azure",
    "azure_ai", "azure-ai", "mistral", "cohere", "groq", "fireworks",
    "fireworks_ai", "together", "together_ai", "deepseek", "perplexity",
    "xai", "databricks", "sagemaker", "ollama", "vllm", "hosted_vllm",
    "huggingface", "openrouter", "replicate", "fal", "voyage", "jina",
    "elevenlabs", "deepgram", "cartesia", "runway", "novita", "cerebras",
    "sambanova", "nebius", "snowflake", "cloudflare", "github_copilot",
    "copilot", "dashscope", "qwen", "moonshot", "minimax", "zhipu",
    "volcengine", "nvidia", "nim", "watsonx", "triton", "rerank", "embedding",
    "embeddings", "audio", "image", "images", "ocr", "transcription", "tts",
    "video", "batch", "batches", "files", "fine-tuning", "finetuning",
    "moderation", "vector-store", "vector_stores", "bedrock-mantle",
    "openai-compatible", "litellm_proxy", "llms",
}
SCOPES_CORE_GATEWAY = {
    "router", "gateway", "messages", "responses", "completions", "chat",
    "streaming", "stream", "cache", "redis", "db", "database", "httpx",
    "token_counter", "token-counter", "realtime", "websocket", "websockets",
    "passthrough", "pass-through", "fallback", "fallbacks", "cooldown",
    "rate-limit", "ratelimit", "rate_limit", "config", "core", "sdk",
    "server", "cli", "async", "client", "timeout", "retries", "retry",
    "artifacts", "health", "routing",
}

# ---------------------------------------------------------------------------
# GraphQL Queries (Read-Only)
# ---------------------------------------------------------------------------

GQL_MERGED_PRS = """
query($owner: String!, $name: String!, $cursor: String, $pageSize: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequests(
      states: MERGED
      first: $pageSize
      after: $cursor
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        url
        mergedAt
        updatedAt
        baseRefName
        additions
        deletions
        changedFiles
        mergeCommit {
          oid
        }
        author {
          login
        }
        labels(first: 10) {
          nodes {
            name
          }
        }
        files(first: 50) {
          totalCount
          nodes {
            path
            additions
            deletions
          }
        }
      }
    }
  }
}
"""

GQL_DISCUSSIONS = """
query($owner: String!, $name: String!, $pinnedNum: Int!) {
  repository(owner: $owner, name: $name) {
    discussions(first: 15, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        number
        title
        url
        updatedAt
        comments {
          totalCount
        }
        category {
          name
        }
      }
    }
    pinned: discussion(number: $pinnedNum) {
      number
      title
      url
      updatedAt
      comments {
        totalCount
      }
      category {
        name
      }
    }
  }
}
"""

GQL_LENS_PRS = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    merged: pullRequests(
      states: MERGED
      first: 40
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      nodes {
        number
        title
        url
        mergedAt
        author {
          login
        }
        files(first: 100) {
          totalCount
          nodes {
            path
          }
        }
      }
    }
    open: pullRequests(
      states: OPEN
      first: 40
      orderBy: {field: CREATED_AT, direction: DESC}
    ) {
      nodes {
        number
        title
        url
        createdAt
        author {
          login
        }
        files(first: 100) {
          totalCount
          nodes {
            path
          }
        }
      }
    }
  }
}
"""

# ---------------------------------------------------------------------------
# Time Helpers
# ---------------------------------------------------------------------------


def parse_iso_utc(ts: str) -> datetime:
    """Parse ISO8601 timestamp string into timezone-aware UTC datetime."""
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    """Format datetime as canonical UTC ISO8601 string with trailing Z."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_utc8(ts: str) -> str:
    """Format UTC ISO8601 timestamp into readable Asia/Shanghai string."""
    dt = parse_iso_utc(ts).astimezone(TZ_SHANGHAI)
    return dt.strftime("%Y-%m-%d %H:%M UTC+8")


def default_window_for_date(date_str: str) -> tuple[str, str]:
    """Return (since_iso, until_iso) for an Asia/Shanghai date: 09:00..09:00 UTC+8."""
    d = date.fromisoformat(date_str)
    prev_d = d - timedelta(days=1)
    since = f"{prev_d.isoformat()}T01:00:00Z"
    until = f"{d.isoformat()}T01:00:00Z"
    return since, until


def today_shanghai() -> str:
    """Return current date in Asia/Shanghai as YYYY-MM-DD."""
    return datetime.now(TZ_SHANGHAI).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Read-Only GitHub Client (`gh api` primary, `urllib` fallback)
# ---------------------------------------------------------------------------


class GitHubClient:
    """Strictly read-only GitHub API client supporting `gh api` and `urllib`."""

    def __init__(self, prefer_urllib: bool = False) -> None:
        self.token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        self.has_gh = shutil.which("gh") is not None
        self.use_gh = self.has_gh and not prefer_urllib
        if not self.use_gh and not self.token:
            print(
                "[warn] Neither `gh` CLI nor GH_TOKEN/GITHUB_TOKEN found; "
                "unauthenticated GitHub API requests may hit strict rate limits.",
                file=sys.stderr,
            )

    def _run_gh(self, args: list[str], stdin_bytes: bytes | None = None) -> str:
        cmd = ["gh", "api", *args]
        last_err = ""
        for attempt in range(4):
            proc = subprocess.run(
                cmd,
                input=stdin_bytes,
                capture_output=True,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.decode("utf-8")
            last_err = proc.stderr.decode("utf-8", errors="replace").strip()
            # Do not retry permanent 403/404 permission errors
            if "HTTP 404" in last_err or "HTTP 403" in last_err and "rate limit" not in last_err.lower():
                raise RuntimeError(f"gh api failed: {last_err}")
            wait_s = 2 ** attempt
            print(f"[retry {attempt + 1}/4] gh api transient error: {last_err[:160]} (sleeping {wait_s}s)", file=sys.stderr)
            time.sleep(wait_s)
        raise RuntimeError(f"gh api failed after retries: {last_err}")

    def _urllib_request(
        self,
        url: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> Any:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "litellm-daily-radar/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data_bytes = None
        if payload is not None:
            data_bytes = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        last_err = ""
        for attempt in range(4):
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    body = resp.read().decode("utf-8")
                    return json.loads(body) if body else None
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")[:200]
                last_err = f"HTTP {exc.code}: {err_body}"
                if exc.code in (403, 404, 422) and "rate limit" not in err_body.lower():
                    raise RuntimeError(f"GitHub API error {url}: {last_err}") from exc
                wait_s = 2 ** attempt
                print(f"[retry {attempt + 1}/4] {last_err} (sleeping {wait_s}s)", file=sys.stderr)
                time.sleep(wait_s)
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                wait_s = 2 ** attempt
                time.sleep(wait_s)
        raise RuntimeError(f"GitHub API request failed for {url}: {last_err}")

    def graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"query": query, "variables": variables or {}}
        if self.use_gh:
            try:
                raw = self._run_gh(
                    ["graphql", "--input", "-"],
                    stdin_bytes=json.dumps(payload).encode("utf-8"),
                )
                data = json.loads(raw)
            except Exception as exc:
                if self.token:
                    print(f"[fallback] gh graphql failed ({exc}); trying urllib", file=sys.stderr)
                    data = self._urllib_request("https://api.github.com/graphql", method="POST", payload=payload)
                else:
                    raise
        else:
            data = self._urllib_request("https://api.github.com/graphql", method="POST", payload=payload)

        if "errors" in data and not data.get("data"):
            raise RuntimeError(f"GraphQL errors: {data['errors']}")
        return data.get("data", {})

    def rest_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        endpoint = path.lstrip("/")
        if params:
            qs = urllib.parse.urlencode(params)
            sep = "&" if "?" in endpoint else "?"
            endpoint = f"{endpoint}{sep}{qs}"
        if self.use_gh:
            try:
                raw = self._run_gh(["-X", "GET", endpoint])
                return json.loads(raw) if raw.strip() else None
            except Exception as exc:
                if self.token and "HTTP 404" not in str(exc) and "HTTP 403" not in str(exc):
                    print(f"[fallback] gh REST failed ({exc}); trying urllib", file=sys.stderr)
                    return self._urllib_request(f"https://api.github.com/{endpoint}", method="GET")
                raise
        return self._urllib_request(f"https://api.github.com/{endpoint}", method="GET")

    def rest_paginate(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        max_pages: int = 10,
    ) -> list[Any]:
        results: list[Any] = []
        base_params = dict(params or {})
        per_page = int(base_params.get("per_page", 100))
        base_params["per_page"] = per_page
        for page in range(1, max_pages + 1):
            base_params["page"] = page
            batch = self.rest_get(path, base_params)
            if not isinstance(batch, list):
                break
            results.extend(batch)
            if len(batch) < per_page:
                break
        return results


# ---------------------------------------------------------------------------
# Classification & Parsing Logic
# ---------------------------------------------------------------------------


def parse_cc_title(title: str) -> tuple[str, str, bool, str]:
    """Extract (cc_type, cc_scope, is_breaking, description) from PR title."""
    m = RE_CC.match(title.strip())
    if not m:
        return "other", "", "breaking change" in title.lower(), title.strip()
    cc_type = m.group("type").lower()
    cc_scope = (m.group("scope") or "").strip().lower()
    is_breaking = bool(m.group("bang")) or "breaking change" in title.lower()
    desc = m.group("desc").strip()
    return cc_type, cc_scope, is_breaking, desc


def is_rust_related_file(path: str, title: str, cc_scope: str) -> str | None:
    """Return 'workspace', 'bridge', 'other', or None for a single file path."""
    if RE_RUST_WORKSPACE.search(path):
        return "workspace"
    if RE_RUST_BRIDGE.search(path):
        return "bridge"
    if RE_RUST_OTHER_EXACT.search(path):
        return "other"
    lower = path.lower()
    if "rust" in lower and "braintrust" not in lower:
        return "other"
    if lower == "pyproject.toml" or lower.endswith("/pyproject.toml"):
        if (
            RE_MATURIN_WHEEL_HINT.search(title)
            or cc_scope == "packaging" and ("wheel" in title.lower() or "maturin" in title.lower() or "backport #60755" in title.lower())
        ):
            return "other"
    return None


def classify_pr_rust(
    files: list[dict[str, Any]],
    title: str,
    cc_scope: str,
) -> tuple[str | None, list[str], list[dict[str, Any]], int, int]:
    """
    Classify PR into 3-tier Rust taxonomy strictly by changed file paths.

    Returns:
      (rust_tier, crates, rust_files, rust_additions, rust_deletions)
    """
    tier_rank = {"workspace": 3, "bridge": 2, "other": 1}
    best_tier: str | None = None
    best_rank = 0
    crates_set: set[str] = set()
    rust_files: list[dict[str, Any]] = []
    rust_additions = 0
    rust_deletions = 0

    for f in files:
        path = f.get("path") or f.get("filename") or ""
        add = int(f.get("additions") or 0)
        dele = int(f.get("deletions") or 0)
        ftier = is_rust_related_file(path, title, cc_scope)
        if ftier is None:
            continue
        rust_files.append({"path": path, "additions": add, "deletions": dele})
        rust_additions += add
        rust_deletions += dele
        if tier_rank[ftier] > best_rank:
            best_rank = tier_rank[ftier]
            best_tier = ftier
        if ftier == "workspace":
            cm = RE_RUST_CRATE.match(path)
            if cm:
                crates_set.add(cm.group(1))

    if best_tier == "workspace":
        crates = sorted(crates_set) if crates_set else ["workspace-root"]
    else:
        crates = []

    return best_tier, crates, rust_files, rust_additions, rust_deletions


def detect_security(
    title: str,
    cc_type: str,
    cc_scope: str,
    labels: list[str],
    file_paths: list[str],
) -> tuple[bool, str]:
    """Return (is_security, kind) for a PR."""
    lower_title = title.lower()
    lower_labels = {lb.lower() for lb in labels}

    if (
        cc_type == "security"
        or cc_scope in {"security", "cve", "osv", "vuln"}
        or any(k in lower_labels for k in ("security", "vulnerability", "cve"))
    ):
        return True, _classify_security_kind(lower_title, file_paths)

    if any(p == ".github/osv-scanner.toml" for p in file_paths) and (
        "osv" in lower_title or "cve" in lower_title or "vuln" in lower_title or "bump" in lower_title or "backport #59884" in lower_title
    ):
        return True, "dependency_osv"

    if RE_SECURITY_TITLE.search(title):
        return True, _classify_security_kind(lower_title, file_paths)

    return False, ""


def _classify_security_kind(lower_title: str, file_paths: list[str]) -> str:
    if any(w in lower_title for w in ("wolfi", "glibc", "cve", "osv", "dependabot")) or any(
        ".github/osv-scanner.toml" in p for p in file_paths
    ):
        return "cve_base_image" if ("wolfi" in lower_title or "glibc" in lower_title or "docker" in lower_title) else "dependency_osv"
    if any(w in lower_title for w in ("leak", "mask", "redact", "encrypt", "api_key", "credential")):
        return "secret_masking"
    if any(w in lower_title for w in ("jwt", "sso", "oauth", "rbac", "allowed_ips", "scope", "non-admin", "egress", "ssrf", "token_url", "blocked url")):
        return "auth_hardening"
    return "security_fix"


def classify_category(
    title: str,
    cc_type: str,
    cc_scope: str,
    is_breaking: bool,
    is_security: bool,
    file_paths: list[str],
) -> str:
    """Assign exactly 1 of the 8 mutually-exclusive themes."""
    lower_title = title.lower()

    # 1. Security, Breaking & Deprecations
    if is_breaking or is_security:
        return "security_breaking"
    if RE_SECURITY_DEPRECATION.search(title):
        return "security_breaking"

    # 2. Explicit Rust scope or Performance PRs
    if cc_type == "perf" or cc_scope in SCOPES_RUST_PERF:
        return "rust_perf"
    if "rust" in lower_title and "braintrust" not in lower_title and cc_type not in {"test", "ci", "chore", "docs"}:
        return "rust_perf"

    # 3. Tests, Packaging, CI & Chore
    if cc_type in {"test", "ci", "chore", "docs", "style"}:
        return "tests_ci_chore"
    if cc_scope in SCOPES_TESTS_CI:
        return "tests_ci_chore"
    if cc_type == "build" and not any(w in lower_title for w in ("mcp", "agent", "guardrail", "auth", "ui")):
        return "tests_ci_chore"
    if file_paths and all(
        p.startswith(("tests/", ".github/", "docs/", "scripts/", "cookbook/", "ci_cd/"))
        for p in file_paths
    ):
        return "tests_ci_chore"

    # 4. Explicit Conventional Commit scopes (excluding broad 'proxy')
    if cc_scope and cc_scope != "proxy":
        if cc_scope in SCOPES_MCP_AGENTS or any(k in cc_scope for k in ("mcp", "agent", "a2a", "skill")):
            return "mcp_agents"
        if cc_scope in SCOPES_GUARDRAILS_OBS or any(
            k in cc_scope for k in ("guardrail", "safeguard", "prometheus", "otel", "langfuse", "logging", "callback", "spend")
        ):
            return "guardrails_obs"
        if cc_scope in SCOPES_ADMIN_AUTH_UI or any(
            k in cc_scope for k in ("auth", "rbac", "sso", "ui", "secret", "vault", "terraform", "budget", "team", "key", "scim", "ldap")
        ):
            return "admin_auth_ui"
        if cc_scope in SCOPES_PROVIDERS_MODELS or any(
            k in cc_scope for k in ("cost-map", "cost_map", "model-catalog", "provider", "vertex", "bedrock", "anthropic", "openai", "azure", "gemini", "mistral", "sagemaker")
        ):
            return "providers_models"
        if cc_scope in SCOPES_CORE_GATEWAY:
            return "core_gateway"

    # 5. Title & file-path signals (especially helpful for scope='proxy' or no scope)
    if re.search(r"\b(mcp|a2a|agentcore|agentic|discovered agent|agent config|agent history|agent)\b|\bskills?\b", lower_title):
        return "mcp_agents"
    if any(
        w in lower_title
        for w in (
            "guardrail", "safeguard", "prometheus", "otel", "opentelemetry",
            "langfuse", "datadog", "payload logger", "spend log", "spend-log",
            "realmguard", "presidio", "observability", "audit log", "tracing",
        )
    ):
        return "guardrails_obs"
    if re.search(
        r"\b(admin ui|dashboard|rbac|sso|saml|oidc|jwt|oauth|scim|ldap|spiffe|vault|secret.?manager|virtual key|terraform|user invite|roles?|master.?key|team.?member)\b",
        lower_title,
    ):
        return "admin_auth_ui"

    # Check path hints for broad scopes
    if file_paths:
        n = len(file_paths)
        mcp_hits = sum(1 for p in file_paths if any(s in p.lower() for s in ("/mcp", "mcp_", "/agent", "a2a", "skills")))
        if mcp_hits / n >= 0.4:
            return "mcp_agents"
        guard_hits = sum(1 for p in file_paths if any(s in p.lower() for s in ("guardrail", "safeguard", "integrations/", "callbacks-")))
        if guard_hits / n >= 0.4:
            return "guardrails_obs"
        ui_auth_hits = sum(
            1
            for p in file_paths
            if any(
                s in p.lower()
                for s in ("litellm-dashboard/", "/auth/", "gateway-auth", "secret_managers", "secrets-", "management_endpoints/", "rbac")
            )
        )
        if ui_auth_hits / n >= 0.4:
            return "admin_auth_ui"
        prov_hits = sum(
            1
            for p in file_paths
            if p == "model_prices_and_context_window.json"
            or p.startswith(("litellm/llms/", "litellm/rust/crates/llms/", "litellm/rust/crates/model-catalog/"))
        )
        if prov_hits / n >= 0.4:
            return "providers_models"

    if re.search(
        r"\b(cost[- ]?map|pricing|model_prices|claude opus|claude sonnet|deepseek|mistral|bedrock|vertex|sagemaker|anthropic|openai|azure|gemini|rerank|provider plugin)\b",
        lower_title,
    ) and cc_scope != "proxy":
        return "providers_models"

    return "core_gateway"


# ---------------------------------------------------------------------------
# Release Parsing
# ---------------------------------------------------------------------------


def classify_release_channel(tag: str, name: str, prerelease: bool) -> str:
    """Classify release into 'lts', 'rc', 'dev', or 'stable'."""
    if "(lts)" in name.lower() or tag.startswith("v1.108."):
        return "lts"
    if "-rc." in tag.lower() or "-rc" in tag.lower():
        return "rc"
    if "-dev." in tag.lower() or "-dev" in tag.lower() or "nightly" in tag.lower():
        return "dev"
    if prerelease:
        return "rc"
    return "stable"


def parse_release_body(body: str) -> tuple[int, list[str], list[str]]:
    """
    Parse both curated LiteLLM release notes (`### Action required`, `### Highlights`,
    `### Changes`) and auto-generated `## What's Changed` notes.

    Returns: (pr_count, action_required, highlights)
    """
    if not body:
        return 0, [], []

    lines = body.splitlines()
    pr_count = 0
    action_required: list[str] = []
    highlights: list[str] = []

    # 1. Check curated header PR count: "563 PRs. 91 added, ..." or "6 PRs. ..."
    for line in lines[:40]:
        m = re.match(r"^\s*(\d+)\s+PRs\b", line)
        if m:
            pr_count = int(m.group(1))
            break

    # 2. Extract curated sections (`### Action required`, `### Highlights`, `### Changes`)
    current_section = ""
    changes_fallback: list[str] = []
    whats_changed_bullets: list[str] = []

    for raw_line in lines:
        line = raw_line.strip()
        if line.startswith("## "):
            hdr = line[3:].strip().lower()
            if "what's changed" in hdr:
                current_section = "whats_changed"
            else:
                current_section = ""
            continue
        if line.startswith("### "):
            hdr = line[4:].strip().lower()
            if "action required" in hdr:
                current_section = "action_required"
            elif "highlight" in hdr:
                current_section = "highlights"
            elif hdr == "changes":
                current_section = "changes"
            else:
                current_section = ""
            continue
        if line.startswith("---") or line.startswith("<details"):
            if current_section in ("action_required", "highlights", "changes"):
                current_section = ""
            continue

        if current_section == "action_required" and line.startswith(("- ", "* ")):
            action_required.append(line[2:].strip())
        elif current_section == "highlights" and line.startswith(("- ", "* ")):
            highlights.append(line[2:].strip())
        elif current_section == "changes" and line.startswith(("- ", "* ")):
            changes_fallback.append(line[2:].strip())
        elif current_section == "whats_changed" and line.startswith(("* ", "- ")):
            whats_changed_bullets.append(line[2:].strip())

    # If curated release had `### Changes` instead of `### Highlights` (e.g., LTS/patch)
    if not highlights and changes_fallback:
        highlights = changes_fallback[:12]

    # Auto-generated `## What's Changed` format (e.g., v1.115.0)
    if whats_changed_bullets:
        if pr_count == 0:
            pr_count = len(whats_changed_bullets)
        if not highlights:
            # Prefer breaking & substantive feat PRs (de-prioritize cost-map/test/ci/chore noise)
            breaking_items: list[str] = []
            feat_items: list[str] = []
            other_items: list[str] = []
            for b in whats_changed_bullets:
                # Format nicely: replace long GitHub URL with (#12345)
                cleaned = re.sub(
                    r"\s+by\s+@\S+\s+in\s+https://github\.com/[^/]+/[^/]+/pull/(\d+)",
                    r" (#\1)",
                    b,
                )
                lower_b = cleaned.lower()
                if re.match(r"^[a-z]+(\([^)]+\))?!:", lower_b):
                    breaking_items.append(cleaned)
                elif lower_b.startswith("feat") and not any(
                    skip in lower_b for skip in ("feat(cost-map)", "feat(cost_map)", "feat(model-catalog)")
                ):
                    feat_items.append(cleaned)
                elif lower_b.startswith(("fix", "perf")):
                    other_items.append(cleaned)
            # Pick diverse top highlights (up to 12)
            combined = breaking_items[:4] + feat_items[:10]
            if len(combined) < 8:
                combined.extend(other_items[: 8 - len(combined)])
            highlights = combined[:12]
            if breaking_items and not action_required:
                action_required = breaking_items[:5]

    return pr_count, action_required, highlights


def build_release_summary_zh(
    tag: str,
    channel: str,
    pr_count: int,
    action_required: list[str],
    highlights: list[str],
) -> str:
    channel_zh = {
        "stable": "稳定版",
        "lts": "LTS 长期支持版",
        "rc": "RC 候选版",
        "dev": "Dev 开发版",
    }.get(channel, "版本")
    parts = [f"{tag}（{channel_zh}）"]
    if pr_count > 0:
        parts.append(f"包含 {pr_count} 个 PR")
    if action_required:
        parts.append(f"含 {len(action_required)} 项需关注变更（Action Required）")
    if highlights:
        # Extract area labels if bolded (`**Area:**`)
        areas: list[str] = []
        for h in highlights[:6]:
            m = re.match(r"^\*\*([^*:]+):\*\*", h)
            if m and m.group(1) not in areas:
                areas.append(m.group(1))
        if areas:
            parts.append("核心涵盖 " + "、".join(areas[:4]))
        else:
            parts.append(f"提炼 {len(highlights)} 条重点更新")
    return "，".join(parts) + "。"


def to_channel_release_ref(rel: dict[str, Any] | None) -> dict[str, Any] | None:
    if not rel:
        return None
    return {
        "tag": rel["tag_name"],
        "name": rel.get("name") or rel["tag_name"],
        "published_at": rel["published_at"],
        "url": rel["html_url"],
    }


def compute_latest_channel_releases(
    all_releases: list[dict[str, Any]],
    cutoff_iso: str,
) -> dict[str, Any]:
    """Compute latest stable, lts, and prerelease published <= cutoff_iso."""
    cutoff_dt = parse_iso_utc(cutoff_iso)
    stable = None
    lts = None
    prerelease = None

    for rel in all_releases:
        if rel.get("draft"):
            continue
        pub = rel.get("published_at")
        if not pub or parse_iso_utc(pub) > cutoff_dt:
            continue
        ch = classify_release_channel(
            rel.get("tag_name", ""),
            rel.get("name") or "",
            bool(rel.get("prerelease")),
        )
        if ch == "stable" and stable is None:
            stable = to_channel_release_ref(rel)
        elif ch == "lts" and lts is None:
            lts = to_channel_release_ref(rel)
        elif ch in ("rc", "dev") and prerelease is None:
            prerelease = to_channel_release_ref(rel)
        if stable and lts and prerelease:
            break

    return {"stable": stable, "lts": lts, "prerelease": prerelease}


# ---------------------------------------------------------------------------
# Data Collection Functions
# ---------------------------------------------------------------------------


def fetch_merged_prs_range(
    gh: GitHubClient,
    earliest_since: str,
    latest_until: str,
) -> list[dict[str, Any]]:
    """
    Authoritative 100%-recall GraphQL pagination of merged PRs.
    Paginates pullRequests(states: MERGED, orderBy: UPDATED_AT DESC) until
    nodes[-1].updatedAt < earliest_since, then keeps mergedAt within range.
    """
    earliest_dt = parse_iso_utc(earliest_since)
    latest_dt = parse_iso_utc(latest_until)
    collected: dict[int, dict[str, Any]] = {}
    cursor: str | None = None
    page = 0

    while True:
        page += 1
        data = None
        last_exc: Exception | None = None
        for page_size in (50, 20, 10):
            try:
                data = gh.graphql(
                    GQL_MERGED_PRS,
                    {
                        "owner": REPO_OWNER,
                        "name": REPO_NAME,
                        "cursor": cursor,
                        "pageSize": page_size,
                    },
                )
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                print(
                    f"  [graphql merged PRs] page {page} failed at pageSize={page_size}: {exc}; shrinking...",
                    file=sys.stderr,
                )
        if data is None:
            raise RuntimeError(f"GraphQL merged PRs failed on page {page}: {last_exc}")

        pr_conn = data.get("repository", {}).get("pullRequests", {})
        nodes = pr_conn.get("nodes") or []
        if not nodes:
            break

        for node in nodes:
            if not node:
                continue
            merged_at = node.get("mergedAt")
            if not merged_at:
                continue
            m_dt = parse_iso_utc(merged_at)
            if earliest_dt <= m_dt <= latest_dt:
                collected[int(node["number"])] = node

        last_updated = nodes[-1].get("updatedAt")
        print(
            f"  [graphql merged PRs] page {page}: {len(nodes)} nodes, "
            f"tail updatedAt={last_updated}, matched={len(collected)}",
            file=sys.stderr,
        )
        if last_updated and parse_iso_utc(last_updated) < earliest_dt:
            break

        page_info = pr_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        cursor = page_info["endCursor"]
        if page >= 80:
            print("[warn] Reached GraphQL PR pagination safety cap (80 pages)", file=sys.stderr)
            break

    # Hydrate full file list for any PR with files.totalCount > 50 (or missing nodes)
    over_limit = [
        num
        for num, node in collected.items()
        if int((node.get("files") or {}).get("totalCount") or 0) > len((node.get("files") or {}).get("nodes") or [])
    ]
    if over_limit:
        print(f"  [hydrate] Fetching complete file lists for {len(over_limit)} PRs with >50 files...", file=sys.stderr)
        for num in over_limit:
            try:
                rest_files = gh.rest_paginate(
                    f"repos/{REPO_FULL}/pulls/{num}/files",
                    {"per_page": 100},
                    max_pages=10,
                )
                collected[num]["files"] = {
                    "totalCount": len(rest_files),
                    "nodes": [
                        {
                            "path": f.get("filename", ""),
                            "additions": int(f.get("additions") or 0),
                            "deletions": int(f.get("deletions") or 0),
                        }
                        for f in rest_files
                    ],
                }
            except Exception as exc:  # noqa: BLE001
                print(f"  [warn] Failed to hydrate PR #{num} files: {exc}", file=sys.stderr)

    return sorted(collected.values(), key=lambda x: x["mergedAt"], reverse=True)


def fetch_main_rust_commits_range(
    gh: GitHubClient,
    earliest_since: str,
    latest_until: str,
) -> list[dict[str, Any]]:
    """Cross-check main branch commits touching `litellm/rust`."""
    try:
        commits = gh.rest_paginate(
            f"repos/{REPO_FULL}/commits",
            {
                "sha": "main",
                "path": "litellm/rust",
                "since": earliest_since,
                "until": latest_until,
                "per_page": 100,
            },
            max_pages=5,
        )
        return commits
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] main litellm/rust commits cross-check failed: {exc}", file=sys.stderr)
        return []


def fetch_releases(gh: GitHubClient) -> list[dict[str, Any]]:
    """Fetch latest 30 releases (sorted newest first by GitHub)."""
    rels = gh.rest_get(f"repos/{REPO_FULL}/releases", {"per_page": 30})
    if not isinstance(rels, list):
        return []
    return [r for r in rels if not r.get("draft")]


def fetch_security_advisories(gh: GitHubClient) -> list[dict[str, Any]]:
    """Fetch recent security advisories; handle 403/404 gracefully."""
    try:
        advs = gh.rest_get(f"repos/{REPO_FULL}/security-advisories", {"per_page": 15})
        if not isinstance(advs, list):
            return []
        return advs
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] security-advisories unavailable: {exc}", file=sys.stderr)
        return []


def fetch_discussions(gh: GitHubClient) -> list[dict[str, Any]]:
    """Fetch recent GitHub Discussions + tracked Rust Migration thread #48869."""
    try:
        data = gh.graphql(
            GQL_DISCUSSIONS,
            {
                "owner": REPO_OWNER,
                "name": REPO_NAME,
                "pinnedNum": RUST_MIGRATION_DISCUSSION_NUMBER,
            },
        )
        repo_data = data.get("repository") or {}
        nodes = (repo_data.get("discussions") or {}).get("nodes") or []
        pinned = repo_data.get("pinned")
        by_num: dict[int, dict[str, Any]] = {}
        for n in nodes:
            if n:
                by_num[int(n["number"])] = n
        if pinned and int(pinned["number"]) not in by_num:
            by_num[int(pinned["number"])] = pinned
        return list(by_num.values())
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] discussions unavailable: {exc}", file=sys.stderr)
        return []


def fetch_lens_data(gh: GitHubClient) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Fetch BerriAI/lens merged PRs, open PRs, and latest release."""
    merged: list[dict[str, Any]] = []
    opened: list[dict[str, Any]] = []
    latest_release: dict[str, Any] | None = None

    try:
        data = gh.graphql(GQL_LENS_PRS, {"owner": LENS_OWNER, "name": LENS_NAME})
        repo_data = data.get("repository") or {}
        merged = [n for n in (repo_data.get("merged") or {}).get("nodes") or [] if n]
        opened = [n for n in (repo_data.get("open") or {}).get("nodes") or [] if n]
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] BerriAI/lens PRs unavailable: {exc}", file=sys.stderr)

    try:
        rel = gh.rest_get(f"repos/{LENS_FULL}/releases/latest")
        if isinstance(rel, dict) and rel.get("tag_name"):
            latest_release = {
                "tag": rel["tag_name"],
                "published_at": rel.get("published_at") or "",
                "url": rel.get("html_url") or "",
            }
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] BerriAI/lens latest release unavailable: {exc}", file=sys.stderr)

    return merged, opened, latest_release


def fetch_day_issues(
    gh: GitHubClient,
    since_iso: str,
    until_iso: str,
) -> tuple[int, int, list[dict[str, Any]]]:
    """
    Fetch issues created count, updated count, and top P0/P1 or high-comment
    issues updated within [since_iso, until_iso].
    """
    issues_created = 0
    issues_updated = 0
    hot_by_num: dict[int, dict[str, Any]] = {}

    def _search_issues(query: str, per_page: int = 20, sort: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"q": query, "per_page": per_page}
        if sort:
            params["sort"] = sort
            params["order"] = "desc"
        try:
            res = gh.rest_get("search/issues", params)
            return res if isinstance(res, dict) else {}
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] issue search failed ({query}): {exc}", file=sys.stderr)
            return {}

    # 1. Created count + top commented newly created issues
    res_created = _search_issues(
        f"repo:{REPO_FULL} is:issue created:{since_iso}..{until_iso}",
        per_page=10,
        sort="comments",
    )
    issues_created = int(res_created.get("total_count") or 0)

    # 2. Updated count + top commented updated issues
    res_updated = _search_issues(
        f"repo:{REPO_FULL} is:issue updated:{since_iso}..{until_iso}",
        per_page=15,
        sort="comments",
    )
    issues_updated = int(res_updated.get("total_count") or 0)

    # 3. High-priority P0 / P1 issues updated in window
    res_prio = _search_issues(
        f'repo:{REPO_FULL} is:issue updated:{since_iso}..{until_iso} label:"priority:p0","priority:p1"',
        per_page=15,
        sort="updated",
    )

    def _extract_priority(labels: list[dict[str, Any]]) -> str:
        names = {str(lb.get("name", "")).lower() for lb in labels}
        if "priority:p0" in names or "p0" in names:
            return "p0"
        if "priority:p1" in names or "p1" in names:
            return "p1"
        if "priority:p2" in names or "p2" in names:
            return "p2"
        return ""

    for item in (res_prio.get("items") or []) + (res_created.get("items") or []) + (res_updated.get("items") or []):
        num = int(item.get("number") or 0)
        if num == 0 or num in hot_by_num:
            continue
        prio = _extract_priority(item.get("labels") or [])
        comments = int(item.get("comments") or 0)
        # Keep P0/P1 or issues with >=2 comments (or fallback if quiet day)
        if prio in ("p0", "p1") or comments >= 2 or len(hot_by_num) < 6:
            hot_by_num[num] = {
                "number": num,
                "title": item.get("title") or "",
                "url": item.get("html_url") or "",
                "state": item.get("state") or "open",
                "priority": prio,
                "comments": comments,
                "updated_at": item.get("updated_at") or "",
                "summary_zh": "",
            }

    # Rank: P0 > P1 > open > comment count > updated_at
    prio_rank = {"p0": 3, "p1": 2, "p2": 1, "": 0}
    hot_issues = sorted(
        hot_by_num.values(),
        key=lambda it: (
            prio_rank.get(it["priority"], 0),
            1 if it["state"] == "open" else 0,
            it["comments"],
            it["updated_at"],
        ),
        reverse=True,
    )[:12]

    return issues_created, issues_updated, hot_issues


# ---------------------------------------------------------------------------
# Smart Default Chinese Narrative Builders (`ai_enriched: false`)
# ---------------------------------------------------------------------------


def build_default_narratives(report: dict[str, Any]) -> tuple[str, list[str], str]:
    """
    Generate crisp, fluent, factual Chinese headline_zh, executive_summary_zh,
    and rust_spotlight_zh when ai_enriched is False.
    """
    stats = report["stats"]
    releases = report["releases"]
    rust_crates = report["rust_crates"]
    rust_changes = report["rust_changes"]
    categories = report["categories"]
    breaking = report["breaking_changes"]
    security = report["security_items"]
    community = report["community"]
    lens = report["lens"]

    # --- 1. headline_zh ---
    top_cats = [c for c in categories if c["count"] > 0][:2]
    top_cat_str = "与".join(c["name_zh"].split("、")[0] for c in top_cats) if top_cats else "常规维护"

    if releases:
        rel_tags = "、".join(r["tag"] for r in releases[:2])
        if len(releases) > 2:
            rel_tags += f" 等 {len(releases)} 个版本"
        headline_zh = (
            f"发布 {rel_tags}；社区合入 {stats['merged_prs']} 个 PR"
            f"（含 {stats['rust_total_prs']} 个 Rust 相关改动）"
        )
    elif stats["merged_prs"] == 0:
        headline_zh = "本周期暂无新版本与合入 PR，社区以 Issue 讨论为主"
    elif stats["merged_prs"] <= 40:
        headline_zh = (
            f"低频迭代日：合入 {stats['merged_prs']} 个 PR"
            f"（Rust {stats['rust_total_prs']} 个），聚焦{top_cat_str}"
        )
    else:
        headline_zh = (
            f"社区合入 {stats['merged_prs']} 个 PR（Rust {stats['rust_total_prs']} 个），"
            f"重点推进{top_cat_str}"
        )

    # --- 2. executive_summary_zh ---
    summary_bullets: list[str] = []

    if releases:
        rel_desc = "；".join(
            f"{r['tag']}（{ {'stable':'稳定版','lts':'LTS','rc':'RC','dev':'Dev'}.get(r['channel'], r['channel']) }"
            + (f"，{r['pr_count']} PR" if r["pr_count"] else "")
            + (f"，{len(r['action_required'])} 项 Action Required" if r["action_required"] else "")
            + "）"
            for r in releases
        )
        summary_bullets.append(f"版本发布：本周期共发布 {len(releases)} 个版本 — {rel_desc}。")
    else:
        lcr = report.get("latest_channel_releases") or {}
        active_vers = []
        if lcr.get("stable"):
            active_vers.append(f"Stable {lcr['stable']['tag']}")
        if lcr.get("lts"):
            active_vers.append(f"LTS {lcr['lts']['tag']}")
        if lcr.get("prerelease"):
            active_vers.append(f"RC/Dev {lcr['prerelease']['tag']}")
        ver_str = " / ".join(active_vers) if active_vers else "无记录"
        summary_bullets.append(f"版本发布：本周期无新 Release；当前最新活跃通道为 {ver_str}。")

    # PR breakdown
    branch_parts = [f"main {stats['main_prs']}"]
    if stats["rc_prs"]:
        branch_parts.append(f"rc {stats['rc_prs']}")
    if stats["lts_prs"]:
        branch_parts.append(f"lts {stats['lts_prs']}")
    other_branch = stats["merged_prs"] - stats["main_prs"] - stats["rc_prs"] - stats["lts_prs"]
    if other_branch > 0:
        branch_parts.append(f"其他分支 {other_branch}")
    type_counts = Counter(p["cc_type"] for p in report["prs"])
    top_types = "、".join(f"{k} {v}" for k, v in type_counts.most_common(4))
    summary_bullets.append(
        f"合入节奏：共合入 {stats['merged_prs']} 个 PR（{' / '.join(branch_parts)}）"
        + (f"，按提交类型分布为 {top_types}。" if top_types else "。")
    )

    # Rust summary bullet
    if stats["rust_total_prs"] > 0:
        top_crate_names = "、".join(c["crate"] for c in rust_crates[:4])
        crate_clause = f"，最活跃 Crate 为 {top_crate_names}" if top_crate_names else ""
        summary_bullets.append(
            f"Rust 演进：共 {stats['rust_total_prs']} 个 Rust 相关 PR"
            f"（Cargo Workspace {stats['rust_workspace_prs']} / Bridge & Router {stats['rust_bridge_prs']} / 测试与打包 {stats['rust_other_prs']}），"
            f"Rust 侧代码变动 +{stats['rust_additions']} / -{stats['rust_deletions']} 行{crate_clause}。"
        )
    else:
        summary_bullets.append("Rust 演进：本周期 BerriAI/litellm 无直接修改 Rust 工作区或桥接层的合入 PR。")

    # Feature domains bullet
    non_empty_cats = [c for c in categories if c["count"] > 0][:3]
    if non_empty_cats:
        cat_desc = "、".join(f"{c['name_zh']}（{c['count']}）" for c in non_empty_cats)
        summary_bullets.append(f"功能热点：PR 数量排名前三的领域为 {cat_desc}。")

    # Security & Breaking bullet
    adv_count = len(community.get("security_advisories") or [])
    if breaking or security or adv_count:
        sec_parts = []
        if breaking:
            b_nums = "、".join(f"#{b['number']}" for b in breaking[:3] if b.get("number"))
            sec_parts.append(f"{len(breaking)} 项破坏性/需关注变更" + (f"（{b_nums}）" if b_nums else ""))
        if security:
            s_nums = "、".join(f"#{s['number']}" for s in security[:4])
            sec_parts.append(f"{len(security)} 项安全加固与漏洞修复（{s_nums}）")
        if adv_count:
            sec_parts.append(f"{adv_count} 条 GitHub 安全公告（GHSA）")
        summary_bullets.append("安全与兼容性：" + "；".join(sec_parts) + "。")

    # Community & Lens bullet
    p01 = [i for i in community.get("hot_issues") or [] if i.get("priority") in ("p0", "p1")]
    lens_str = (
        f"伴随 Rust 仓库 BerriAI/lens 合入 {stats['lens_merged_prs']} 个 PR、新开 {stats['lens_open_prs_new']} 个 PR。"
    )
    summary_bullets.append(
        f"社区活跃度：新建 Issue {stats['issues_created']} 个、更新 {stats['issues_updated']} 个"
        + (f"（含 {len(p01)} 个活跃 P0/P1 高优问题）" if p01 else "")
        + f"；{lens_str}"
    )

    # --- 3. rust_spotlight_zh ---
    if stats["rust_total_prs"] == 0:
        rust_spotlight_zh = (
            f"本周期 BerriAI/litellm 未合入直接触及 Rust Workspace（litellm/rust/）或桥接层的 PR。"
            f"伴随 Rust 追踪仓库 BerriAI/lens 本周期合入 {stats['lens_merged_prs']} 个 PR、"
            f"新开 {stats['lens_open_prs_new']} 个 PR"
            + (f"（最新稳定版本 {lens['latest_release']['tag']}）。" if lens.get("latest_release") else "。")
        )
    else:
        ws_prs = [r for r in rust_changes if r["tier"] == "workspace"]
        top_crates_txt = "、".join(
            f"{c['crate']}（{c['pr_count']} PR, +{c['additions']}/-{c['deletions']}）"
            for c in rust_crates[:4]
        )
        notable_ws = sorted(ws_prs, key=lambda r: r["rust_additions"] + r["rust_deletions"], reverse=True)[:3]
        notable_txt = "；".join(
            f"#{r['number']} {r['title']}" for r in notable_ws
        )
        spotlight_parts = [
            f"本周期共捕获 {stats['rust_total_prs']} 个 Rust 相关合入 PR（按文件路径 3 层精准识别）："
            f"Cargo Workspace 核心层 {stats['rust_workspace_prs']} 个、Python 桥接与 Router 层 {stats['rust_bridge_prs']} 个、"
            f"测试与 Maturin 打包层 {stats['rust_other_prs']} 个，累计 Rust 侧代码变更 +{stats['rust_additions']} / -{stats['rust_deletions']} 行。"
        ]
        if top_crates_txt:
            spotlight_parts.append(f"高频改动的 Crate 包括：{top_crates_txt}。")
        if notable_txt:
            spotlight_parts.append(f"核心 Workspace 代表变动：{notable_txt}。")
        lens_latest = (lens.get("latest_release") or {}).get("tag")
        spotlight_parts.append(
            f"伴随 Rust 仓库 BerriAI/lens 合入 {stats['lens_merged_prs']} 个 PR、新开 {stats['lens_open_prs_new']} 个 PR"
            + (f"（当前最新 Release：{lens_latest}）。" if lens_latest else "。")
        )
        rust_spotlight_zh = "".join(spotlight_parts)

    return headline_zh, summary_bullets, rust_spotlight_zh


def build_category_highlights_zh(cat_id: str, cat_prs: list[dict[str, Any]]) -> list[str]:
    """Generate default highlights list for a category (top substantive PRs)."""
    if not cat_prs:
        return []
    # Prioritize breaking, feat, rust-touching, and larger PRs
    ranked = sorted(
        cat_prs,
        key=lambda p: (
            1 if p["is_breaking"] else 0,
            1 if p["cc_type"] == "feat" else 0,
            1 if p["rust_tier"] == "workspace" else 0,
            p["additions"] + p["deletions"],
        ),
        reverse=True,
    )
    out: list[str] = []
    for p in ranked[:4]:
        prefix = "[Rust] " if p["rust_tier"] == "workspace" else ""
        out.append(f"{prefix}#{p['number']} {p['title']}")
    return out


# ---------------------------------------------------------------------------
# Report Builder for a Single Day
# ---------------------------------------------------------------------------


def build_day_report(
    date_str: str,
    since_iso: str,
    until_iso: str,
    all_merged_prs: list[dict[str, Any]],
    all_releases: list[dict[str, Any]],
    all_advisories: list[dict[str, Any]],
    all_discussions: list[dict[str, Any]],
    lens_merged_all: list[dict[str, Any]],
    lens_open_all: list[dict[str, Any]],
    lens_latest_release: dict[str, Any] | None,
    issues_created: int,
    issues_updated: int,
    hot_issues: list[dict[str, Any]],
    main_rust_commits: list[dict[str, Any]],
) -> dict[str, Any]:
    since_dt = parse_iso_utc(since_iso)
    until_dt = parse_iso_utc(until_iso)
    generated_at = format_iso_utc(datetime.now(timezone.utc))

    # Pre-index security PRs across the fetched span so backport PRs inherit security status
    known_security_kinds: dict[int, str] = {}
    for n in all_merged_prs:
        t = n.get("title") or ""
        ct, cs, _brk, _d = parse_cc_title(t)
        lbs = [lb["name"] for lb in (n.get("labels") or {}).get("nodes") or [] if lb]
        fps = [f.get("path", "") for f in (n.get("files") or {}).get("nodes") or [] if f]
        is_sec, skind = detect_security(t, ct, cs, lbs, fps)
        if is_sec:
            known_security_kinds[int(n["number"])] = skind

    # --- Slice PRs in [since_dt, until_dt] ---
    day_raw_prs = [
        n for n in all_merged_prs
        if since_dt <= parse_iso_utc(n["mergedAt"]) <= until_dt
    ]
    day_raw_prs.sort(key=lambda x: x["mergedAt"], reverse=True)

    prs_out: list[dict[str, Any]] = []
    rust_changes: list[dict[str, Any]] = []
    breaking_changes: list[dict[str, Any]] = []
    security_items: list[dict[str, Any]] = []
    crate_stats: dict[str, dict[str, Any]] = {}
    cat_buckets: dict[str, list[dict[str, Any]]] = {cid: [] for cid, _ in CATEGORIES_ORDER}
    merged_commit_shas: set[str] = set()

    main_prs = 0
    rc_prs = 0
    lts_prs = 0
    rust_ws = 0
    rust_br = 0
    rust_ot = 0
    rust_add_total = 0
    rust_del_total = 0

    for node in day_raw_prs:
        num = int(node["number"])
        title = node.get("title") or ""
        url = node.get("url") or f"https://github.com/{REPO_FULL}/pull/{num}"
        author = (node.get("author") or {}).get("login") or "ghost"
        merged_at = node["mergedAt"]
        base_ref = node.get("baseRefName") or "main"
        additions = int(node.get("additions") or 0)
        deletions = int(node.get("deletions") or 0)
        changed_files = int(node.get("changedFiles") or 0)
        labels = [lb["name"] for lb in (node.get("labels") or {}).get("nodes") or [] if lb]
        files = [f for f in (node.get("files") or {}).get("nodes") or [] if f]
        file_paths = [f.get("path", "") for f in files]
        mc_oid = (node.get("mergeCommit") or {}).get("oid")
        if mc_oid:
            merged_commit_shas.add(mc_oid)

        if base_ref == "main":
            main_prs += 1
        elif base_ref.startswith(("rc/", "release/", "stable/")):
            rc_prs += 1
        elif base_ref.startswith("lts/"):
            lts_prs += 1

        cc_type, cc_scope, is_breaking, _desc = parse_cc_title(title)
        if any(lb.lower() in ("breaking", "breaking-change", "breaking change") for lb in labels):
            is_breaking = True

        is_security, sec_kind = detect_security(title, cc_type, cc_scope, labels, file_paths)
        if not is_security and "backport" in title.lower():
            for ref_num_str in re.findall(r"#(\d+)", title):
                ref_num = int(ref_num_str)
                if ref_num in known_security_kinds:
                    is_security = True
                    sec_kind = known_security_kinds[ref_num]
                    break
        rust_tier, crates, rust_files, rust_add, rust_del = classify_pr_rust(files, title, cc_scope)
        category = classify_category(title, cc_type, cc_scope, is_breaking, is_security, file_paths)

        pr_entry = {
            "number": num,
            "title": title,
            "summary_zh": "",
            "url": url,
            "author": author,
            "merged_at": merged_at,
            "base_ref": base_ref,
            "cc_type": cc_type,
            "cc_scope": cc_scope,
            "is_breaking": is_breaking,
            "is_security": is_security,
            "category": category,
            "rust_tier": rust_tier,
            "crates": crates,
            "additions": additions,
            "deletions": deletions,
            "changed_files": changed_files,
        }
        prs_out.append(pr_entry)
        cat_buckets[category].append(pr_entry)

        if rust_tier is not None:
            if rust_tier == "workspace":
                rust_ws += 1
            elif rust_tier == "bridge":
                rust_br += 1
            else:
                rust_ot += 1
            rust_add_total += rust_add
            rust_del_total += rust_del

            rust_changes.append(
                {
                    "number": num,
                    "title": title,
                    "summary_zh": "",
                    "url": url,
                    "author": author,
                    "merged_at": merged_at,
                    "base_ref": base_ref,
                    "cc_type": cc_type,
                    "cc_scope": cc_scope,
                    "is_breaking": is_breaking,
                    "tier": rust_tier,
                    "crates": crates,
                    "rust_additions": rust_add,
                    "rust_deletions": rust_del,
                    "total_additions": additions,
                    "total_deletions": deletions,
                    "rust_files": rust_files,
                }
            )

            # Aggregate per-crate additions/deletions for workspace tier
            if rust_tier == "workspace":
                if crates == ["workspace-root"]:
                    st = crate_stats.setdefault(
                        "workspace-root",
                        {"crate": "workspace-root", "pr_count": 0, "additions": 0, "deletions": 0, "pr_numbers": []},
                    )
                    st["pr_count"] += 1
                    st["pr_numbers"].append(num)
                    st["additions"] += rust_add
                    st["deletions"] += rust_del
                else:
                    crate_loc: dict[str, list[int]] = defaultdict(lambda: [0, 0])
                    for rf in rust_files:
                        cm = RE_RUST_CRATE.match(rf["path"])
                        if cm:
                            cname = cm.group(1)
                            crate_loc[cname][0] += rf["additions"]
                            crate_loc[cname][1] += rf["deletions"]
                    for cname in crates:
                        st = crate_stats.setdefault(
                            cname,
                            {"crate": cname, "pr_count": 0, "additions": 0, "deletions": 0, "pr_numbers": []},
                        )
                        st["pr_count"] += 1
                        st["pr_numbers"].append(num)
                        st["additions"] += crate_loc[cname][0]
                        st["deletions"] += crate_loc[cname][1]

        if is_breaking:
            breaking_changes.append(
                {
                    "number": num,
                    "title": title,
                    "summary_zh": "",
                    "url": url,
                    "base_ref": base_ref,
                    "source": "pr",
                }
            )

        if is_security:
            security_items.append(
                {
                    "number": num,
                    "title": title,
                    "summary_zh": "",
                    "url": url,
                    "base_ref": base_ref,
                    "kind": sec_kind,
                }
            )

    # Sort rust_changes: workspace -> bridge -> other, then merged_at desc
    tier_sort = {"workspace": 0, "bridge": 1, "other": 2}
    rust_changes.sort(key=lambda r: (tier_sort.get(r["tier"], 9), -(parse_iso_utc(r["merged_at"]).timestamp())))

    # Sort rust_crates: pr_count desc, then LOC desc, then name asc
    rust_crates_out = sorted(
        crate_stats.values(),
        key=lambda c: (-c["pr_count"], -(c["additions"] + c["deletions"]), c["crate"]),
    )

    # --- Releases in window ---
    day_releases_out: list[dict[str, Any]] = []
    seen_breaking_nums = {b["number"] for b in breaking_changes if b.get("number")}

    for rel in all_releases:
        pub = rel.get("published_at")
        if not pub:
            continue
        pub_dt = parse_iso_utc(pub)
        if not (since_dt <= pub_dt <= until_dt):
            continue
        tag = rel.get("tag_name") or ""
        name = rel.get("name") or tag
        prerelease = bool(rel.get("prerelease"))
        channel = classify_release_channel(tag, name, prerelease)
        pr_count, action_required, highlights = parse_release_body(rel.get("body") or "")
        summary_zh = build_release_summary_zh(tag, channel, pr_count, action_required, highlights)
        day_releases_out.append(
            {
                "tag": tag,
                "name": name,
                "channel": channel,
                "prerelease": prerelease,
                "published_at": pub,
                "url": rel.get("html_url") or "",
                "pr_count": pr_count,
                "action_required": action_required,
                "highlights": highlights,
                "summary_zh": summary_zh,
            }
        )
        # Also surface release Action Required entries into breaking_changes if not already listed
        for ar in action_required:
            m = re.search(r"#(\d+)", ar)
            pr_num = int(m.group(1)) if m else 0
            if pr_num and pr_num in seen_breaking_nums:
                continue
            if pr_num:
                seen_breaking_nums.add(pr_num)
            breaking_changes.append(
                {
                    "number": pr_num,
                    "title": re.sub(r"\*\*([^*]+)\*\*", r"\1", ar),
                    "summary_zh": "",
                    "url": f"https://github.com/{REPO_FULL}/pull/{pr_num}" if pr_num else (rel.get("html_url") or ""),
                    "base_ref": tag,
                    "source": f"release:{tag}",
                }
            )

    day_releases_out.sort(key=lambda r: r["published_at"], reverse=True)
    latest_channel_releases = compute_latest_channel_releases(all_releases, until_iso)

    # --- Categories summary (all 8 categories) ---
    categories_out: list[dict[str, Any]] = []
    for cid, cname in CATEGORIES_ORDER:
        bucket = cat_buckets[cid]
        tb = Counter(p["cc_type"] for p in bucket)
        categories_out.append(
            {
                "id": cid,
                "name_zh": cname,
                "count": len(bucket),
                "rust_count": sum(1 for p in bucket if p["rust_tier"] is not None),
                "type_breakdown": dict(tb.most_common()),
                "highlights_zh": build_category_highlights_zh(cid, bucket),
            }
        )
    categories_out.sort(key=lambda c: (-c["count"], c["id"]))

    # --- Security advisories published in window ---
    day_advisories: list[dict[str, Any]] = []
    for adv in all_advisories:
        pub = adv.get("published_at")
        if not pub:
            continue
        if since_dt <= parse_iso_utc(pub) <= until_dt:
            day_advisories.append(
                {
                    "ghsa_id": adv.get("ghsa_id") or "",
                    "cve_id": adv.get("cve_id"),
                    "severity": (adv.get("severity") or "unknown").lower(),
                    "summary": adv.get("summary") or "",
                    "published_at": pub,
                    "url": adv.get("html_url") or "",
                }
            )

    # --- Discussions (updated in window + recent Announcements + pinned #48869) ---
    day_discussions: list[dict[str, Any]] = []
    for d in all_discussions:
        upd = d.get("updatedAt") or ""
        cat_name = (d.get("category") or {}).get("name") or ""
        num = int(d.get("number") or 0)
        in_window = bool(upd) and (since_dt <= parse_iso_utc(upd) <= until_dt)
        is_pinned_rust = num == RUST_MIGRATION_DISCUSSION_NUMBER
        is_recent_announcement = cat_name.lower() == "announcements" and bool(upd) and parse_iso_utc(upd) <= until_dt
        if in_window or is_pinned_rust or is_recent_announcement:
            day_discussions.append(
                {
                    "number": num,
                    "title": d.get("title") or "",
                    "category": cat_name,
                    "url": d.get("url") or "",
                    "comments": int((d.get("comments") or {}).get("totalCount") or 0),
                    "updated_at": upd,
                }
            )
    # Sort: in-window first, then pinned Rust migration, then newest updatedAt
    day_discussions.sort(
        key=lambda d: (
            1 if (d["updated_at"] and since_dt <= parse_iso_utc(d["updated_at"]) <= until_dt) else 0,
            1 if d["number"] == RUST_MIGRATION_DISCUSSION_NUMBER else 0,
            d["updated_at"],
        ),
        reverse=True,
    )
    day_discussions = day_discussions[:10]

    # --- BerriAI/lens companion repo ---
    lens_merged_day: list[dict[str, Any]] = []
    for n in lens_merged_all:
        ma = n.get("mergedAt")
        if not ma or not (since_dt <= parse_iso_utc(ma) <= until_dt):
            continue
        files_nodes = (n.get("files") or {}).get("nodes") or []
        rs_count = sum(1 for f in files_nodes if f and str(f.get("path", "")).endswith(".rs"))
        lens_merged_day.append(
            {
                "number": int(n["number"]),
                "title": n.get("title") or "",
                "url": n.get("url") or "",
                "author": (n.get("author") or {}).get("login") or "ghost",
                "merged_at": ma,
                "rust_files_count": rs_count,
            }
        )

    lens_open_day: list[dict[str, Any]] = []
    for n in lens_open_all:
        ca = n.get("createdAt")
        if not ca or not (since_dt <= parse_iso_utc(ca) <= until_dt):
            continue
        files_nodes = (n.get("files") or {}).get("nodes") or []
        rs_count = sum(1 for f in files_nodes if f and str(f.get("path", "")).endswith(".rs"))
        lens_open_day.append(
            {
                "number": int(n["number"]),
                "title": n.get("title") or "",
                "url": n.get("url") or "",
                "author": (n.get("author") or {}).get("login") or "ghost",
                "created_at": ca,
                "rust_files_count": rs_count,
            }
        )

    # --- Cross-check main branch litellm/rust commits ---
    day_main_rust_commits = [
        c for c in main_rust_commits
        if c.get("commit", {}).get("committer", {}).get("date")
        and since_dt <= parse_iso_utc(c["commit"]["committer"]["date"]) <= until_dt
    ]
    unmatched_rust_shas = [
        c["sha"][:10]
        for c in day_main_rust_commits
        if c.get("sha") not in merged_commit_shas
    ]
    if unmatched_rust_shas:
        print(
            f"  [cross-check {date_str}] {len(unmatched_rust_shas)} main litellm/rust commit(s) "
            f"not directly mapped to PR mergeCommit SHA (e.g. direct push / rebase): {unmatched_rust_shas[:5]}",
            file=sys.stderr,
        )
    else:
        print(
            f"  [cross-check {date_str}] 100% recall verified: {len(day_main_rust_commits)}/{len(day_main_rust_commits)} "
            f"main litellm/rust commits matched merged PRs",
            file=sys.stderr,
        )

    stats = {
        "releases": len(day_releases_out),
        "merged_prs": len(prs_out),
        "main_prs": main_prs,
        "rc_prs": rc_prs,
        "lts_prs": lts_prs,
        "rust_workspace_prs": rust_ws,
        "rust_bridge_prs": rust_br,
        "rust_other_prs": rust_ot,
        "rust_total_prs": rust_ws + rust_br + rust_ot,
        "rust_additions": rust_add_total,
        "rust_deletions": rust_del_total,
        "breaking_changes": len(breaking_changes),
        "security_fixes": len(security_items),
        "issues_created": issues_created,
        "issues_updated": issues_updated,
        "lens_merged_prs": len(lens_merged_day),
        "lens_open_prs_new": len(lens_open_day),
    }

    report: dict[str, Any] = {
        "date": date_str,
        "timezone": TIMEZONE_NAME,
        "window_start": since_iso,
        "window_end": until_iso,
        "generated_at": generated_at,
        "ai_enriched": False,
        "headline_zh": "",
        "executive_summary_zh": [],
        "rust_spotlight_zh": "",
        "stats": stats,
        "releases": day_releases_out,
        "latest_channel_releases": latest_channel_releases,
        "rust_crates": rust_crates_out,
        "rust_changes": rust_changes,
        "categories": categories_out,
        "prs": prs_out,
        "breaking_changes": breaking_changes,
        "security_items": security_items,
        "community": {
            "issues_created": issues_created,
            "issues_updated": issues_updated,
            "hot_issues": hot_issues,
            "discussions": day_discussions,
            "security_advisories": day_advisories,
        },
        "lens": {
            "repo": LENS_FULL,
            "merged_prs": lens_merged_day,
            "new_open_prs": lens_open_day,
            "latest_release": lens_latest_release,
        },
    }

    headline_zh, exec_summary, rust_spotlight = build_default_narratives(report)
    report["headline_zh"] = headline_zh
    report["executive_summary_zh"] = exec_summary
    report["rust_spotlight_zh"] = rust_spotlight
    return report


# ---------------------------------------------------------------------------
# Markdown Renderer (`reports/YYYY-MM-DD.md`)
# ---------------------------------------------------------------------------


def render_markdown(report: dict[str, Any]) -> str:
    """Render a complete, readable Chinese Markdown daily report from report JSON."""
    d = report["date"]
    st = report["stats"]
    lcr = report.get("latest_channel_releases") or {}
    lines: list[str] = []

    lines.append(f"# LiteLLM 社区每日雷达 — {d}")
    lines.append("")
    lines.append(f"> **{report.get('headline_zh', '')}**")
    lines.append("")
    lines.append(
        f"- **统计窗口**：`{format_utc8(report['window_start'])}` → `{format_utc8(report['window_end'])}` "
        f"（UTC: `{report['window_start']}` .. `{report['window_end']}`）"
    )
    lines.append(
        f"- **摘要状态**：{'AI 深度精炼' if report.get('ai_enriched') else '自动结构化采集'} | "
        f"生成时间：`{report.get('generated_at', '')}`"
    )
    ver_chips = []
    for label, key in (("Stable", "stable"), ("LTS", "lts"), ("RC/Dev", "prerelease")):
        v = lcr.get(key)
        if v and v.get("tag"):
            ver_chips.append(f"{label}: [{v['tag']}]({v.get('url', '')})")
    if ver_chips:
        lines.append(f"- **当前活跃版本**：{' | '.join(ver_chips)}")
    lines.append("")

    # Core Metrics Table
    lines.append("## 核心指标")
    lines.append("")
    lines.append("| 指标 | 数值 | 细分说明 |")
    lines.append("|---|---:|---|")
    lines.append(f"| 新发布 Release | {st['releases']} | 涵盖 Stable / LTS / RC / Dev 通道 |")
    lines.append(
        f"| 社区合入 PR | {st['merged_prs']} | main: {st['main_prs']} / rc: {st['rc_prs']} / lts: {st['lts_prs']} |"
    )
    lines.append(
        f"| Rust Workspace PR | {st['rust_workspace_prs']} | `litellm/rust/` 核心代码与 Crate |"
    )
    lines.append(
        f"| Rust Bridge & Router PR | {st['rust_bridge_prs']} | `rust_bridge` / `router_rust` / `rust_forward` |"
    )
    lines.append(
        f"| Rust 总改动规模 | {st['rust_total_prs']} PR | 含测试与打包 {st['rust_other_prs']} PR，代码 `+{st['rust_additions']} / -{st['rust_deletions']}` |"
    )
    lines.append(
        f"| 安全与破坏性变更 | {st['security_fixes'] + st['breaking_changes']} | 破坏性/需关注 {st['breaking_changes']} / 安全修复 {st['security_fixes']} |"
    )
    lines.append(
        f"| 社区 Issue 活跃度 | {st['issues_created']} / {st['issues_updated']} | 新建 / 更新 |"
    )
    lines.append(
        f"| BerriAI/lens（伴随 Rust 仓库） | {st['lens_merged_prs']} / {st['lens_open_prs_new']} | 合入 PR / 新开 PR |"
    )
    lines.append("")

    # Executive Summary
    lines.append("## 今日核心摘要")
    lines.append("")
    for bullet in report.get("executive_summary_zh") or []:
        lines.append(f"- {bullet}")
    lines.append("")

    # Releases
    lines.append("## 版本发布（Releases）")
    lines.append("")
    releases = report.get("releases") or []
    if not releases:
        lines.append("本统计窗口内无新 Release 发布。")
        lines.append("")
    else:
        for rel in releases:
            ch_label = {"stable": "Stable", "lts": "LTS", "rc": "RC", "dev": "Dev"}.get(rel["channel"], rel["channel"])
            lines.append(
                f"### [{rel['tag']}]({rel['url']}) — `{ch_label}`（发布于 `{format_utc8(rel['published_at'])}`）"
            )
            lines.append("")
            if rel.get("summary_zh"):
                lines.append(f"{rel['summary_zh']}")
                lines.append("")
            if rel.get("action_required"):
                lines.append("**Action Required（升级必读）：**")
                for ar in rel["action_required"]:
                    lines.append(f"- {ar}")
                lines.append("")
            if rel.get("highlights"):
                lines.append("**重点变更：**")
                for h in rel["highlights"][:10]:
                    lines.append(f"- {h}")
                lines.append("")

    # Rust Spotlight
    lines.append("## Rust 改动深度专题")
    lines.append("")
    if report.get("rust_spotlight_zh"):
        lines.append(report["rust_spotlight_zh"])
        lines.append("")

    rust_crates = report.get("rust_crates") or []
    if rust_crates:
        lines.append("### 活跃 Crate 改动榜（`litellm/rust/crates/`）")
        lines.append("")
        lines.append("| Crate | PR 数 | 净增删行 | 涉及 PR |")
        lines.append("|---|---:|---:|---|")
        for c in rust_crates[:15]:
            pr_links = ", ".join(f"[#{n}](https://github.com/{REPO_FULL}/pull/{n})" for n in c["pr_numbers"][:8])
            lines.append(f"| `{c['crate']}` | {c['pr_count']} | `+{c['additions']} / -{c['deletions']}` | {pr_links} |")
        lines.append("")

    rust_changes = report.get("rust_changes") or []
    tier_titles = [
        ("workspace", "Tier 1 · Cargo Workspace 核心改动（`litellm/rust/`）"),
        ("bridge", "Tier 2 · Python 桥接与 Router 层（`rust_bridge` / `router_rust`）"),
        ("other", "Tier 3 · Rust 测试与 Maturin 打包"),
    ]
    for tier_key, tier_heading in tier_titles:
        subset = [r for r in rust_changes if r["tier"] == tier_key]
        if not subset:
            continue
        lines.append(f"### {tier_heading}（{len(subset)}）")
        lines.append("")
        for r in subset:
            crate_str = f" · Crates: `{'`, `'.join(r['crates'])}`" if r.get("crates") else ""
            lines.append(
                f"- **[#{r['number']}]({r['url']})** `{r['base_ref']}` (`+{r['rust_additions']}/-{r['rust_deletions']}`"
                f"{crate_str}) by `@{r['author']}` — {r['title']}"
            )
            if r.get("summary_zh"):
                lines.append(f"  - 中文解读：{r['summary_zh']}")
            top_files = ", ".join(f"`{f['path']}` (+{f['additions']}/-{f['deletions']})" for f in (r.get("rust_files") or [])[:5])
            if len(r.get("rust_files") or []) > 5:
                top_files += f" 等共 {len(r['rust_files'])} 个文件"
            if top_files:
                lines.append(f"  - 涉及文件：{top_files}")
        lines.append("")

    # Companion Lens repo
    lens = report.get("lens") or {}
    lines.append("### 伴随 Rust 仓库：`BerriAI/lens`")
    lines.append("")
    lr = lens.get("latest_release")
    if lr and lr.get("tag"):
        lines.append(f"- 最新 Release：[{lr['tag']}]({lr.get('url', '')})（发布于 `{lr.get('published_at', '')}`）")
    l_merged = lens.get("merged_prs") or []
    l_open = lens.get("new_open_prs") or []
    lines.append(f"- 本周期合入 PR：{len(l_merged)} 个；新开 PR：{len(l_open)} 个")
    for p in l_merged:
        lines.append(
            f"  - [Merged] [#{p['number']}]({p['url']}) {p['title']} (`@{p['author']}`, {p['rust_files_count']} `.rs` files)"
        )
    for p in l_open:
        lines.append(
            f"  - [Open] [#{p['number']}]({p['url']}) {p['title']} (`@{p['author']}`, {p['rust_files_count']} `.rs` files)"
        )
    lines.append("")

    # Feature Categories
    lines.append("## 每日功能修改（8 大领域分布）")
    lines.append("")
    lines.append("| 领域 | PR 数 | 含 Rust 改动 | 类型分布 |")
    lines.append("|---|---:|---:|---|")
    for c in report.get("categories") or []:
        tb = ", ".join(f"{k}:{v}" for k, v in (c.get("type_breakdown") or {}).items()) or "-"
        lines.append(f"| {c['name_zh']} | {c['count']} | {c['rust_count']} | `{tb}` |")
    lines.append("")

    prs_by_cat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in report.get("prs") or []:
        prs_by_cat[p["category"]].append(p)

    for c in report.get("categories") or []:
        if c["count"] == 0:
            continue
        lines.append(f"### {c['name_zh']}（{c['count']}）")
        lines.append("")
        if c.get("highlights_zh"):
            for h in c["highlights_zh"]:
                lines.append(f"- **亮点**：{h}")
            lines.append("")
        bucket = prs_by_cat.get(c["id"]) or []
        for p in bucket[:25]:
            rust_badge = f" `[Rust:{p['rust_tier']}]`" if p.get("rust_tier") else ""
            zh = f" — {p['summary_zh']}" if p.get("summary_zh") else ""
            lines.append(
                f"- [#{p['number']}]({p['url']}) `{p['base_ref']}`{rust_badge} {p['title']}{zh} (`@{p['author']}`)"
            )
        if len(bucket) > 25:
            lines.append(f"- *… 另有 {len(bucket) - 25} 个 PR，详见完整 JSON 数据或网页端交互浏览。*")
        lines.append("")

    # Breaking & Security
    lines.append("## 破坏性变更与安全动态")
    lines.append("")
    bcs = report.get("breaking_changes") or []
    secs = report.get("security_items") or []
    advs = (report.get("community") or {}).get("security_advisories") or []

    if bcs:
        lines.append("### 破坏性变更 / 升级必读")
        lines.append("")
        for b in bcs:
            num_txt = f"[#{b['number']}]({b['url']})" if b.get("number") else f"[Release]({b['url']})"
            zh = f" — {b['summary_zh']}" if b.get("summary_zh") else ""
            lines.append(f"- {num_txt} (`{b['base_ref']}`, `{b['source']}`) {b['title']}{zh}")
        lines.append("")

    if secs:
        lines.append("### 安全加固与漏洞修复")
        lines.append("")
        for s in secs:
            zh = f" — {s['summary_zh']}" if s.get("summary_zh") else ""
            lines.append(f"- [#{s['number']}]({s['url']}) `{s['kind']}` `{s['base_ref']}` {s['title']}{zh}")
        lines.append("")

    if advs:
        lines.append("### GitHub 安全公告（Security Advisories）")
        lines.append("")
        for a in advs:
            lines.append(
                f"- **[{a['ghsa_id']}]({a['url']})** `{a['severity'].upper()}` — {a['summary']}（发布于 `{format_utc8(a['published_at'])}`）"
            )
        lines.append("")

    if not bcs and not secs and not advs:
        lines.append("本周期无破坏性变更或新增安全公告。")
        lines.append("")

    # Community
    comm = report.get("community") or {}
    lines.append("## 社区热点（Issues & Discussions）")
    lines.append("")
    lines.append(f"- 新建 Issue：**{comm.get('issues_created', 0)}** | 更新 Issue：**{comm.get('issues_updated', 0)}**")
    lines.append("")
    hot_issues = comm.get("hot_issues") or []
    if hot_issues:
        lines.append("### 重点与高优 Issues")
        lines.append("")
        for iss in hot_issues:
            prio_tag = f"`{iss['priority'].upper()}` " if iss.get("priority") else ""
            zh = f" — {iss['summary_zh']}" if iss.get("summary_zh") else ""
            lines.append(
                f"- {prio_tag}[#{iss['number']}]({iss['url']}) [{iss['state']}] ({iss['comments']} 评论) {iss['title']}{zh}"
            )
        lines.append("")

    discs = comm.get("discussions") or []
    if discs:
        lines.append("### 活跃 Discussions 与核心公告追踪")
        lines.append("")
        for disc in discs:
            lines.append(
                f"- `[{disc['category']}]` [#{disc['number']}]({disc['url']}) ({disc['comments']} 评论, 更新于 `{format_utc8(disc['updated_at'])}`) {disc['title']}"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# Index Rebuilder (`data/index.json`)
# ---------------------------------------------------------------------------


def rebuild_index_json() -> dict[str, Any]:
    """Scan all `data/reports/*.json`, sort newest-first, and write `data/index.json`."""
    REPORTS_JSON_DIR.mkdir(parents=True, exist_ok=True)
    report_files = sorted(REPORTS_JSON_DIR.glob("????-??-??.json"), reverse=True)

    days_entries: list[dict[str, Any]] = []
    latest_releases: dict[str, Any] = {"stable": None, "lts": None, "prerelease": None}

    for fp in report_files:
        with fp.open("r", encoding="utf-8") as fh:
            rep = json.load(fh)
        d = rep["date"]
        if not days_entries:
            lcr = rep.get("latest_channel_releases") or {}
            latest_releases = {
                "stable": lcr.get("stable"),
                "lts": lcr.get("lts"),
                "prerelease": lcr.get("prerelease"),
            }
        days_entries.append(
            {
                "date": d,
                "window_start": rep["window_start"],
                "window_end": rep["window_end"],
                "report_path": f"data/reports/{d}.json",
                "markdown_path": f"reports/{d}.md",
                "ai_enriched": bool(rep.get("ai_enriched", False)),
                "headline_zh": rep.get("headline_zh", ""),
                "stats": rep["stats"],
            }
        )

    index_obj = {
        "generated_at": format_iso_utc(datetime.now(timezone.utc)),
        "repo": REPO_FULL,
        "companion_repos": [LENS_FULL],
        "latest_date": days_entries[0]["date"] if days_entries else None,
        "latest_releases": latest_releases,
        "days": days_entries,
    }

    INDEX_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    with INDEX_JSON_PATH.open("w", encoding="utf-8") as fh:
        json.dump(index_obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    return index_obj


def write_day_outputs(report: dict[str, Any]) -> None:
    """Write `data/reports/YYYY-MM-DD.json` and `reports/YYYY-MM-DD.md`."""
    d = report["date"]
    REPORTS_JSON_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_MD_DIR.mkdir(parents=True, exist_ok=True)

    json_path = REPORTS_JSON_DIR / f"{d}.json"
    md_path = REPORTS_MD_DIR / f"{d}.md"

    with json_path.open("w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    md_text = render_markdown(report)
    with md_path.open("w", encoding="utf-8") as fh:
        fh.write(md_text)


# ---------------------------------------------------------------------------
# Render-Only Mode (Preserves AI Enrichment)
# ---------------------------------------------------------------------------


def run_render_only(target: str) -> None:
    """Re-render Markdown and rebuild `data/index.json` without hitting GitHub."""
    if target.lower() == "all":
        files = sorted(REPORTS_JSON_DIR.glob("????-??-??.json"))
    else:
        # Validate date string
        date.fromisoformat(target)
        fp = REPORTS_JSON_DIR / f"{target}.json"
        if not fp.exists():
            raise FileNotFoundError(f"Report JSON not found: {fp}")
        files = [fp]

    for fp in files:
        with fp.open("r", encoding="utf-8") as fh:
            report = json.load(fh)
        md_text = render_markdown(report)
        REPORTS_MD_DIR.mkdir(parents=True, exist_ok=True)
        md_path = REPORTS_MD_DIR / f"{report['date']}.md"
        with md_path.open("w", encoding="utf-8") as fh:
            fh.write(md_text)
        print(f"[render-only] Regenerated {md_path.relative_to(ROOT_DIR)} (ai_enriched={report.get('ai_enriched')})")

    idx = rebuild_index_json()
    print(f"[render-only] Rebuilt {INDEX_JSON_PATH.relative_to(ROOT_DIR)} ({len(idx['days'])} days)")


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Collect daily LiteLLM community & Rust changes into JSON and Markdown."
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Target Asia/Shanghai date (YYYY-MM-DD). Defaults to today in Asia/Shanghai.",
    )
    parser.add_argument(
        "--since",
        default=None,
        help="Override window start ISO8601 UTC timestamp (e.g. 2026-12-22T01:00:00Z).",
    )
    parser.add_argument(
        "--until",
        default=None,
        help="Override window end ISO8601 UTC timestamp (e.g. 2026-12-23T06:55:00Z).",
    )
    parser.add_argument(
        "--backfill",
        type=int,
        default=0,
        help="Collect the last N days ending on --date (or today UTC+8) in a single batched run.",
    )
    parser.add_argument(
        "--render-only",
        default=None,
        metavar="YYYY-MM-DD|all",
        help="Skip GitHub API; re-render reports/<date>.md and rebuild data/index.json preserving AI-enriched fields.",
    )
    parser.add_argument(
        "--use-urllib",
        action="store_true",
        help="Force urllib + GH_TOKEN/GITHUB_TOKEN instead of `gh api`.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.render_only:
        run_render_only(args.render_only)
        return 0

    end_date_str = args.date or today_shanghai()
    end_date = date.fromisoformat(end_date_str)

    # Compute list of (date_str, since_iso, until_iso)
    windows: list[tuple[str, str, str]] = []
    if args.backfill and args.backfill > 0:
        for offset in range(args.backfill - 1, -1, -1):
            d_str = (end_date - timedelta(days=offset)).isoformat()
            s_iso, u_iso = default_window_for_date(d_str)
            # Allow --until override on the latest day of a backfill
            if offset == 0 and args.until:
                u_iso = format_iso_utc(parse_iso_utc(args.until))
            windows.append((d_str, s_iso, u_iso))
    else:
        s_iso, u_iso = default_window_for_date(end_date_str)
        if args.since:
            s_iso = format_iso_utc(parse_iso_utc(args.since))
        if args.until:
            u_iso = format_iso_utc(parse_iso_utc(args.until))
        windows.append((end_date_str, s_iso, u_iso))

    earliest_since = min(w[1] for w in windows)
    latest_until = max(w[2] for w in windows)

    print(
        f"[collect] Collecting {len(windows)} day(s) for {REPO_FULL} "
        f"(span: {earliest_since} .. {latest_until})",
        file=sys.stderr,
    )

    gh = GitHubClient(prefer_urllib=args.use_urllib)

    # Batched shared fetches (1x across entire date span)
    print("[collect] 1/6 Fetching merged PRs via authoritative GraphQL pagination...", file=sys.stderr)
    all_merged_prs = fetch_merged_prs_range(gh, earliest_since, latest_until)
    print(f"  -> {len(all_merged_prs)} merged PRs fetched in span", file=sys.stderr)

    print("[collect] 2/6 Cross-checking main branch litellm/rust commits...", file=sys.stderr)
    main_rust_commits = fetch_main_rust_commits_range(gh, earliest_since, latest_until)

    print("[collect] 3/6 Fetching releases...", file=sys.stderr)
    all_releases = fetch_releases(gh)

    print("[collect] 4/6 Fetching security advisories...", file=sys.stderr)
    all_advisories = fetch_security_advisories(gh)

    print("[collect] 5/6 Fetching discussions...", file=sys.stderr)
    all_discussions = fetch_discussions(gh)

    print("[collect] 6/6 Fetching companion Rust repo BerriAI/lens...", file=sys.stderr)
    lens_merged, lens_open, lens_latest = fetch_lens_data(gh)

    # Build & write each day
    for d_str, s_iso, u_iso in windows:
        print(f"[day {d_str}] Fetching issues ({s_iso} .. {u_iso})...", file=sys.stderr)
        issues_created, issues_updated, hot_issues = fetch_day_issues(gh, s_iso, u_iso)

        report = build_day_report(
            date_str=d_str,
            since_iso=s_iso,
            until_iso=u_iso,
            all_merged_prs=all_merged_prs,
            all_releases=all_releases,
            all_advisories=all_advisories,
            all_discussions=all_discussions,
            lens_merged_all=lens_merged,
            lens_open_all=lens_open,
            lens_latest_release=lens_latest,
            issues_created=issues_created,
            issues_updated=issues_updated,
            hot_issues=hot_issues,
            main_rust_commits=main_rust_commits,
        )
        write_day_outputs(report)
        st = report["stats"]
        print(
            f"[day {d_str}] DONE: PRs={st['merged_prs']} "
            f"(main={st['main_prs']}, rc={st['rc_prs']}, lts={st['lts_prs']}), "
            f"Releases={st['releases']}, "
            f"Rust={st['rust_total_prs']} (ws={st['rust_workspace_prs']}, br={st['rust_bridge_prs']}, ot={st['rust_other_prs']}, +{st['rust_additions']}/-{st['rust_deletions']}), "
            f"Breaking={st['breaking_changes']}, Security={st['security_fixes']}, "
            f"Issues={st['issues_created']}/{st['issues_updated']}, "
            f"Lens={st['lens_merged_prs']}/{st['lens_open_prs_new']}"
        )

    idx = rebuild_index_json()
    print(f"[index] Updated data/index.json with {len(idx['days'])} day(s), latest_date={idx['latest_date']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
