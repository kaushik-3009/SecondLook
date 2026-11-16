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
    take("max_comments", int, lambda v: 0 <= v <= 50)
    take("ignore_paths", list, lambda v: all(isinstance(x, str) for x in v))
    take("conventions", str)
    take("suggestions", bool)
    take("skip_drafts", bool)
    take("skip_authors", list)
    if "rules" in raw:
        for i, r in enumerate(raw.pop("rules") or []):
            if not isinstance(r, dict) or "description" not in r:
                cfg.errors.append(f"rules[{i}] needs a description")
                continue
            sev = r.get("severity", "medium")
            if sev not in SEVERITIES:
                cfg.errors.append(f"rules[{i}].severity invalid: {sev}")
                sev = "medium"
            paths = r.get("paths") or ["**"]
            cfg.rules.append(Rule(id=str(r.get("id") or f"rule-{i+1}"), description=str(r["description"]), severity=sev, paths=list(paths)))
    if "sandbox" in raw:
        sb = raw.pop("sandbox") or {}
        if isinstance(sb, dict):
            cfg.sandbox = SandboxConfig(
                enabled=bool(sb.get("enabled", True)),
                image=sb.get("image"),
                setup=sb.get("setup"),
                test_command=sb.get("test_command"),
                timeout=int(sb.get("timeout", 180)),
            )
        else:
            cfg.errors.append("sandbox must be a mapping")
    for k in raw:
        cfg.errors.append(f"unknown key {k!r}")
    return cfg
