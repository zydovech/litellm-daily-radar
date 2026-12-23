#!/usr/bin/env python3
"""
LiteLLM Daily Radar — Data Collector & Markdown Renderer.

Stdlib-only Python 3.12 script that collects authoritative daily engineering
activity for BerriAI/litellm (with deep Rust tracking, batched Issue Dynamic
Discussions, and GitHub Discussions), companion Rust repo BerriAI/lens, and
official LiteLLM blog/changelog updates (`BerriAI/litellm-docs` + Atom/RSS),
writes structured JSON reports (`data/reports/YYYY-MM-DD.json`), rebuilds
`data/index.json`, and renders Chinese Markdown digests (`reports/YYYY-MM-DD.md`).

Uses read-only `gh api` when `gh` is available, with automatic fallback to
`urllib.request` using `GH_TOKEN` / `GITHUB_TOKEN`.
"""

from __future__ import annotations

import argparse
import base64
import email.utils
import html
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
import xml.etree.ElementTree as ET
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

DOCS_OWNER = "BerriAI"
DOCS_NAME = "litellm-docs"
DOCS_FULL = f"{DOCS_OWNER}/{DOCS_NAME}"

BLOG_ATOM_URL = "https://docs.litellm.ai/blog/atom.xml"
CHANGELOG_RSS_URL = "https://docs.litellm.ai/release_notes/rss.xml"
ANNOUNCEMENTS_CATEGORY_ID = "DIC_kwDOKALCgc4CYi1E"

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
# Issue & Community Filtering Rules (Verified Against Live Data)
# ---------------------------------------------------------------------------

BOT_EXACT_LOGINS = {
    "github-actions",
    "github-actions[bot]",
    "dependabot",
    "dependabot[bot]",
    "stale",
    "stale[bot]",
    "coderabbitai",
    "coderabbitai[bot]",
    "greptile-apps",
    "greptile-apps[bot]",
    "codecov",
    "codecov[bot]",
    "linear",
    "linear[bot]",
}

MAINTAINER_EXACT_LOGINS = {
    "krrishdholakia",
    "ishaan-jaff",
    "manouchehri",
    "yusufbibinah",
}

RE_BERRI_LOGIN = re.compile(r"(^|[-_])berri(ai)?($|[-_\d])", re.IGNORECASE)

RE_BOILERPLATE_COMMENT = re.compile(
    r"(the fix is merged\.?\s*thanks for reporting this|"
    r"book a 30-minute chat with me|"
    r"we'd love to hear any bug reports or feature requests you have)",
    re.IGNORECASE,
)

RE_ISSUE_RUST_SIGNAL = re.compile(
    r"\b(rust|litellm/rust|crates/|pyo3|maturin|router_rust|rust_bridge|rust_forward|cargo\.toml|lens_state_blobs)\b",
    re.IGNORECASE,
)

RE_ISSUE_PERF_SIGNAL = re.compile(
    r"\b(cpu|memory|leak|bloat|latency|slow|regression|degradation|timeout|oom|overhead|429|pinning|perf|performance|throughput|benchmark)\b",
    re.IGNORECASE,
)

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
# GraphQL Queries (Read-Only — Zero Search API Calls)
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

GQL_ISSUES_RANGE = """
query($owner: String!, $name: String!, $cursor: String, $pageSize: Int!) {
  repository(owner: $owner, name: $name) {
    issues(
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
        state
        stateReason
        createdAt
        updatedAt
        closedAt
        author {
          login
        }
        authorAssociation
        labels(first: 15) {
          nodes {
            name
          }
        }
        reactions {
          totalCount
        }
        comments(last: 15) {
          totalCount
          nodes {
            author {
              login
            }
            authorAssociation
            createdAt
            bodyText
          }
        }
      }
    }
  }
}
"""

GQL_DISCUSSIONS_RICH = """
query($owner: String!, $name: String!, $pinnedNum: Int!) {
  repository(owner: $owner, name: $name) {
    discussions(first: 25, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        number
        title
        url
        createdAt
        updatedAt
        upvoteCount
        isAnswered
        author {
          login
        }
        authorAssociation
        bodyText
        category {
          name
        }
        answer {
          author {
            login
          }
          createdAt
          bodyText
        }
        comments(last: 10) {
          totalCount
          nodes {
            author {
              login
            }
            authorAssociation
            createdAt
            bodyText
            replies(last: 5) {
              totalCount
              nodes {
                author {
                  login
                }
                authorAssociation
                createdAt
                bodyText
              }
            }
          }
        }
      }
    }
    pinned: discussion(number: $pinnedNum) {
      number
      title
      url
      createdAt
      updatedAt
      upvoteCount
      isAnswered
      author {
        login
      }
      authorAssociation
      bodyText
      category {
        name
      }
      answer {
        author {
          login
        }
        createdAt
        bodyText
      }
      comments(last: 10) {
        totalCount
        nodes {
          author {
            login
          }
          authorAssociation
          createdAt
          bodyText
          replies(last: 5) {
            totalCount
            nodes {
              author {
                login
              }
              authorAssociation
              createdAt
              bodyText
            }
          }
        }
      }
    }
  }
}
"""

GQL_ANNOUNCEMENT_DISCUSSIONS = """
query($owner: String!, $name: String!, $categoryId: ID!) {
  repository(owner: $owner, name: $name) {
    discussions(
      first: 15
      categoryId: $categoryId
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      nodes {
        number
        title
        url
        createdAt
        updatedAt
        upvoteCount
        author {
          login
        }
        comments {
          totalCount
        }
        bodyText
      }
    }
  }
}
"""

GQL_LENS_FULL = """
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
    issues(first: 25, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        number
        title
        url
        state
        createdAt
        updatedAt
        author {
          login
        }
        labels(first: 10) {
          nodes {
            name
          }
        }
        comments(last: 5) {
          totalCount
          nodes {
            author {
              login
            }
            createdAt
            bodyText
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


# ---------------------------------------------------------------------------
# Community / Blog Helper Utilities (Stdlib-Only)
# ---------------------------------------------------------------------------


def clean_excerpt(text: str, max_len: int = 220) -> str:
    """Convert markdown/HTML text into a compact, single-line plain excerpt."""
    if not text:
        return ""
    s = html.unescape(text)
    # Strip fenced code blocks and HTML tags
    s = re.sub(r"```[\s\S]*?```", " [code] ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    # Strip markdown image/link boilerplate while keeping link text
    s = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    # Strip blockquote markers and excess whitespace
    s = re.sub(r"(?m)^\s*>+\s?", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def is_bot_login(login: str) -> bool:
    """Return True if a GitHub login is an automated bot account."""
    if not login:
        return True
    low = login.lower()
    if low in BOT_EXACT_LOGINS:
        return True
    if low.endswith("[bot]") or low.endswith("-bot"):
        return True
    return False


def is_boilerplate_comment(body_text: str) -> bool:
    """Return True for templated merge-thanks/triage boilerplate notices."""
    return bool(RE_BOILERPLATE_COMMENT.search(body_text or ""))


def is_maintainer(login: str, association: str = "") -> bool:
    """Detect BerriAI maintainers even when authorAssociation is CONTRIBUTOR/NONE."""
    if association in {"OWNER", "MEMBER", "COLLABORATOR"}:
        return True
    if not login:
        return False
    low = login.lower()
    if low in MAINTAINER_EXACT_LOGINS:
        return True
    return bool(RE_BERRI_LOGIN.search(low))


def _strip_yaml_quotes(val: str) -> str:
    v = val.strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        return v[1:-1]
    return v


def parse_authors_yml(text: str) -> dict[str, dict[str, str]]:
    """Minimal stdlib parser for Docusaurus `blog/authors.yml`."""
    authors: dict[str, dict[str, str]] = {}
    current_key: str | None = None
    in_nested_block = False

    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()

        if indent == 0 and ":" in stripped:
            key = stripped.split(":", 1)[0].strip()
            if key:
                current_key = key
                authors[current_key] = {"name": "", "title": "", "url": ""}
                in_nested_block = False
            continue

        if current_key is None:
            continue

        if indent == 2 and ":" in stripped:
            field, rest = stripped.split(":", 1)
            field = field.strip()
            val = _strip_yaml_quotes(rest)
            if not val:
                in_nested_block = True
            else:
                in_nested_block = False
                if field in ("name", "title", "url"):
                    authors[current_key][field] = val
        elif indent > 2 and in_nested_block:
            continue

    return authors


def parse_frontmatter(md_text: str) -> tuple[dict[str, Any], str]:
    """Minimal stdlib parser for Docusaurus YAML frontmatter in `index.md(x)`."""
    if not md_text.startswith("---"):
        return {}, md_text
    lines = md_text.splitlines()
    end_idx = -1
    for i in range(1, min(len(lines), 120)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx == -1:
        return {}, md_text

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :]).strip()
    meta: dict[str, Any] = {}
    list_key: str | None = None

    for raw in fm_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and list_key:
            item = _strip_yaml_quotes(stripped[2:])
            if item:
                meta.setdefault(list_key, []).append(item)
            continue
        if ":" in stripped and not raw.startswith(" "):
            key, rest = stripped.split(":", 1)
            key = key.strip()
            val = rest.strip()
            list_key = None
            if not val:
                meta[key] = []
                list_key = key
            elif val.startswith("[") and val.endswith("]"):
                inner = val[1:-1].strip()
                items = [_strip_yaml_quotes(x) for x in inner.split(",") if x.strip()] if inner else []
                meta[key] = items
            else:
                meta[key] = _strip_yaml_quotes(val)

    return meta, body


def fetch_url_bytes(url: str, timeout: int = 30) -> bytes:
    """Fetch public HTTP(S) resource with retries via stdlib urllib."""
    headers = {"User-Agent": "litellm-daily-radar/1.0"}
    last_err = ""
    for attempt in range(3):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def fetch_repo_file_text(gh: GitHubClient, repo_full: str, path: str) -> str | None:
    """Fetch a single text file via GitHub Contents API (read-only)."""
    try:
        res = gh.rest_get(f"repos/{repo_full}/contents/{path.lstrip('/')}")
        if isinstance(res, dict) and res.get("content"):
            raw = base64.b64decode(res["content"])
            return raw.decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] Could not read {repo_full}/{path}: {exc}", file=sys.stderr)
    return None


# ---------------------------------------------------------------------------
# Batched GraphQL & Dual-Path Data Fetchers (Zero Search API Calls)
# ---------------------------------------------------------------------------


def fetch_issues_range(
    gh: GitHubClient,
    earliest_since: str,
    latest_until: str,
) -> list[dict[str, Any]]:
    """
    Batched GraphQL pagination of repository issues ordered by UPDATED_AT DESC.
    Stops once `nodes[-1].updatedAt < earliest_since`. Zero Search API calls!
    """
    earliest_dt = parse_iso_utc(earliest_since)
    collected: dict[int, dict[str, Any]] = {}
    cursor: str | None = None
    page = 0

    while True:
        page += 1
        data = None
        last_exc: Exception | None = None
        for page_size in (100, 50, 25):
            try:
                data = gh.graphql(
                    GQL_ISSUES_RANGE,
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
                    f"  [graphql issues] page {page} failed at pageSize={page_size}: {exc}; shrinking...",
                    file=sys.stderr,
                )
        if data is None:
            print(f"[warn] GraphQL issues failed on page {page}: {last_exc}", file=sys.stderr)
            break

        conn = (data.get("repository") or {}).get("issues") or {}
        nodes = conn.get("nodes") or []
        if not nodes:
            break

        for node in nodes:
            if not node:
                continue
            num = int(node["number"])
            upd = node.get("updatedAt")
            if upd and parse_iso_utc(upd) >= earliest_dt:
                collected[num] = node

        last_updated = nodes[-1].get("updatedAt")
        print(
            f"  [graphql issues] page {page}: {len(nodes)} nodes, "
            f"tail updatedAt={last_updated}, collected={len(collected)}",
            file=sys.stderr,
        )
        if last_updated and parse_iso_utc(last_updated) < earliest_dt:
            break

        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        cursor = page_info["endCursor"]
        if page >= 40:
            print("[warn] Reached GraphQL issues pagination safety cap (40 pages)", file=sys.stderr)
            break

    return sorted(collected.values(), key=lambda x: x.get("updatedAt") or "", reverse=True)


def fetch_discussions(gh: GitHubClient) -> list[dict[str, Any]]:
    """Fetch recent rich GitHub Discussions + tracked Rust Migration thread #48869."""
    try:
        data = gh.graphql(
            GQL_DISCUSSIONS_RICH,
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


def fetch_announcement_discussions(gh: GitHubClient) -> list[dict[str, Any]]:
    """Fetch official GitHub Discussions in the Announcements category."""
    try:
        data = gh.graphql(
            GQL_ANNOUNCEMENT_DISCUSSIONS,
            {
                "owner": REPO_OWNER,
                "name": REPO_NAME,
                "categoryId": ANNOUNCEMENTS_CATEGORY_ID,
            },
        )
        nodes = ((data.get("repository") or {}).get("discussions") or {}).get("nodes") or []
        return [n for n in nodes if n]
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] announcement discussions unavailable: {exc}", file=sys.stderr)
        return []


def fetch_lens_data(
    gh: GitHubClient,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """Fetch BerriAI/lens merged PRs, open PRs, recent issues, and latest release."""
    merged: list[dict[str, Any]] = []
    opened: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    latest_release: dict[str, Any] | None = None

    try:
        data = gh.graphql(GQL_LENS_FULL, {"owner": LENS_OWNER, "name": LENS_NAME})
        repo_data = data.get("repository") or {}
        merged = [n for n in (repo_data.get("merged") or {}).get("nodes") or [] if n]
        opened = [n for n in (repo_data.get("open") or {}).get("nodes") or [] if n]
        issues = [n for n in (repo_data.get("issues") or {}).get("nodes") or [] if n]
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] BerriAI/lens GraphQL unavailable: {exc}", file=sys.stderr)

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

    return merged, opened, issues, latest_release


def _parse_blog_atom(atom_bytes: bytes, authors_by_name: dict[str, dict[str, str]]) -> dict[str, dict[str, Any]]:
    """Parse `https://docs.litellm.ai/blog/atom.xml` into slug -> post dict."""
    root = ET.fromstring(atom_bytes)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    posts_by_slug: dict[str, dict[str, Any]] = {}

    for entry in root.findall("a:entry", ns):
        title = (entry.findtext("a:title", "", ns) or "").strip()
        link_url = ""
        for link_el in entry.findall("a:link", ns):
            href = (link_el.attrib.get("href") or "").strip()
            if not href:
                continue
            if link_el.attrib.get("rel", "alternate") == "alternate":
                link_url = href
                break
            if not link_url:
                link_url = href
        if not link_url:
            continue

        # Extract slug from canonical URL https://docs.litellm.ai/blog/<slug>
        parsed_url = urllib.parse.urlparse(link_url)
        url_path = parsed_url.path.strip("/")
        norm_path = f"/{url_path}"
        slug = norm_path.split("/blog/", 1)[1] if "/blog/" in norm_path else url_path.split("/")[-1]
        slug = slug.strip("/")
        if not slug:
            continue

        raw_ts = (entry.findtext("a:published", "", ns) or entry.findtext("a:updated", "", ns) or "").strip()
        published_at = format_iso_utc(parse_iso_utc(raw_ts)) if raw_ts else ""

        # Authors
        authors_list: list[dict[str, str]] = []
        for a_el in entry.findall("a:author", ns):
            aname = (a_el.findtext("a:name", "", ns) or "").strip()
            auri = (a_el.findtext("a:uri", "", ns) or "").strip()
            if not aname:
                continue
            ref = authors_by_name.get(aname.lower(), {})
            authors_list.append(
                {
                    "name": aname,
                    "title": ref.get("title", ""),
                    "url": auri or ref.get("url", ""),
                }
            )

        # Tags: filter out Docusaurus synthetic card_title:* / card_summary:* categories
        tags: list[str] = []
        seen_tags: set[str] = set()
        for c_el in entry.findall("a:category", ns):
            term = (c_el.attrib.get("term") or c_el.attrib.get("label") or "").strip()
            if not term:
                continue
            if term.startswith(("card_title:", "card_summary:")):
                continue
            if term.lower() not in seen_tags:
                seen_tags.add(term.lower())
                tags.append(term)

        summary_raw = entry.findtext("a:summary", "", ns) or ""
        description = clean_excerpt(summary_raw, max_len=360)

        posts_by_slug[slug] = {
            "slug": slug,
            "title": title,
            "title_zh": "",
            "url": link_url,
            "source_path": "",
            "published_at": published_at,
            "merged_at": published_at,
            "updated_at": published_at,
            "authors": authors_list,
            "tags": tags,
            "description": description,
            "summary_zh": "",
            "pr_number": None,
            "_added_commit_at": "",
            "_modified_commits": [],
            "_removed_at": "",
        }

    return posts_by_slug


def _parse_changelog_rss(
    rss_bytes: bytes,
    summaries_by_title: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Parse `https://docs.litellm.ai/release_notes/rss.xml` paired with summaries.json."""
    root = ET.fromstring(rss_bytes)
    items_out: list[dict[str, Any]] = []

    for it in root.findall("./channel/item"):
        title = (it.findtext("title") or "").strip()
        url = (it.findtext("link") or "").strip()
        pub_raw = (it.findtext("pubDate") or "").strip()
        desc_raw = (it.findtext("description") or "").strip()

        pub_iso = ""
        if pub_raw:
            try:
                dt = email.utils.parsedate_to_datetime(pub_raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                pub_iso = format_iso_utc(dt)
            except Exception:  # noqa: BLE001
                pub_iso = ""

        ref = summaries_by_title.get(title.lower())
        if ref:
            versions = [str(v) for v in (ref.get("folders") or [])]
            points = [str(p).strip() for p in (ref.get("points") or []) if str(p).strip()]
        else:
            versions = re.findall(r"v\d+\.\d+\.\d+(?:[-.\w]+)?", title)
            # Split plain description into readable sentences
            cleaned = clean_excerpt(desc_raw, max_len=800)
            points = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()][:5]

        items_out.append(
            {
                "title": title,
                "versions": versions,
                "published_at": pub_iso,
                "url": url,
                "points": points,
            }
        )

    return items_out


def fetch_official_blog_bundle(
    gh: GitHubClient,
    earliest_since: str,
    latest_until: str,
) -> dict[str, Any]:
    """
    Dual-path Official Blog & Curated Changelog fetcher:
      1) Primary: `docs.litellm.ai/blog/atom.xml` + `docs.litellm.ai/release_notes/rss.xml`
      2) Cross-check & GitHub-only fallback: `BerriAI/litellm-docs` commits (`path=blog`),
         `blog/authors.yml`, `release_notes/summaries.json`, and Discussions Announcements.
    """
    earliest_dt = parse_iso_utc(earliest_since)
    latest_dt = parse_iso_utc(latest_until)
    commits_since_iso = format_iso_utc(earliest_dt - timedelta(days=35))

    # 1. Fetch authors.yml & summaries.json from BerriAI/litellm-docs (best-effort)
    authors_by_key: dict[str, dict[str, str]] = {}
    authors_by_name: dict[str, dict[str, str]] = {}
    authors_txt = fetch_repo_file_text(gh, DOCS_FULL, "blog/authors.yml")
    if authors_txt:
        authors_by_key = parse_authors_yml(authors_txt)
        for info in authors_by_key.values():
            nm = (info.get("name") or "").strip().lower()
            if nm and nm not in authors_by_name:
                authors_by_name[nm] = info

    summaries_list: list[dict[str, Any]] = []
    summaries_by_title: dict[str, dict[str, Any]] = {}
    sums_txt = fetch_repo_file_text(gh, DOCS_FULL, "release_notes/summaries.json")
    if sums_txt:
        try:
            parsed_sums = json.loads(sums_txt)
            if isinstance(parsed_sums, list):
                summaries_list = parsed_sums
                for s in summaries_list:
                    t = str(s.get("title") or "").strip().lower()
                    if t:
                        summaries_by_title[t] = s
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] Failed to parse summaries.json: {exc}", file=sys.stderr)

    # 2. Fetch primary Atom XML blog feed
    posts_by_slug: dict[str, dict[str, Any]] = {}
    atom_ok = False
    try:
        atom_bytes = fetch_url_bytes(BLOG_ATOM_URL, timeout=30)
        posts_by_slug = _parse_blog_atom(atom_bytes, authors_by_name)
        atom_ok = True
        print(f"  [blog] Parsed {len(posts_by_slug)} entries from {BLOG_ATOM_URL}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] Atom feed fetch failed ({exc}); using BerriAI/litellm-docs GitHub fallback", file=sys.stderr)

    # 3. Fetch primary Release Notes RSS feed (with summaries.json fallback)
    curated_changelog: list[dict[str, Any]] = []
    try:
        rss_bytes = fetch_url_bytes(CHANGELOG_RSS_URL, timeout=30)
        curated_changelog = _parse_changelog_rss(rss_bytes, summaries_by_title)
        print(f"  [blog] Parsed {len(curated_changelog)} changelog items from {CHANGELOG_RSS_URL}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] Changelog RSS fetch failed ({exc}); falling back to summaries.json", file=sys.stderr)
        for s in summaries_list[:15]:
            folders = [str(v) for v in (s.get("folders") or [])]
            v0 = folders[0] if folders else ""
            slug_v = v0.replace(".", "-") if v0 else ""
            url = f"https://docs.litellm.ai/release_notes/{v0}/{slug_v}" if v0 else "https://docs.litellm.ai/release_notes"
            curated_changelog.append(
                {
                    "title": str(s.get("title") or ""),
                    "versions": folders,
                    "published_at": "",
                    "url": url,
                    "points": [str(p).strip() for p in (s.get("points") or []) if str(p).strip()],
                }
            )

    # 4. Cross-check BerriAI/litellm-docs commits on `blog/`
    blog_commits: list[dict[str, Any]] = []
    try:
        blog_commits = gh.rest_paginate(
            f"repos/{DOCS_FULL}/commits",
            {"path": "blog", "since": commits_since_iso, "per_page": 50},
            max_pages=2,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] litellm-docs blog commits unavailable: {exc}", file=sys.stderr)

    # Decide which commits to hydrate for exact changed files + PR numbers
    window_floor = earliest_dt - timedelta(days=1)
    re_blog_commit_hint = re.compile(
        r"(docs\(blog\)|chore\(blog\)|^blog:|launch post|blog post|day 0 post|town hall|commitments|official lts|wrapped)",
        re.IGNORECASE,
    )
    commits_to_inspect: list[dict[str, Any]] = []
    older_count = 0
    for c in blog_commits:
        c_date_str = (
            (c.get("commit") or {}).get("committer", {}).get("date")
            or (c.get("commit") or {}).get("author", {}).get("date")
            or ""
        )
        if not c_date_str:
            continue
        c_dt = parse_iso_utc(c_date_str)
        if c_dt > latest_dt + timedelta(hours=1):
            continue
        msg_first = ((c.get("commit") or {}).get("message") or "").splitlines()[0]
        if window_floor <= c_dt <= latest_dt:
            commits_to_inspect.append(c)
        elif (not atom_ok or re_blog_commit_hint.search(msg_first)) and older_count < 32:
            commits_to_inspect.append(c)
            older_count += 1

    print(
        f"  [blog] Inspecting {len(commits_to_inspect)}/{len(blog_commits)} litellm-docs blog commits...",
        file=sys.stderr,
    )

    # Track file-level events per blog/<folder>/index.{md,mdx}
    file_events: dict[str, dict[str, Any]] = {}
    re_blog_index = re.compile(r"^blog/([^/]+)/index\.mdx?$")

    for c in commits_to_inspect:
        sha = c.get("sha") or ""
        if not sha:
            continue
        try:
            detail = gh.rest_get(f"repos/{DOCS_FULL}/commits/{sha}")
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] Failed commit detail {sha[:8]}: {exc}", file=sys.stderr)
            continue
        if not isinstance(detail, dict):
            continue

        c_date_str = (
            (detail.get("commit") or {}).get("committer", {}).get("date")
            or (detail.get("commit") or {}).get("author", {}).get("date")
            or ""
        )
        c_iso = format_iso_utc(parse_iso_utc(c_date_str)) if c_date_str else ""
        msg_first = ((detail.get("commit") or {}).get("message") or "").splitlines()[0]
        m_pr = re.search(r"\(#(\d+)\)", msg_first)
        pr_num = int(m_pr.group(1)) if m_pr else None

        for f in detail.get("files") or []:
            fname = f.get("filename") or ""
            status = (f.get("status") or "").lower()
            if not re_blog_index.match(fname):
                continue
            ev = file_events.setdefault(
                fname,
                {"added_at": "", "added_pr": None, "modified": [], "removed_at": ""},
            )
            if status == "added":
                # Keep earliest added commit if seen multiple times
                if not ev["added_at"] or c_iso < ev["added_at"]:
                    ev["added_at"] = c_iso
                    ev["added_pr"] = pr_num
            elif status == "modified":
                ev["modified"].append({"date": c_iso, "pr_number": pr_num, "message": msg_first})
            elif status == "removed":
                if not ev["removed_at"] or c_iso > ev["removed_at"]:
                    ev["removed_at"] = c_iso

    # Map commit file events onto Atom posts (and hydrate missing posts from GitHub)
    slug_lookup = {s.lower(): s for s in posts_by_slug}

    for source_path, ev in file_events.items():
        if ev["removed_at"] and (not ev["added_at"] or ev["removed_at"] >= ev["added_at"]):
            continue
        m_folder = re_blog_index.match(source_path)
        if not m_folder:
            continue
        folder = m_folder.group(1)
        cand_slug = folder.replace("_", "-").lower()

        matched_slug = slug_lookup.get(cand_slug) or slug_lookup.get(folder.lower())
        fm_meta: dict[str, Any] = {}
        fm_body = ""

        # If not directly matched by folder name, or Atom failed, read frontmatter from GitHub
        if not matched_slug:
            md_txt = fetch_repo_file_text(gh, DOCS_FULL, source_path)
            if md_txt:
                fm_meta, fm_body = parse_frontmatter(md_txt)
                fm_slug = str(fm_meta.get("slug") or "").strip().strip("/")
                if fm_slug:
                    matched_slug = slug_lookup.get(fm_slug.lower())
                    if not matched_slug and not atom_ok:
                        matched_slug = fm_slug
                if not matched_slug and not atom_ok:
                    matched_slug = cand_slug

        if matched_slug and matched_slug in posts_by_slug:
            post = posts_by_slug[matched_slug]
            post["source_path"] = source_path
            if ev["added_at"]:
                post["_added_commit_at"] = ev["added_at"]
                post["merged_at"] = ev["added_at"]
                if ev["added_pr"]:
                    post["pr_number"] = ev["added_pr"]
            if ev["modified"]:
                post["_modified_commits"].extend(ev["modified"])
                # If no pr_number yet, record latest modifying PR
                if post["pr_number"] is None:
                    latest_mod = max(ev["modified"], key=lambda x: x["date"])
                    if latest_mod.get("pr_number"):
                        post["pr_number"] = latest_mod["pr_number"]
        elif not atom_ok and matched_slug and fm_meta:
            # GitHub-only fallback post construction
            raw_date = str(fm_meta.get("date") or "")
            pub_iso = ""
            if raw_date:
                try:
                    pub_iso = format_iso_utc(parse_iso_utc(raw_date if "T" in raw_date else f"{raw_date}T00:00:00Z"))
                except Exception:  # noqa: BLE001
                    pub_iso = ev["added_at"]
            else:
                pub_iso = ev["added_at"]
            raw_authors = fm_meta.get("authors") or []
            if isinstance(raw_authors, str):
                raw_authors = [raw_authors]
            resolved_authors = []
            for akey in raw_authors:
                info = authors_by_key.get(str(akey).strip(), {})
                resolved_authors.append(
                    {
                        "name": info.get("name") or str(akey),
                        "title": info.get("title", ""),
                        "url": info.get("url", ""),
                    }
                )
            raw_tags = fm_meta.get("tags") or []
            if isinstance(raw_tags, str):
                raw_tags = [raw_tags]
            desc = str(fm_meta.get("description") or "").strip() or clean_excerpt(fm_body, 320)
            posts_by_slug[matched_slug] = {
                "slug": matched_slug,
                "title": str(fm_meta.get("title") or matched_slug),
                "title_zh": "",
                "url": f"https://docs.litellm.ai/blog/{matched_slug}",
                "source_path": source_path,
                "published_at": pub_iso,
                "merged_at": ev["added_at"] or pub_iso,
                "updated_at": ev["added_at"] or pub_iso,
                "authors": resolved_authors,
                "tags": [str(t) for t in raw_tags if not str(t).startswith(("card_title:", "card_summary:"))],
                "description": desc,
                "summary_zh": "",
                "pr_number": ev["added_pr"],
                "_added_commit_at": ev["added_at"],
                "_modified_commits": list(ev["modified"]),
                "_removed_at": ev["removed_at"],
            }
            slug_lookup[matched_slug.lower()] = matched_slug

    # 5. Fetch Official GitHub Discussions Announcements
    announcement_nodes = fetch_announcement_discussions(gh)

    return {
        "posts": list(posts_by_slug.values()),
        "curated_changelog": curated_changelog,
        "announcements": announcement_nodes,
    }


# ---------------------------------------------------------------------------
# Per-Day Community Issues, Discussions, Lens Issues, and Official Blog Builders
# ---------------------------------------------------------------------------


def _extract_issue_taxonomy(title: str, label_names: list[str]) -> tuple[str, str, str, str]:
    """Return (priority, kind, domain, provider) using verified #12 taxonomy rules."""
    lower_labels = {lb.lower() for lb in label_names}
    priority = ""
    for p in ("p0", "p1", "p2", "p3"):
        if f"priority:{p}" in lower_labels or p in lower_labels:
            priority = p
            break

    domain = ""
    provider = ""
    for lb in label_names:
        low = lb.lower()
        if low.startswith("domain:") and not domain:
            domain = lb.split(":", 1)[1].strip().lower()
        elif low.startswith("provider:") and not provider:
            provider = lb.split(":", 1)[1].strip().lower()

    low_title = title.strip().lower()
    if "regression" in lower_labels or "[regression]" in low_title:
        kind = "regression"
    elif "bug" in lower_labels or low_title.startswith("[bug]"):
        kind = "bug"
    elif (
        any(k in lower_labels for k in ("enhancement", "feature", "feature request"))
        or low_title.startswith("[feature]")
    ):
        kind = "feature"
    else:
        kind = "other"

    return priority, kind, domain, provider


def build_day_community_issues(
    all_issues: list[dict[str, Any]],
    since_dt: datetime,
    until_dt: datetime,
) -> dict[str, Any]:
    """
    Slice batched GraphQL issues into rich per-day Issue Dynamics for [since_dt, until_dt].
    Returns all metrics + active_issue_discussions, new_notable_issues, resolved_issues,
    backward-compatible hot_issues, and issue_breakdown.
    """
    issues_created = 0
    issues_updated = 0
    issues_closed = 0
    issues_closed_completed = 0
    issues_closed_not_planned = 0
    issues_active_commented = 0
    issues_substantive_discussions = 0
    issue_comments_in_window = 0

    kind_counter: Counter[str] = Counter()
    prio_counter: Counter[str] = Counter()
    domain_counter: Counter[str] = Counter()
    provider_counter: Counter[str] = Counter()

    active_candidates: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    new_candidates: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    resolved_candidates: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    prio_rank = {"p0": 4, "p1": 3, "p2": 2, "p3": 1, "": 0}
    prio_bonus_map = {"p0": 3, "p1": 2}

    for node in all_issues:
        num = int(node["number"])
        title = node.get("title") or ""
        url = node.get("url") or f"https://github.com/{REPO_FULL}/issues/{num}"
        raw_state = (node.get("state") or "OPEN").lower()
        state_reason = node.get("stateReason")
        created_at = node.get("createdAt") or ""
        updated_at = node.get("updatedAt") or ""
        closed_at = node.get("closedAt") or ""

        if not created_at:
            continue
        created_dt = parse_iso_utc(created_at)
        if created_dt > until_dt:
            continue
        updated_dt = parse_iso_utc(updated_at) if updated_at else created_dt
        closed_dt = parse_iso_utc(closed_at) if closed_at else None

        # Effective state as of until_dt (historically accurate for backfills)
        if closed_dt and closed_dt > until_dt:
            effective_state = "open"
            effective_reason = None
        else:
            effective_state = raw_state
            effective_reason = state_reason

        author = (node.get("author") or {}).get("login") or "ghost"
        label_nodes = (node.get("labels") or {}).get("nodes") or []
        labels = [str(lb["name"]) for lb in label_nodes if lb and lb.get("name")]
        clean_labels = [lb for lb in labels if lb.lower() != "llm translation"]
        reactions = int((node.get("reactions") or {}).get("totalCount") or 0)

        comments_conn = node.get("comments") or {}
        total_comments = int(comments_conn.get("totalCount") or 0)
        comment_nodes = [c for c in (comments_conn.get("nodes") or []) if c]

        created_in_window = since_dt <= created_dt <= until_dt
        closed_in_window = bool(closed_dt and since_dt <= closed_dt <= until_dt)
        updated_in_window = since_dt <= updated_dt <= until_dt

        any_comment_in_window = False
        human_comments_win: list[dict[str, Any]] = []
        substantive_comments_win: list[dict[str, Any]] = []
        comments_up_to_until: list[dict[str, Any]] = []

        for c in comment_nodes:
            c_at = c.get("createdAt") or ""
            if not c_at:
                continue
            c_dt = parse_iso_utc(c_at)
            if c_dt <= until_dt:
                comments_up_to_until.append(c)
            if since_dt <= c_dt <= until_dt:
                any_comment_in_window = True
                c_login = (c.get("author") or {}).get("login") or ""
                if is_bot_login(c_login):
                    continue
                human_comments_win.append(c)
                if not is_boilerplate_comment(c.get("bodyText") or ""):
                    substantive_comments_win.append(c)

        if not (created_in_window or closed_in_window or updated_in_window or any_comment_in_window):
            continue

        issues_updated += 1
        priority, kind, domain, provider = _extract_issue_taxonomy(title, labels)

        if created_in_window:
            issues_created += 1
            kind_counter[kind] += 1
            if priority:
                prio_counter[priority] += 1
            if domain:
                domain_counter[domain] += 1
            if provider:
                provider_counter[provider] += 1

        if closed_in_window:
            issues_closed += 1
            if (state_reason or "").upper() == "NOT_PLANNED":
                issues_closed_not_planned += 1
            else:
                issues_closed_completed += 1

        if human_comments_win:
            issues_active_commented += 1
            issue_comments_in_window += len(human_comments_win)

        if substantive_comments_win:
            issues_substantive_discussions += 1

        # Rust & perf/regression signals (exclude braintrust false positive)
        win_bodies = " ".join((c.get("bodyText") or "")[:600] for c in substantive_comments_win)
        rust_blob = f"{title} {' '.join(clean_labels)} {win_bodies}".lower().replace("braintrust", "")
        is_rust_issue = bool(RE_ISSUE_RUST_SIGNAL.search(rust_blob))
        lower_labels = {lb.lower() for lb in clean_labels}
        is_perf_reg = (
            kind == "regression"
            or any(w in lower_labels for w in ("performance", "regression", "perf"))
            or bool(RE_ISSUE_PERF_SIGNAL.search(title))
        )

        # 1. Active substantive discussions candidate
        if substantive_comments_win:
            participants_set: set[str] = set()
            has_maint = False
            for c in substantive_comments_win:
                c_login = (c.get("author") or {}).get("login") or ""
                c_assoc = c.get("authorAssociation") or ""
                if c_login:
                    participants_set.add(c_login)
                if is_maintainer(c_login, c_assoc):
                    has_maint = True
            participants = sorted(participants_set)
            latest_c = max(substantive_comments_win, key=lambda x: x.get("createdAt") or "")
            latest_c_author = (latest_c.get("author") or {}).get("login") or "ghost"
            latest_c_at = latest_c.get("createdAt") or updated_at
            latest_c_excerpt = clean_excerpt(latest_c.get("bodyText") or "", max_len=220)

            score = (
                len(substantive_comments_win) * 3
                + len(participants) * 2
                + (2 if has_maint else 0)
                + prio_bonus_map.get(priority, 0)
                + (1 if effective_state == "open" else 0)
            )
            item = {
                "number": num,
                "title": title,
                "url": url,
                "state": effective_state,
                "state_reason": effective_reason,
                "priority": priority,
                "labels": clean_labels[:8],
                "domain": domain,
                "provider": provider,
                "author": author,
                "created_at": created_at,
                "updated_at": latest_c_at if updated_dt > until_dt else updated_at,
                "comments_in_window": len(human_comments_win),
                "substantive_comments_in_window": len(substantive_comments_win),
                "total_comments": total_comments,
                "reactions": reactions,
                "participants": participants,
                "has_maintainer_reply": has_maint,
                "is_rust_related": is_rust_issue,
                "is_perf_or_regression": is_perf_reg,
                "latest_comment_author": latest_c_author,
                "latest_comment_at": latest_c_at,
                "latest_comment_excerpt": latest_c_excerpt,
                "summary_zh": "",
            }
            sort_key = (
                score,
                len(substantive_comments_win),
                len(participants),
                prio_rank.get(priority, 0),
                total_comments,
                latest_c_at,
            )
            active_candidates.append((sort_key, item))

        # 2. Newly opened notable issues candidate
        if created_in_window:
            new_item = {
                "number": num,
                "title": title,
                "url": url,
                "state": effective_state,
                "priority": priority,
                "kind": kind,
                "domain": domain,
                "provider": provider,
                "labels": clean_labels[:8],
                "author": author,
                "created_at": created_at,
                "comments": total_comments,
                "is_rust_related": is_rust_issue,
                "summary_zh": "",
            }
            new_sort_key = (
                1 if effective_state == "open" else 0,
                prio_rank.get(priority, 0),
                1 if (is_rust_issue or is_perf_reg) else 0,
                1 if domain in {"auth", "spend-budgets", "routing", "platform", "mcp-gateway"} else 0,
                total_comments,
                reactions,
                created_at,
            )
            new_candidates.append((new_sort_key, new_item))

        # 3. Resolved issues candidate
        if closed_in_window:
            # Find closing/maintainer comment near closed_at (including merge-close notices!)
            resolved_by = ""
            resolution_excerpt = ""
            if comments_up_to_until:
                maint_comments = [
                    c for c in comments_up_to_until
                    if is_maintainer(
                        (c.get("author") or {}).get("login") or "",
                        c.get("authorAssociation") or "",
                    )
                ]
                chosen_c = maint_comments[-1] if maint_comments else comments_up_to_until[-1]
                resolved_by = (chosen_c.get("author") or {}).get("login") or ""
                resolution_excerpt = clean_excerpt(chosen_c.get("bodyText") or "", max_len=200)

            res_item = {
                "number": num,
                "title": title,
                "url": url,
                "state_reason": (state_reason or "COMPLETED").upper(),
                "priority": priority,
                "domain": domain,
                "labels": clean_labels[:8],
                "created_at": created_at,
                "closed_at": closed_at,
                "total_comments": total_comments,
                "resolved_by": resolved_by,
                "resolution_excerpt": resolution_excerpt,
                "summary_zh": "",
            }
            res_sort_key = (
                1 if (state_reason or "COMPLETED").upper() != "NOT_PLANNED" else 0,
                prio_rank.get(priority, 0),
                total_comments,
                reactions,
                closed_at,
            )
            resolved_candidates.append((res_sort_key, res_item))

    active_candidates.sort(key=lambda pair: pair[0], reverse=True)
    new_candidates.sort(key=lambda pair: pair[0], reverse=True)
    resolved_candidates.sort(key=lambda pair: pair[0], reverse=True)

    active_issue_discussions = [item for _, item in active_candidates[:15]]
    new_notable_issues = [item for _, item in new_candidates[:10]]
    resolved_issues = [item for _, item in resolved_candidates[:12]]

    # Backward-compatible `hot_issues` (top 12): prioritize open P0/P1 + top active discussions + notable new
    hot_by_num: dict[int, dict[str, Any]] = {}
    for it in active_issue_discussions:
        hot_by_num[it["number"]] = {
            "number": it["number"],
            "title": it["title"],
            "url": it["url"],
            "state": it["state"],
            "priority": it["priority"],
            "comments": it["total_comments"],
            "updated_at": it["updated_at"],
            "summary_zh": "",
            "_score": (
                prio_rank.get(it["priority"], 0),
                1 if it["state"] == "open" else 0,
                it["substantive_comments_in_window"],
                it["total_comments"],
                it["updated_at"],
            ),
        }
    for it in new_notable_issues:
        if it["number"] in hot_by_num:
            continue
        if it["priority"] in ("p0", "p1") or len(hot_by_num) < 12:
            hot_by_num[it["number"]] = {
                "number": it["number"],
                "title": it["title"],
                "url": it["url"],
                "state": it["state"],
                "priority": it["priority"],
                "comments": it["comments"],
                "updated_at": it["created_at"],
                "summary_zh": "",
                "_score": (
                    prio_rank.get(it["priority"], 0),
                    1 if it["state"] == "open" else 0,
                    0,
                    it["comments"],
                    it["created_at"],
                ),
            }

    hot_sorted = sorted(hot_by_num.values(), key=lambda x: x["_score"], reverse=True)[:12]
    hot_issues = [
        {k: v for k, v in item.items() if k != "_score"}
        for item in hot_sorted
    ]

    issue_breakdown = {
        "by_kind": {k: int(kind_counter.get(k, 0)) for k in ("bug", "feature", "regression", "other")},
        "by_priority": {p: int(prio_counter[p]) for p in ("p0", "p1", "p2", "p3") if prio_counter.get(p)},
        "by_domain": dict(domain_counter.most_common(12)),
        "by_provider": dict(provider_counter.most_common(10)),
    }

    return {
        "issues_created": issues_created,
        "issues_updated": issues_updated,
        "issues_closed": issues_closed,
        "issues_closed_completed": issues_closed_completed,
        "issues_closed_not_planned": issues_closed_not_planned,
        "issues_active_commented": issues_active_commented,
        "issues_substantive_discussions": issues_substantive_discussions,
        "issue_comments_in_window": issue_comments_in_window,
        "issue_breakdown": issue_breakdown,
        "active_issue_discussions": active_issue_discussions,
        "new_notable_issues": new_notable_issues,
        "resolved_issues": resolved_issues,
        "hot_issues": hot_issues,
    }


def build_day_discussions(
    all_discussions: list[dict[str, Any]],
    since_dt: datetime,
    until_dt: datetime,
) -> tuple[list[dict[str, Any]], int]:
    """Build enriched per-day GitHub Discussions list + active discussions count."""
    recent_cutoff = until_dt - timedelta(days=7)
    out: list[dict[str, Any]] = []
    active_count = 0

    for d in all_discussions:
        num = int(d.get("number") or 0)
        if num == 0:
            continue
        created_at = d.get("createdAt") or ""
        updated_at = d.get("updatedAt") or created_at
        if created_at and parse_iso_utc(created_at) > until_dt:
            continue

        cat_name = (d.get("category") or {}).get("name") or ""
        author = (d.get("author") or {}).get("login") or "ghost"
        author_assoc = d.get("authorAssociation") or ""
        total_comments = int((d.get("comments") or {}).get("totalCount") or 0)
        upvotes = int(d.get("upvoteCount") or 0)
        is_answered = bool(d.get("isAnswered"))
        is_pinned_rust = num == RUST_MIGRATION_DISCUSSION_NUMBER
        is_new_in_window = bool(created_at) and (since_dt <= parse_iso_utc(created_at) <= until_dt)

        # Flatten comments and nested replies
        all_replies: list[dict[str, Any]] = []
        for c in (d.get("comments") or {}).get("nodes") or []:
            if not c:
                continue
            all_replies.append(c)
            for r in (c.get("replies") or {}).get("nodes") or []:
                if r:
                    all_replies.append(r)

        comments_in_window = 0
        has_maint_reply = is_maintainer(author, author_assoc)
        valid_replies_until: list[dict[str, Any]] = []

        for rep in all_replies:
            r_at = rep.get("createdAt") or ""
            r_login = (rep.get("author") or {}).get("login") or ""
            r_assoc = rep.get("authorAssociation") or ""
            if is_bot_login(r_login):
                continue
            if r_at:
                r_dt = parse_iso_utc(r_at)
                if r_dt > until_dt:
                    continue
                valid_replies_until.append(rep)
                if since_dt <= r_dt <= until_dt:
                    comments_in_window += 1
            if is_maintainer(r_login, r_assoc):
                has_maint_reply = True

        ans = d.get("answer")
        if ans and ans.get("createdAt") and parse_iso_utc(ans["createdAt"]) <= until_dt:
            ans_login = (ans.get("author") or {}).get("login") or ""
            if is_maintainer(ans_login):
                has_maint_reply = True

        is_active = is_new_in_window or comments_in_window > 0
        if is_active:
            active_count += 1

        # Determine effective updated_at <= until_dt
        if valid_replies_until:
            latest_rep = max(valid_replies_until, key=lambda x: x.get("createdAt") or "")
            latest_reply_author = (latest_rep.get("author") or {}).get("login") or "ghost"
            latest_reply_at = latest_rep.get("createdAt") or created_at
            latest_reply_excerpt = clean_excerpt(latest_rep.get("bodyText") or "", max_len=220)
        else:
            latest_reply_author = author
            latest_reply_at = created_at or updated_at
            latest_reply_excerpt = clean_excerpt(d.get("bodyText") or "", max_len=220)

        eff_updated_at = updated_at
        if updated_at and parse_iso_utc(updated_at) > until_dt:
            eff_updated_at = latest_reply_at or created_at

        is_recent_context = bool(eff_updated_at) and (parse_iso_utc(eff_updated_at) >= recent_cutoff)
        is_announcement = cat_name.lower() == "announcements"

        if not (is_active or is_pinned_rust or is_recent_context or is_announcement):
            continue
        title_str = (d.get("title") or "").strip()
        if not is_active and not is_pinned_rust and title_str.lower().startswith("[withdrawn]"):
            continue

        out.append(
            {
                "number": num,
                "title": title_str,
                "category": cat_name,
                "url": d.get("url") or f"https://github.com/{REPO_FULL}/discussions/{num}",
                "author": author,
                "created_at": created_at,
                "updated_at": eff_updated_at,
                "comments": total_comments,
                "comments_in_window": comments_in_window,
                "upvotes": upvotes,
                "is_answered": is_answered,
                "is_new_in_window": is_new_in_window,
                "is_pinned_rust": is_pinned_rust,
                "has_maintainer_reply": has_maint_reply,
                "latest_reply_author": latest_reply_author,
                "latest_reply_at": latest_reply_at,
                "latest_reply_excerpt": latest_reply_excerpt,
                "summary_zh": "",
            }
        )

    out.sort(
        key=lambda item: (
            1 if (item["is_new_in_window"] or item["comments_in_window"] > 0) else 0,
            1 if item["is_pinned_rust"] else 0,
            item["comments_in_window"],
            1 if item["has_maintainer_reply"] else 0,
            item["upvotes"] + item["comments"],
            item["updated_at"],
        ),
        reverse=True,
    )
    return out[:12], active_count


def build_day_lens_issues(
    lens_issues_all: list[dict[str, Any]],
    since_dt: datetime,
    until_dt: datetime,
) -> tuple[list[dict[str, Any]], int]:
    """Build `lens.recent_issues` (14-day window up to until_dt) and active count."""
    cutoff_14d = until_dt - timedelta(days=14)
    out: list[dict[str, Any]] = []
    active_count = 0

    for node in lens_issues_all:
        num = int(node["number"])
        created_at = node.get("createdAt") or ""
        updated_at = node.get("updatedAt") or created_at
        if not created_at or parse_iso_utc(created_at) > until_dt:
            continue

        comment_nodes = [c for c in ((node.get("comments") or {}).get("nodes") or []) if c]
        comments_in_window = 0
        valid_until: list[dict[str, Any]] = []
        for c in comment_nodes:
            c_at = c.get("createdAt") or ""
            c_login = (c.get("author") or {}).get("login") or ""
            if is_bot_login(c_login) or not c_at:
                continue
            c_dt = parse_iso_utc(c_at)
            if c_dt <= until_dt:
                valid_until.append(c)
                if since_dt <= c_dt <= until_dt:
                    comments_in_window += 1

        created_in_window = since_dt <= parse_iso_utc(created_at) <= until_dt
        if created_in_window or comments_in_window > 0:
            active_count += 1

        eff_updated = updated_at
        if updated_at and parse_iso_utc(updated_at) > until_dt:
            eff_updated = valid_until[-1]["createdAt"] if valid_until else created_at

        if not (created_in_window or comments_in_window > 0 or parse_iso_utc(eff_updated) >= cutoff_14d):
            continue

        latest_excerpt = clean_excerpt(valid_until[-1].get("bodyText") or "", 200) if valid_until else ""
        out.append(
            {
                "number": num,
                "title": node.get("title") or "",
                "url": node.get("url") or f"https://github.com/{LENS_FULL}/issues/{num}",
                "state": (node.get("state") or "OPEN").lower(),
                "author": (node.get("author") or {}).get("login") or "ghost",
                "created_at": created_at,
                "updated_at": eff_updated,
                "comments": int((node.get("comments") or {}).get("totalCount") or 0),
                "comments_in_window": comments_in_window,
                "latest_comment_excerpt": latest_excerpt,
                "summary_zh": "",
            }
        )

    out.sort(key=lambda x: (1 if x["comments_in_window"] > 0 else 0, x["updated_at"]), reverse=True)
    return out[:10], active_count


def build_day_official_blog(
    blog_bundle: dict[str, Any],
    since_dt: datetime,
    until_dt: datetime,
) -> dict[str, Any]:
    """Build per-day `official_blog` object temporally scoped to [since_dt, until_dt]."""
    cutoff_30d = until_dt - timedelta(days=30)
    posts_out: list[dict[str, Any]] = []
    new_count = 0
    updated_count = 0

    for raw in blog_bundle.get("posts") or []:
        pub_at = raw.get("published_at") or ""
        added_at = raw.get("_added_commit_at") or ""
        merged_at = added_at or pub_at
        if not merged_at:
            continue

        pub_dt = parse_iso_utc(pub_at) if pub_at else parse_iso_utc(merged_at)
        merged_dt = parse_iso_utc(merged_at)

        # Temporal guard: do not leak posts that were not live yet at until_dt
        live_dt = merged_dt if added_at else pub_dt
        if live_dt > until_dt:
            continue

        # Determine modifications up to until_dt
        mods_until = [
            m for m in (raw.get("_modified_commits") or [])
            if m.get("date") and parse_iso_utc(m["date"]) <= until_dt
        ]
        mods_in_win = [
            m for m in mods_until
            if since_dt <= parse_iso_utc(m["date"]) <= until_dt
        ]

        if added_at:
            is_new = since_dt <= merged_dt <= until_dt
        else:
            is_new = since_dt <= pub_dt <= until_dt

        # If a post was newly added AND tweaked in the same day, count as new (not double-counted as updated)
        is_updated = bool(mods_in_win) and not is_new

        latest_mod_at = max((m["date"] for m in mods_until), default="")
        sort_candidates = [ts for ts in (pub_at, merged_at, latest_mod_at) if ts]
        effective_updated_at = max(sort_candidates) if sort_candidates else merged_at
        publish_or_merge_dt = max(pub_dt, merged_dt)

        # Keep rolling 30-day posts (by max(merged_at, published_at)) OR anything newly published/updated in window
        if not (is_new or is_updated or publish_or_merge_dt >= cutoff_30d):
            continue

        if is_new:
            new_count += 1
        if is_updated:
            updated_count += 1

        tags = list(raw.get("tags") or [])
        lower_tags = {t.lower() for t in tags}
        slug = raw.get("slug") or ""
        title = raw.get("title") or ""
        is_rust_related = bool(
            lower_tags & {"rust", "rust-migration", "lens"}
            or "rust" in slug.lower()
            or "lens" in slug.lower()
            or re.search(r"\b(rust|lens)\b", title, re.IGNORECASE)
        )

        # Use modifying PR number if post was updated in window and didn't have an added PR in window
        pr_num = raw.get("pr_number")
        if is_updated and mods_in_win:
            latest_win_mod = max(mods_in_win, key=lambda x: x["date"])
            if latest_win_mod.get("pr_number"):
                pr_num = latest_win_mod["pr_number"]

        posts_out.append(
            {
                "slug": slug,
                "title": title,
                "title_zh": raw.get("title_zh") or "",
                "url": raw.get("url") or f"https://docs.litellm.ai/blog/{slug}",
                "source_path": raw.get("source_path") or "",
                "published_at": pub_at or merged_at,
                "merged_at": merged_at,
                "updated_at": effective_updated_at,
                "is_new_in_window": is_new,
                "is_updated_in_window": is_updated,
                "is_rust_related": is_rust_related,
                "authors": list(raw.get("authors") or []),
                "tags": tags,
                "description": raw.get("description") or "",
                "summary_zh": raw.get("summary_zh") or "",
                "pr_number": pr_num,
            }
        )

    # Sort newest-first: in-window new/updated first, then max(merged_at, published_at) desc
    posts_out.sort(
        key=lambda p: (
            1 if p["is_new_in_window"] else 0,
            1 if p["is_updated_in_window"] else 0,
            max(p["merged_at"], p["published_at"]),
        ),
        reverse=True,
    )
    posts_out = posts_out[:20]

    # Filter curated changelog items <= until_dt
    changelog_out: list[dict[str, Any]] = []
    for item in blog_bundle.get("curated_changelog") or []:
        p_at = item.get("published_at") or ""
        if p_at and parse_iso_utc(p_at) > until_dt:
            continue
        changelog_out.append(dict(item))
    changelog_out = changelog_out[:10]

    # Filter official GitHub Discussions Announcements <= until_dt
    ann_out: list[dict[str, Any]] = []
    for n in blog_bundle.get("announcements") or []:
        c_at = n.get("createdAt") or ""
        if c_at and parse_iso_utc(c_at) > until_dt:
            continue
        u_at = n.get("updatedAt") or c_at
        if u_at and parse_iso_utc(u_at) > until_dt:
            u_at = c_at
        ann_out.append(
            {
                "number": int(n["number"]),
                "title": n.get("title") or "",
                "author": (n.get("author") or {}).get("login") or "ghost",
                "created_at": c_at,
                "updated_at": u_at,
                "comments": int((n.get("comments") or {}).get("totalCount") or 0),
                "upvotes": int(n.get("upvoteCount") or 0),
                "url": n.get("url") or f"https://github.com/{REPO_FULL}/discussions/{n['number']}",
                "summary_zh": "",
            }
        )
    ann_out.sort(key=lambda a: a["updated_at"], reverse=True)
    ann_out = ann_out[:10]

    return {
        "source_repo": DOCS_FULL,
        "feed_url": BLOG_ATOM_URL,
        "changelog_feed_url": CHANGELOG_RSS_URL,
        "new_in_window_count": new_count,
        "updated_in_window_count": updated_count,
        "posts": posts_out,
        "recent_curated_changelog": changelog_out,
        "announcement_discussions": ann_out,
    }


# ---------------------------------------------------------------------------
# Smart Default Chinese Narrative Builders (`ai_enriched: false`)
# ---------------------------------------------------------------------------


def build_default_narratives(report: dict[str, Any]) -> tuple[str, list[str], str, str]:
    """
    Generate crisp, fluent, factual Chinese headline_zh, executive_summary_zh,
    rust_spotlight_zh, and community_pulse_zh when ai_enriched is False.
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
    official_blog = report.get("official_blog") or {}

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

    # Community & Issue Dynamics bullet
    top_active = community.get("active_issue_discussions") or []
    top_issue_refs = "、".join(f"#{i['number']}" for i in top_active[:3])
    lens_str = (
        f"伴随 Rust 仓库 BerriAI/lens 合入 {stats['lens_merged_prs']} 个 PR、新开 {stats['lens_open_prs_new']} 个 PR"
        + (f"、活跃 Issue {stats.get('lens_issues_active', 0)} 个。" if stats.get("lens_issues_active", 0) else "。")
    )
    summary_bullets.append(
        f"Issue 讨论脉搏：新建 {stats['issues_created']} / 关闭 {stats.get('issues_closed', 0)} / "
        f"实质讨论 {stats.get('issues_substantive_discussions', 0)} 个（窗口评论 {stats.get('issue_comments_in_window', 0)} 条"
        + (f"，高热议题 {top_issue_refs}" if top_issue_refs else "")
        + f"），活跃 Discussion {stats.get('discussions_active', 0)} 个；{lens_str}"
    )

    # Official Blog bullet (when new or updated posts exist in window)
    new_blog_posts = [p for p in (official_blog.get("posts") or []) if p.get("is_new_in_window") or p.get("is_updated_in_window")]
    if new_blog_posts:
        blog_refs = "；".join(
            f"《{p['title']}》" + (f"（PR #{p['pr_number']}）" if p.get("pr_number") else "")
            for p in new_blog_posts[:2]
        )
        summary_bullets.append(
            f"官方博客动态：本窗口新发 {stats.get('blog_posts_new', 0)} 篇、更新 {stats.get('blog_posts_updated', 0)} 篇 — {blog_refs}。"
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

    # --- 4. community_pulse_zh ---
    bd = community.get("issue_breakdown") or {}
    by_dom = bd.get("by_domain") or {}
    top_dom_txt = "、".join(f"{k}（{v}）" for k, v in list(by_dom.items())[:4])
    pulse_parts = [
        f"本统计窗口内社区共新建 Issue {stats['issues_created']} 个、关闭 {stats.get('issues_closed', 0)} 个"
        f"（已完成 {community.get('issues_closed_completed', 0)} / 未计划 {community.get('issues_closed_not_planned', 0)}），"
        f"共产生 {stats.get('issue_comments_in_window', 0)} 条人工评论，过滤模板化合入通知后沉淀出 "
        f"{stats.get('issues_substantive_discussions', 0)} 个实质讨论线程。"
    ]
    if top_dom_txt:
        pulse_parts.append(f"新建议题主要集中在 {top_dom_txt}。")
    if top_active:
        top_desc = "；".join(
            f"#{it['number']}（+{it['substantive_comments_in_window']} 评/{len(it['participants'])} 人）"
            for it in top_active[:3]
        )
        pulse_parts.append(f"讨论最活跃的议题包括 {top_desc}。")
    if stats.get("discussions_active", 0) > 0:
        pulse_parts.append(f"GitHub Discussions 共有 {stats['discussions_active']} 个活跃主题。")
    community_pulse_zh = "".join(pulse_parts)

    return headline_zh, summary_bullets, rust_spotlight_zh, community_pulse_zh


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
    all_issues: list[dict[str, Any]],
    all_discussions: list[dict[str, Any]],
    lens_merged_all: list[dict[str, Any]],
    lens_open_all: list[dict[str, Any]],
    lens_issues_all: list[dict[str, Any]],
    lens_latest_release: dict[str, Any] | None,
    blog_bundle: dict[str, Any],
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

    # --- Community Issue Dynamics & Rich Discussions ---
    issues_day = build_day_community_issues(all_issues, since_dt, until_dt)
    day_discussions, discussions_active = build_day_discussions(all_discussions, since_dt, until_dt)

    # --- Official Blog & Curated Changelog ---
    official_blog = build_day_official_blog(blog_bundle, since_dt, until_dt)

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

    lens_recent_issues, lens_issues_active = build_day_lens_issues(lens_issues_all, since_dt, until_dt)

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
        "issues_created": issues_day["issues_created"],
        "issues_updated": issues_day["issues_updated"],
        "issues_closed": issues_day["issues_closed"],
        "issues_active_commented": issues_day["issues_active_commented"],
        "issues_substantive_discussions": issues_day["issues_substantive_discussions"],
        "issue_comments_in_window": issues_day["issue_comments_in_window"],
        "discussions_active": discussions_active,
        "lens_merged_prs": len(lens_merged_day),
        "lens_open_prs_new": len(lens_open_day),
        "lens_issues_active": lens_issues_active,
        "blog_posts_new": official_blog["new_in_window_count"],
        "blog_posts_updated": official_blog["updated_in_window_count"],
        "blog_posts_recent": len(official_blog["posts"]),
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
            "issues_created": issues_day["issues_created"],
            "issues_updated": issues_day["issues_updated"],
            "issues_closed": issues_day["issues_closed"],
            "issues_closed_completed": issues_day["issues_closed_completed"],
            "issues_closed_not_planned": issues_day["issues_closed_not_planned"],
            "issues_active_commented": issues_day["issues_active_commented"],
            "issues_substantive_discussions": issues_day["issues_substantive_discussions"],
            "issue_comments_in_window": issues_day["issue_comments_in_window"],
            "issue_breakdown": issues_day["issue_breakdown"],
            "community_pulse_zh": "",
            "active_issue_discussions": issues_day["active_issue_discussions"],
            "new_notable_issues": issues_day["new_notable_issues"],
            "resolved_issues": issues_day["resolved_issues"],
            "hot_issues": issues_day["hot_issues"],
            "discussions": day_discussions,
            "security_advisories": day_advisories,
        },
        "official_blog": official_blog,
        "lens": {
            "repo": LENS_FULL,
            "merged_prs": lens_merged_day,
            "new_open_prs": lens_open_day,
            "latest_release": lens_latest_release,
            "recent_issues": lens_recent_issues,
        },
    }

    headline_zh, exec_summary, rust_spotlight, community_pulse_zh = build_default_narratives(report)
    report["headline_zh"] = headline_zh
    report["executive_summary_zh"] = exec_summary
    report["rust_spotlight_zh"] = rust_spotlight
    report["community"]["community_pulse_zh"] = community_pulse_zh
    return report


# ---------------------------------------------------------------------------
# AI-Enrichment Preservation Helper (Safe Re-Collection)
# ---------------------------------------------------------------------------


def merge_existing_enrichment(report: dict[str, Any], existing_path: Path) -> bool:
    """
    Preserve existing AI-enriched Chinese fields when re-collecting a date JSON.
    Returns True if an AI-enriched existing report was merged.
    """
    if not existing_path.exists():
        return False
    try:
        with existing_path.open("r", encoding="utf-8") as fh:
            old = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] Could not load existing report {existing_path} for merge: {exc}", file=sys.stderr)
        return False

    old_enriched = bool(old.get("ai_enriched"))
    if old_enriched:
        report["ai_enriched"] = True
        if old.get("headline_zh"):
            report["headline_zh"] = old["headline_zh"]
        if old.get("executive_summary_zh"):
            report["executive_summary_zh"] = list(old["executive_summary_zh"])
        if old.get("rust_spotlight_zh"):
            report["rust_spotlight_zh"] = old["rust_spotlight_zh"]
        old_pulse = (old.get("community") or {}).get("community_pulse_zh")
        if old_pulse:
            report["community"]["community_pulse_zh"] = old_pulse

        old_cat_hl = {
            c["id"]: c.get("highlights_zh")
            for c in (old.get("categories") or [])
            if c.get("id") and c.get("highlights_zh")
        }
        for c in report.get("categories") or []:
            if c["id"] in old_cat_hl:
                c["highlights_zh"] = list(old_cat_hl[c["id"]])

    def _merge_by_key(
        new_items: list[dict[str, Any]],
        old_items: list[dict[str, Any]],
        key_fn: Any,
        fields: tuple[str, ...] = ("summary_zh",),
    ) -> None:
        old_map: dict[Any, dict[str, Any]] = {}
        for oi in old_items:
            k = key_fn(oi)
            if k is not None:
                old_map[k] = oi
        for ni in new_items:
            k = key_fn(ni)
            if k in old_map:
                for fld in fields:
                    val = old_map[k].get(fld)
                    if val:
                        ni[fld] = val

    _merge_by_key(report.get("releases") or [], old.get("releases") or [], lambda x: x.get("tag"))
    _merge_by_key(report.get("rust_changes") or [], old.get("rust_changes") or [], lambda x: x.get("number"))
    _merge_by_key(report.get("prs") or [], old.get("prs") or [], lambda x: x.get("number"))
    _merge_by_key(
        report.get("breaking_changes") or [],
        old.get("breaking_changes") or [],
        lambda x: x.get("number") if x.get("number") else x.get("title"),
    )
    _merge_by_key(report.get("security_items") or [], old.get("security_items") or [], lambda x: x.get("number"))

    old_comm = old.get("community") or {}
    new_comm = report.get("community") or {}
    for list_key in ("active_issue_discussions", "new_notable_issues", "resolved_issues", "hot_issues", "discussions"):
        _merge_by_key(
            new_comm.get(list_key) or [],
            old_comm.get(list_key) or [],
            lambda x: x.get("number"),
        )

    old_lens = old.get("lens") or {}
    new_lens = report.get("lens") or {}
    _merge_by_key(
        new_lens.get("recent_issues") or [],
        old_lens.get("recent_issues") or [],
        lambda x: x.get("number"),
    )

    old_blog = old.get("official_blog") or {}
    new_blog = report.get("official_blog") or {}
    _merge_by_key(
        new_blog.get("posts") or [],
        old_blog.get("posts") or [],
        lambda x: x.get("slug"),
        fields=("title_zh", "summary_zh"),
    )
    _merge_by_key(
        new_blog.get("announcement_discussions") or [],
        old_blog.get("announcement_discussions") or [],
        lambda x: x.get("number"),
    )

    return old_enriched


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
    if "issues_substantive_discussions" in st:
        lines.append(
            f"| Issue 动态讨论 | {st['issues_created']} / {st.get('issues_closed', 0)} / {st['issues_substantive_discussions']} | "
            f"新建 / 关闭 / 实质讨论（窗口评论 {st.get('issue_comments_in_window', 0)} 条，活跃 Discussion {st.get('discussions_active', 0)}） |"
        )
    else:
        lines.append(
            f"| 社区 Issue 活跃度 | {st['issues_created']} / {st['issues_updated']} | 新建 / 更新 |"
        )
    if "blog_posts_recent" in st:
        lines.append(
            f"| 官方博客与公告 | {st.get('blog_posts_new', 0)} / {st.get('blog_posts_updated', 0)} | "
            f"本窗口新发 / 更新（近 30 天共 {st['blog_posts_recent']} 篇） |"
        )
    lens_iss_note = f" / 活跃 Issue {st['lens_issues_active']}" if st.get("lens_issues_active") else ""
    lines.append(
        f"| BerriAI/lens（伴随 Rust 仓库） | {st['lens_merged_prs']} / {st['lens_open_prs_new']} | 合入 PR / 新开 PR{lens_iss_note} |"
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
    l_issues = lens.get("recent_issues") or []
    lines.append(f"- 本周期合入 PR：{len(l_merged)} 个；新开 PR：{len(l_open)} 个；近期追踪 Issue：{len(l_issues)} 个")
    for p in l_merged:
        lines.append(
            f"  - [Merged] [#{p['number']}]({p['url']}) {p['title']} (`@{p['author']}`, {p['rust_files_count']} `.rs` files)"
        )
    for p in l_open:
        lines.append(
            f"  - [Open] [#{p['number']}]({p['url']}) {p['title']} (`@{p['author']}`, {p['rust_files_count']} `.rs` files)"
        )
    for iss in l_issues[:5]:
        zh = f" — {iss['summary_zh']}" if iss.get("summary_zh") else ""
        lines.append(
            f"  - [Issue:{iss['state']}] [#{iss['number']}]({iss['url']}) {iss['title']} (`@{iss['author']}`, {iss['comments']} 评){zh}"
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

    # Issue Dynamics & GitHub Discussions
    comm = report.get("community") or {}
    lines.append("## Issue 动态讨论与 GitHub Discussions")
    lines.append("")
    if "issues_closed" in comm:
        lines.append(
            f"- **Issue 脉搏**：新建 **{comm.get('issues_created', 0)}** | "
            f"关闭 **{comm.get('issues_closed', 0)}**（已完成 {comm.get('issues_closed_completed', 0)} / 未计划 {comm.get('issues_closed_not_planned', 0)}）| "
            f"实质讨论 **{comm.get('issues_substantive_discussions', 0)}**（窗口人工评论 **{comm.get('issue_comments_in_window', 0)}** 条，共更新 {comm.get('issues_updated', 0)} 个）"
        )
    else:
        lines.append(f"- 新建 Issue：**{comm.get('issues_created', 0)}** | 更新 Issue：**{comm.get('issues_updated', 0)}**")

    bd = comm.get("issue_breakdown") or {}
    by_kind = bd.get("by_kind") or {}
    by_prio = bd.get("by_priority") or {}
    by_dom = bd.get("by_domain") or {}
    by_prov = bd.get("by_provider") or {}
    if by_kind or by_dom:
        kind_str = " / ".join(f"{k}:{v}" for k, v in by_kind.items() if v)
        prio_str = " / ".join(f"{k.upper()}:{v}" for k, v in by_prio.items() if v)
        dom_str = "、".join(f"`{k}` ({v})" for k, v in list(by_dom.items())[:6])
        prov_str = "、".join(f"`{k}` ({v})" for k, v in list(by_prov.items())[:5])
        parts = []
        if kind_str:
            parts.append(f"类型 `{kind_str}`")
        if prio_str:
            parts.append(f"优先级 `{prio_str}`")
        if dom_str:
            parts.append(f"热门领域 {dom_str}")
        if prov_str:
            parts.append(f"涉及供应商 {prov_str}")
        if parts:
            lines.append("- **新建分布**：" + "；".join(parts))
    lines.append("")

    if comm.get("community_pulse_zh"):
        lines.append(f"> {comm['community_pulse_zh']}")
        lines.append("")

    active_iss = comm.get("active_issue_discussions") or []
    if active_iss:
        lines.append(f"### 高热实质讨论 Issues（Top {len(active_iss)}）")
        lines.append("")
        for iss in active_iss:
            badges = []
            if iss.get("priority"):
                badges.append(f"`{iss['priority'].upper()}`")
            if iss.get("domain"):
                badges.append(f"`{iss['domain']}`")
            if iss.get("has_maintainer_reply"):
                badges.append("`维护者已回复`")
            if iss.get("is_rust_related"):
                badges.append("`Rust`")
            elif iss.get("is_perf_or_regression"):
                badges.append("`性能/退化`")
            badge_txt = (" ".join(badges) + " ") if badges else ""
            lines.append(
                f"- {badge_txt}**[#{iss['number']}]({iss['url']})** [{iss['state']}] "
                f"(+{iss.get('substantive_comments_in_window', 0)} 新评 · {len(iss.get('participants') or [])} 人参与 · 总 {iss.get('total_comments', 0)} 评) "
                f"{iss['title']}"
            )
            if iss.get("summary_zh"):
                lines.append(f"  - 讨论要点：{iss['summary_zh']}")
            if iss.get("latest_comment_excerpt"):
                lines.append(
                    f"  - 最新回复（`@{iss.get('latest_comment_author', '')}`）：{iss['latest_comment_excerpt']}"
                )
        lines.append("")
    else:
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

    new_iss = comm.get("new_notable_issues") or []
    if new_iss:
        lines.append(f"### 重点新开 Issues（{len(new_iss)}）")
        lines.append("")
        for iss in new_iss:
            prio_tag = f"`{iss['priority'].upper()}` " if iss.get("priority") else ""
            dom_tag = f"`{iss['domain']}` " if iss.get("domain") else ""
            zh = f" — {iss['summary_zh']}" if iss.get("summary_zh") else ""
            lines.append(
                f"- {prio_tag}{dom_tag}[#{iss['number']}]({iss['url']}) [{iss['kind']}] {iss['title']}{zh}"
            )
        lines.append("")

    res_iss = comm.get("resolved_issues") or []
    if res_iss:
        lines.append(f"### 本周期已解决 Issues（{len(res_iss)}）")
        lines.append("")
        for iss in res_iss:
            prio_tag = f"`{iss['priority'].upper()}` " if iss.get("priority") else ""
            dom_tag = f"`{iss['domain']}` " if iss.get("domain") else ""
            by_txt = f" (by `@{iss['resolved_by']}`)" if iss.get("resolved_by") else ""
            zh = f" — {iss['summary_zh']}" if iss.get("summary_zh") else ""
            lines.append(
                f"- {prio_tag}{dom_tag}[#{iss['number']}]({iss['url']}) `{iss.get('state_reason', 'COMPLETED')}`{by_txt} {iss['title']}{zh}"
            )
        lines.append("")

    discs = comm.get("discussions") or []
    if discs:
        lines.append("### GitHub Discussions 活跃与置顶追踪")
        lines.append("")
        for disc in discs:
            flags = [f"`[{disc['category']}]`"]
            if disc.get("is_pinned_rust"):
                flags.append("`置顶 Rust 迁移`")
            if disc.get("comments_in_window"):
                flags.append(f"`+{disc['comments_in_window']} 新回复`")
            elif disc.get("is_new_in_window"):
                flags.append("`本窗口新开`")
            if disc.get("is_answered"):
                flags.append("`已解答`")
            upv = f", {disc['upvotes']} 赞" if disc.get("upvotes") else ""
            lines.append(
                f"- {' '.join(flags)} **[#{disc['number']}]({disc['url']})** "
                f"({disc['comments']} 评{upv}, 更新于 `{format_utc8(disc['updated_at'])}`) {disc['title']}"
            )
            if disc.get("summary_zh"):
                lines.append(f"  - 动态解读：{disc['summary_zh']}")
            elif disc.get("latest_reply_excerpt"):
                lines.append(
                    f"  - 最新动态（`@{disc.get('latest_reply_author', '')}`）：{disc['latest_reply_excerpt']}"
                )
        lines.append("")

    # Official Blog & Curated Changelog
    ob = report.get("official_blog") or {}
    if ob:
        lines.append("## 官方社区博客与 Changelog 动态")
        lines.append("")
        posts = ob.get("posts") or []
        win_posts = [p for p in posts if p.get("is_new_in_window") or p.get("is_updated_in_window")]
        older_posts = [p for p in posts if not (p.get("is_new_in_window") or p.get("is_updated_in_window"))]

        lines.append(
            f"- **数据源**：[`{ob.get('source_repo', DOCS_FULL)}`](https://github.com/{ob.get('source_repo', DOCS_FULL)}) | "
            f"[Blog Atom]({ob.get('feed_url', BLOG_ATOM_URL)}) | [Release Notes RSS]({ob.get('changelog_feed_url', CHANGELOG_RSS_URL)})"
        )
        lines.append(
            f"- **本窗口动态**：新发布 **{ob.get('new_in_window_count', 0)}** 篇 | "
            f"更新旧文 **{ob.get('updated_in_window_count', 0)}** 篇 | 近 30 天收录 **{len(posts)}** 篇"
        )
        lines.append("")

        if win_posts:
            lines.append("### 本窗口新发布与更新博客")
            lines.append("")
            for p in win_posts:
                status_tag = "`本窗口新发`" if p.get("is_new_in_window") else "`本窗口更新`"
                rust_tag = " `Rust/Lens`" if p.get("is_rust_related") else ""
                pr_tag = f" · PR [#{p['pr_number']}](https://github.com/{DOCS_FULL}/pull/{p['pr_number']})" if p.get("pr_number") else ""
                authors_str = "、".join(a.get("name", "") for a in (p.get("authors") or []) if a.get("name"))
                title_disp = f"{p['title_zh']}（{p['title']}）" if p.get("title_zh") else p["title"]
                lines.append(f"- {status_tag}{rust_tag} **[{title_disp}]({p['url']})**{pr_tag}")
                time_str = f"发文日期 `{p['published_at'][:10]}`"
                if p.get("merged_at") and p["merged_at"][:10] != p["published_at"][:10]:
                    time_str += f" / 合入 `{format_utc8(p['merged_at'])}`"
                elif p.get("updated_at") and p.get("is_updated_in_window"):
                    time_str += f" / 更新 `{format_utc8(p['updated_at'])}`"
                tags_str = ", ".join(f"`{t}`" for t in (p.get("tags") or [])[:6])
                lines.append(f"  - 作者：{authors_str or 'LiteLLM Team'} | {time_str}" + (f" | 标签：{tags_str}" if tags_str else ""))
                body_zh = p.get("summary_zh") or p.get("description")
                if body_zh:
                    lines.append(f"  - 摘要：{body_zh}")
            lines.append("")

        if older_posts:
            lines.append("### 近 30 天官方工程博客一览")
            lines.append("")
            for p in older_posts[:15]:
                rust_tag = "`Rust/Lens` " if p.get("is_rust_related") else ""
                authors_str = "、".join(a.get("name", "") for a in (p.get("authors") or []) if a.get("name"))
                title_disp = f"{p['title_zh']}（{p['title']}）" if p.get("title_zh") else p["title"]
                zh = f" — {p['summary_zh']}" if p.get("summary_zh") else (f" — {p['description']}" if p.get("description") else "")
                lines.append(
                    f"- `{p['published_at'][:10]}` {rust_tag}[{title_disp}]({p['url']})（{authors_str or 'LiteLLM'}）{zh}"
                )
            lines.append("")

        changelog_items = ob.get("recent_curated_changelog") or []
        if changelog_items:
            lines.append("### 官方 Changelog 精选（`docs.litellm.ai/release_notes`）")
            lines.append("")
            for ch in changelog_items[:6]:
                pub_str = f"`{format_utc8(ch['published_at'])}` " if ch.get("published_at") else ""
                lines.append(f"- {pub_str}**[{ch['title']}]({ch['url']})**")
                for pt in (ch.get("points") or [])[:3]:
                    lines.append(f"  - {pt}")
            lines.append("")

        ann_discs = ob.get("announcement_discussions") or []
        if ann_discs:
            lines.append("### 官方 Announcements 公告栏")
            lines.append("")
            for ann in ann_discs[:6]:
                zh = f" — {ann['summary_zh']}" if ann.get("summary_zh") else ""
                lines.append(
                    f"- `{ann['created_at'][:10]}` [#{ann['number']}]({ann['url']}) "
                    f"(`@{ann['author']}`, {ann['upvotes']} 赞, {ann['comments']} 评) {ann['title']}{zh}"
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
        description="Collect daily LiteLLM community, Issue dynamics, official blog & Rust changes into JSON and Markdown."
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
        help="Override window end ISO8601 UTC timestamp (e.g. 2026-12-23T07:20:00Z).",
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
        "--no-preserve-enrichment",
        action="store_true",
        help="Do not carry over existing AI-enriched Chinese fields when overwriting an existing date JSON.",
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

    # Batched shared fetches (1x across entire date span — zero Search API calls!)
    print("[collect] 1/8 Fetching merged PRs via authoritative GraphQL pagination...", file=sys.stderr)
    all_merged_prs = fetch_merged_prs_range(gh, earliest_since, latest_until)
    print(f"  -> {len(all_merged_prs)} merged PRs fetched in span", file=sys.stderr)

    print("[collect] 2/8 Cross-checking main branch litellm/rust commits...", file=sys.stderr)
    main_rust_commits = fetch_main_rust_commits_range(gh, earliest_since, latest_until)

    print("[collect] 3/8 Fetching releases...", file=sys.stderr)
    all_releases = fetch_releases(gh)

    print("[collect] 4/8 Fetching security advisories...", file=sys.stderr)
    all_advisories = fetch_security_advisories(gh)

    print("[collect] 5/8 Fetching issues via batched GraphQL GQL_ISSUES_RANGE...", file=sys.stderr)
    all_issues = fetch_issues_range(gh, earliest_since, latest_until)
    print(f"  -> {len(all_issues)} issues fetched in span", file=sys.stderr)

    print("[collect] 6/8 Fetching rich GitHub Discussions + pinned #48869...", file=sys.stderr)
    all_discussions = fetch_discussions(gh)

    print("[collect] 7/8 Fetching companion Rust repo BerriAI/lens (PRs + Issues + Release)...", file=sys.stderr)
    lens_merged, lens_open, lens_issues, lens_latest = fetch_lens_data(gh)

    print("[collect] 8/8 Fetching Official Blog, Curated Changelog & Announcements...", file=sys.stderr)
    blog_bundle = fetch_official_blog_bundle(gh, earliest_since, latest_until)

    # Build & write each day
    for d_str, s_iso, u_iso in windows:
        report = build_day_report(
            date_str=d_str,
            since_iso=s_iso,
            until_iso=u_iso,
            all_merged_prs=all_merged_prs,
            all_releases=all_releases,
            all_advisories=all_advisories,
            all_issues=all_issues,
            all_discussions=all_discussions,
            lens_merged_all=lens_merged,
            lens_open_all=lens_open,
            lens_issues_all=lens_issues,
            lens_latest_release=lens_latest,
            blog_bundle=blog_bundle,
            main_rust_commits=main_rust_commits,
        )
        if not args.no_preserve_enrichment:
            merged_flag = merge_existing_enrichment(report, REPORTS_JSON_DIR / f"{d_str}.json")
            if merged_flag:
                print(f"  [preserve {d_str}] Preserved existing AI-enriched Chinese summaries", file=sys.stderr)
        write_day_outputs(report)
        st = report["stats"]
        print(
            f"[day {d_str}] DONE: PRs={st['merged_prs']} "
            f"(main={st['main_prs']}, rc={st['rc_prs']}, lts={st['lts_prs']}), "
            f"Releases={st['releases']}, "
            f"Rust={st['rust_total_prs']} (ws={st['rust_workspace_prs']}, br={st['rust_bridge_prs']}, ot={st['rust_other_prs']}, +{st['rust_additions']}/-{st['rust_deletions']}), "
            f"Breaking={st['breaking_changes']}, Security={st['security_fixes']}, "
            f"Issues=new:{st['issues_created']}/closed:{st['issues_closed']}/sub:{st['issues_substantive_discussions']}/cmts:{st['issue_comments_in_window']}/disc:{st['discussions_active']}, "
            f"Blog=new:{st['blog_posts_new']}/upd:{st['blog_posts_updated']}/recent:{st['blog_posts_recent']}, "
            f"Lens=m:{st['lens_merged_prs']}/o:{st['lens_open_prs_new']}/iss:{st['lens_issues_active']}"
        )

    idx = rebuild_index_json()
    print(f"[index] Updated data/index.json with {len(idx['days'])} day(s), latest_date={idx['latest_date']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
