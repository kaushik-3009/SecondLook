"""bench.evidence summary arithmetic (the replay itself needs the sandbox and the repos)."""
from bench.evidence import _apply_fix, summarize


def test_summary_counts():
    rows = [
        {"kind": "bug", "error": None, "existing": [{"hit": True}],
         "coverage": [{"class": "pass", "reached": False, "hit": True, "confidence": 0.9},
                      {"class": "pass", "reached": True, "hit": False, "confidence": 0.5},
                      {"class": "infra", "reached": None, "hit": False, "confidence": 0.5}],
         "fixes": [{"result": "passed"}, {"result": "failed"}, {"result": "not_applicable"}]},
        {"kind": "clean", "error": None, "existing": [], "coverage": [
            {"class": "pass", "reached": False, "hit": False, "confidence": 0.6}], "fixes": []},
    ]
    s = summarize(rows)
    assert s["refuted_rerun_passed"] == 3 and s["refuted_missed_code"] == 2 and s["refuted_reached_code"] == 1
    assert s["hit_rate_missed"] == 0.5 and s["missed_hits_high_conf"] == 1
    assert (s["fixes_passed"], s["fixes_failed"], s["fixes_unknown"]) == (1, 1, 1)
    assert s["existing_bug_prs_hit"] == 1 and s["existing_clean_prs_flagged"] == 0


def test_apply_fix():
    assert _apply_fix("a\nb\nc", {"start_line": 2, "end_line": 2, "replacement": "B\n"}) == "a\nB\nc"
    assert _apply_fix("a", {"start_line": 3, "end_line": 3, "replacement": "x"}) is None
