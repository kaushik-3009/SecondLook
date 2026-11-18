"""Process-level settings, read from the environment (12-factor).

Per-repository behaviour lives in `.secondlook.yml` (see repo_config.py); this
module only covers how the service itself is wired up.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _int(name: str, default: int) -> int:
    return int(_env(name, str(default)))


def _float(name: str, default: float) -> float:
    return float(_env(name, str(default)))


# Default reviewer: GLM-5.3-Flash through OpenRouter (about $0.003 per pull request on the benchmark).
# Set SECONDLOOK_MODEL=claude-opus-5-5 (with ANTHROPIC_API_KEY) to use Claude instead.
DEFAULT_MODEL = "z-ai/glm-5.3-flash"


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/secondlook"))
    # GitHub App credentials
    app_id: str | None = field(default_factory=lambda: _env("GITHUB_APP_ID"))
    private_key: str | None = field(default_factory=lambda: _load_private_key())
    webhook_secret: str | None = field(default_factory=lambda: _env("GITHUB_WEBHOOK_SECRET"))
    github_api: str = field(default_factory=lambda: _env("GITHUB_API_URL", "https://api.github.com"))
    app_slug: str = field(default_factory=lambda: _env("GITHUB_APP_SLUG", "second-look"))
    # LLM
    model: str = field(default_factory=lambda: _env("SECONDLOOK_MODEL", DEFAULT_MODEL))
    verify_model: str = field(default_factory=lambda: _env("SECONDLOOK_VERIFY_MODEL", _env("SECONDLOOK_MODEL", DEFAULT_MODEL)))
    effort: str = field(default_factory=lambda: _env("SECONDLOOK_EFFORT", "high"))
    # Worker
    worker_concurrency: int = field(default_factory=lambda: _int("WORKER_CONCURRENCY", 2))
    workdir: str = field(default_factory=lambda: _env("SECONDLOOK_WORKDIR", "/tmp/secondlook-work"))
    job_max_attempts: int = field(default_factory=lambda: _int("JOB_MAX_ATTEMPTS", 5))
    job_lease_seconds: int = field(default_factory=lambda: _int("JOB_LEASE_SECONDS", 900))
    # Sandbox
    sandbox_backend: str = field(default_factory=lambda: _env("SANDBOX_BACKEND", "docker"))  # docker | unshare | none
    sandbox_timeout: int = field(default_factory=lambda: _int("SANDBOX_TIMEOUT", 180))
    sandbox_memory: str = field(default_factory=lambda: _env("SANDBOX_MEMORY", "2g"))
    sandbox_cpus: str = field(default_factory=lambda: _env("SANDBOX_CPUS", "2"))
    # Rate limiting: GitHub allows ~5000 req/h per installation; we keep headroom.
    gh_bucket_capacity: int = field(default_factory=lambda: _int("GH_BUCKET_CAPACITY", 100))
    gh_bucket_refill_per_sec: float = field(default_factory=lambda: _float("GH_BUCKET_REFILL_PER_SEC", 1.2))
    # Dashboard
    dashboard_token: str | None = field(default_factory=lambda: _env("DASHBOARD_TOKEN"))
    public_url: str | None = field(default_factory=lambda: _env("PUBLIC_URL"))


def _load_private_key() -> str | None:
    key = _env("GITHUB_PRIVATE_KEY")
    if key:
        return key.replace("\\n", "\n")
    path = _env("GITHUB_PRIVATE_KEY_PATH")
    if path and os.path.exists(path):
        with open(path) as f:
            return f.read()
    return None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
