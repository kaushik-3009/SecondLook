"""Review summary (unproven suspicions) and the repair hint for missing modules."""
from types import SimpleNamespace

from secondlook import repo_config as rc
from secondlook.pipeline.types import Candidate
from secondlook.pipeline.verify import missing_module_hint
from secondlook.poster import review_summary


def _c(title, reason, tier="unverified", severity="high", line=1):
    c = Candidate(path="app.py", line=line, end_line=line, severity=severity, category="logic", title=title,
                  explanation="", failing_scenario="", confidence=0.7, tier=tier)
    c.dropped_reason = reason
    return c


def _result(cands, posted=()):
    return SimpleNamespace(candidates=list(cands) + list(posted), posted=list(posted))


def test_summary_lists_unproven_but_not_refuted_or_duplicates():
    posted = [_c("Posted bug", None, tier="confirmed")]
    res = _result([_c("Race in cancel", "below_tier", line=40), _c("Wrong default", "over_limit", line=9),
                   _c("Refuted thing", "refuted"), _c("Dup", "duplicate")], posted)
    body = review_summary(res, rc.RepoConfig())
    assert "1 issue(s) worth a look, 1 confirmed" in body
    assert "<details><summary>2 more suspicion(s), not posted</summary>" in body
    assert "`app.py:40` **Race in cancel**" in body and "Wrong default" in body
    assert "Refuted thing" not in body and "Dup" not in body.replace("duplicated", "")
    assert "2 other suspicion(s) were discarded" in body


def test_summary_can_hide_unproven():
    cfg = rc.parse("show_unproven: false")
    assert cfg.show_unproven is False and not cfg.errors
    body = review_summary(_result([_c("Race in cancel", "below_tier")]), cfg)
    assert "Race in cancel" not in body and "<details>" not in body


def test_summary_caps_the_list():
    res = _result([_c(f"S{i}", "below_tier", line=i) for i in range(12)])
    body = review_summary(res, rc.RepoConfig())
    assert "… and 4 more" in body


def test_missing_module_hint_shows_declared_dependencies(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "requirements.txt").write_text("fastapi\npython-jose\nredis\n")
    hint = missing_module_hint("E   ModuleNotFoundError: No module named 'jwt'", str(tmp_path), "python")
    assert "`jwt`" in hint and "python-jose" in hint and "backend/requirements.txt" in hint
    assert missing_module_hint("AssertionError: 1 != 2", str(tmp_path), "python") == ""
    js = missing_module_hint("Error: Cannot find module 'left-pad'", str(tmp_path), "javascript")
    assert "`left-pad`" in js
