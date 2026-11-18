from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field

SEVERITY_WEIGHT = {"critical": 1.0, "high": 0.8, "medium": 0.55, "low": 0.3}
TIER_WEIGHT = {"confirmed": 1.0, "plausible": 0.6, "unverified": 0.35, "refuted": 0.0}


@dataclass
class Fix:
    start_line: int
    end_line: int
    replacement: str


@dataclass
class Candidate:
    path: str
    line: int
    end_line: int
    severity: str
    category: str
    title: str
    explanation: str
    failing_scenario: str
    confidence: float
    fix: Fix | None = None
    rule_id: str = ""
    # filled by verification / filtering
    tier: str = "unverified"
    verification: dict = field(default_factory=dict)
    score: float = 0.0
    dropped_reason: str | None = None
    fingerprint: str = ""
    comment_line: int | None = None
    comment_start_line: int | None = None

    @classmethod
    def from_llm(cls, d: dict) -> "Candidate":
        fx = d.get("suggested_fix") or {}
        fix = None
        if fx.get("replacement", "").strip() and fx.get("start_line", 0) > 0:
            fix = Fix(int(fx["start_line"]), int(max(fx.get("end_line", 0), fx["start_line"])), fx["replacement"])
        conf = float(d.get("confidence", 0.5))
        return cls(
            path=d["path"].strip().removeprefix("./").removeprefix("/").removeprefix("b/"), line=int(d["line"]),
            end_line=int(d.get("end_line") or d["line"]), severity=d.get("severity", "medium"),
            category=d.get("category", "other"), title=d.get("title", "").strip(),
            explanation=d.get("explanation", ""), failing_scenario=d.get("failing_scenario", ""),
            confidence=min(1.0, max(0.0, conf if conf <= 1 else conf / 100)), fix=fix, rule_id=d.get("rule_id", ""),
        )

    def compute_score(self) -> float:
        self.score = round(SEVERITY_WEIGHT.get(self.severity, 0.5) * TIER_WEIGHT.get(self.tier, 0.3)
                           * (0.5 + 0.5 * self.confidence), 4)
        return self.score

    def compute_fingerprint(self, line_text: str) -> str:
        """Stable across force-pushes/rebases: keyed on the *content* of the flagged
        line, not its number, plus path and category."""
        norm = re.sub(r"\s+", " ", line_text.strip())
        self.fingerprint = hashlib.sha256(f"{self.path}|{self.category}|{norm}".encode()).hexdigest()[:16]
        return self.fingerprint

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ReviewInputs:
    repo: str
    title: str
    body: str
    diff: str
    head_dir: str
    base_dir: str | None = None        # tree before the PR, for differential testing
    head_sha: str = ""


@dataclass
class ReviewOptions:
    verify: bool = True
    repo_context: bool = True
    max_candidates_to_verify: int = 6
    parallelism: int = 3
    skeptic_for_untestable: bool = False  # off by default: confidence gating measured better (v0.5.0)
    hunt: bool = False  # second, recall-focused candidate pass (one extra model call)
    static_checks: bool = True  # model-free checks, e.g. a changed Python file that no longer parses


@dataclass
class ReviewResult:
    candidates: list[Candidate]
    posted: list[Candidate]
    usage: dict
    timings: dict
    context_chars: int
    skipped_files: list[str]
    sandbox_seconds: float = 0.0
    error: str | None = None
    notes: list[str] = field(default_factory=list)  # shown to the reader in the review summary
