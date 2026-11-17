"""The policy replay must reproduce what a run actually posted, or its what-ifs mean nothing."""
import json
from pathlib import Path

import pytest

from bench import policy

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(not (ROOT / "bench/runs/glm/predictions.jsonl").exists(), reason="no glm run committed")
def test_replay_of_actual_policy_matches_scored_run():
    summary = json.loads((ROOT / "bench/results/summary.json").read_text())["runs"]["glm"]
    got = policy.evaluate("glm", 0.85)["pipeline"]
    assert abs(got["recall"] - summary["recall"]) < 1e-3
    assert abs(got["precision_auto"] - summary["precision_auto"]) < 1e-3
    assert abs(got["false_comments_per_clean_pr"] - summary["false_comments_per_clean_pr"]) < 1e-3
