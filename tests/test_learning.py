"""Learning from a repository's feedback: quiet on unproven kinds of comment the team dismisses."""
from secondlook import learning
from secondlook import repo_config as rc
from secondlook.diff import parse as parse_diff
from secondlook.pipeline.filter import select
from secondlook.pipeline.types import Candidate


def _seed(db, repo, category, downs, ups):
    rid = db.fetchone("INSERT INTO reviews (repo_full_name, pr_number, head_sha, status) VALUES (%s,1,'h','completed') "
                      "RETURNING id", (repo,))["id"]
    for i, kind in enumerate(["thumbs_down"] * downs + ["thumbs_up"] * ups):
        fid = db.fetchone("INSERT INTO findings (review_id, fingerprint, path, line, severity, category, title, posted) "
                          "VALUES (%s,%s,'a.py',1,'low',%s,'t',true) RETURNING id", (rid, f"{category}{i}", category))["id"]
        cid = db.fetchone("INSERT INTO comments (repo_full_name, pr_number, fingerprint, path, line, commit_sha, body_hash, finding_id) "
                          "VALUES (%s,1,%s,'a.py',1,'h','b',%s) RETURNING id", (repo, f"{category}{i}", fid))["id"]
        db.execute("INSERT INTO feedback (comment_id, kind, actor) VALUES (%s,%s,'u')", (cid, kind))


def test_quiet_categories_from_feedback(database):
    _seed(database, "o/r", "error-handling", downs=4, ups=0)
    _seed(database, "o/r", "logic", downs=3, ups=2)         # useful often enough
    _seed(database, "o/r", "style-ish", downs=2, ups=0)     # too few to judge
    _seed(database, "other/repo", "naming", downs=5, ups=0)  # another repository
    assert learning.quiet_categories(database, "o/r") == ["error-handling"]


DIFF = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,3 @@\n x = 1\n+y = 2\n+z = 3\n"


def _cand(category, tier, line):
    c = Candidate(path="a.py", line=line, end_line=line, severity="high", category=category, title=f"{category} {tier}",
                  explanation="", failing_scenario="", confidence=0.9, tier=tier)
    return c


def test_filter_holds_back_unproven_quiet_categories_but_posts_proof():
    cfg = rc.RepoConfig(quiet_categories=["error-handling"])
    unproven, proven = _cand("error-handling", "plausible", 2), _cand("error-handling", "confirmed", 3)
    kept = select([unproven, proven], parse_diff(DIFF), cfg, None)
    assert kept == [proven] and unproven.dropped_reason == "team_dismissed"


def test_ignore_categories_from_config_and_quiet_list_is_not_configurable():
    cfg = rc.parse("ignore_categories: [style]\nquiet_categories: [x]\n")
    assert cfg.ignore_categories == ["style"] and cfg.quiet_categories == []
    assert any("quiet_categories" in e for e in cfg.errors)
    c = _cand("style", "confirmed", 2)
    assert select([c], parse_diff(DIFF), cfg, None) == [] and c.dropped_reason == "ignored_category"
