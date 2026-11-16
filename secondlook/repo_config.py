"""Per-repository configuration: `.secondlook.yml` at the repo root.

Read from the PR's *base* branch, never the head: otherwise a PR could
change its own review policy (e.g. ignore the file it is breaking).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import Any

import yaml

SEVERITIES = ["low", "medium", "high", "critical"]
TIERS = ["unverified", "plausible", "confirmed"]  # increasing confidence

DEFAULT_IGNORES = [
    "**/*.md", "**/*.rst", "**/*.txt", "docs/**", "**/vendor/**", "**/node_modules/**",
    "**/*.lock", "**/package-lock.json", "**/yarn.lock", "**/go.sum", "**/*.min.js",
    "**/dist/**", "**/build/**", "**/*.svg", "**/*.png", "**/*.jpg", "**/*.snap",
]


@dataclass
class Rule:
    id: str
    description: str
    severity: str = "medium"
    paths: list[str] = field(default_factory=lambda: ["**"])


@dataclass
class SandboxConfig:
    enabled: bool = True
    image: str | None = None           # default chosen per language
    setup: str | None = None           # runs WITH network to install deps (cached)
    test_command: str | None = None    # `{test_file}` is substituted
    timeout: int = 180


@dataclass
class RepoConfig:
    enabled: bool = True
    severity_threshold: str = "medium"
    min_tier: str = "plausible"        # 'confirmed' = only post execution-proven bugs
    max_comments: int = 5
    ignore_paths: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    conventions: str = ""
    suggestions: bool = True
    skip_drafts: bool = True
    skip_authors: list[str] = field(default_factory=lambda: ["dependabot[bot]", "renovate[bot]"])
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def ignored(self, path: str) -> bool:
        return any(glob_match(p, path) for p in (*DEFAULT_IGNORES, *self.ignore_paths))

    def passes_severity(self, severity: str) -> bool:
        return _rank(SEVERITIES, severity) >= _rank(SEVERITIES, self.severity_threshold)

    def passes_tier(self, tier: str) -> bool:
        return tier in TIERS and _rank(TIERS, tier) >= _rank(TIERS, self.min_tier)

    def rules_for(self, path: str) -> list[Rule]:
        return [r for r in self.rules if any(glob_match(p, path) for p in r.paths)]


def _rank(order: list[str], v: str) -> int:
    return order.index(v) if v in order else 0


@lru_cache(maxsize=512)
def _glob_re(pattern: str) -> re.Pattern:
    i, out = 0, []
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_match(pattern: str, path: str) -> bool:
    pattern = pattern.lstrip("/")
    if pattern.endswith("/"):
        pattern += "**"
    return bool(_glob_re(pattern).match(path))


def parse(text: str | None) -> RepoConfig:
    """Parse YAML leniently: unknown keys and bad values become `errors` (shown
    in the review summary) rather than failing the review."""
    cfg = RepoConfig()
    if not text:
        return cfg
    try:
        raw: Any = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        cfg.errors.append(f"invalid YAML: {e}")
        return cfg
    if not isinstance(raw, dict):
        cfg.errors.append("top level must be a mapping")
        return cfg

    def take(key, typ, check=None):
        if key not in raw:
            return
        v = raw.pop(key)
        if not isinstance(v, typ) or (check and not check(v)):
            cfg.errors.append(f"invalid value for {key!r}: {v!r}")
            return
        setattr(cfg, key, v)

    take("enabled", bool)
    take("severity_threshold", str, lambda v: v in SEVERITIES)
    take("min_tier", str, lambda v: v in TIERS)
    take("max_comments", int, lambda v: not isinstance(v, bool) and 0 <= v <= 50)
    if isinstance(raw.get("ignore_paths"), str):
        raw["ignore_paths"] = [raw["ignore_paths"]]
    take("ignore_paths", list, lambda v: all(isinstance(x, str) for x in v))
    take("conventions", str)
    take("suggestions", bool)
    take("skip_drafts", bool)
    take("skip_authors", list, lambda v: all(isinstance(x, str) for x in v))
    if "rules" in raw:
        rules = raw.pop("rules") or []
        if not isinstance(rules, list):
            cfg.errors.append("rules must be a list")
            rules = []
        for i, r in enumerate(rules):
            if not isinstance(r, dict) or not isinstance(r.get("description"), str):
                cfg.errors.append(f"rules[{i}] needs a description")
                continue
            sev = r.get("severity", "medium")
            if sev not in SEVERITIES:
                cfg.errors.append(f"rules[{i}].severity invalid: {sev}")
                sev = "medium"
            paths = r.get("paths") or ["**"]
            if isinstance(paths, str):
                paths = [paths]
            if not isinstance(paths, list) or not all(isinstance(x, str) for x in paths):
                cfg.errors.append(f"rules[{i}].paths must be a string or list of strings")
                paths = ["**"]
            cfg.rules.append(Rule(id=str(r.get("id") or f"rule-{i+1}"), description=r["description"], severity=sev, paths=paths))
    if "sandbox" in raw:
        sb = raw.pop("sandbox") or {}
        if isinstance(sb, dict):
            timeout = sb.get("timeout", 180)
            if not isinstance(timeout, int) or isinstance(timeout, bool) or not 5 <= timeout <= 1800:
                cfg.errors.append(f"sandbox.timeout must be an integer number of seconds (5-1800), got {timeout!r}")
                timeout = 180
            strs = {}
            for k in ("image", "setup", "test_command"):
                v = sb.get(k)
                if v is not None and not isinstance(v, str):
                    cfg.errors.append(f"sandbox.{k} must be a string")
                    v = None
                strs[k] = v
            cfg.sandbox = SandboxConfig(enabled=sb.get("enabled", True) is not False, timeout=timeout, **strs)
        else:
            cfg.errors.append("sandbox must be a mapping")
    for k in raw:
        cfg.errors.append(f"unknown key {k!r}")
    return cfg
