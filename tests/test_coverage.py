"""Coverage instrumentation: parsing, gating semantics, and real runs (Go/JS need Docker)."""
import os
import shutil
import subprocess

import pytest

from secondlook import coverage
from secondlook.sandbox import Sandbox


def test_go_profile_lines_are_parsed():
    out = ("ok  example.com/m 0.01s\n"
           "@@SLCOV@@go example.com/m/lib.go:3.42,4.11 1 1\n"
           "@@SLCOV@@go example.com/m/lib.go:7.2,7.24 1 0\n")
    cov = coverage.executed("go", out, "lib.go")
    assert cov["lines"] == {3, 4}
    assert coverage.reached(cov, 4, 4) is True and coverage.reached(cov, 7, 7) is False
    assert coverage.strip(out) == "ok  example.com/m 0.01s"


def test_unknown_when_nothing_recorded():
    assert coverage.executed("python", "1 passed", "a.py") is None
    assert coverage.reached(None, 1, 2) is None


def test_module_level_lines_count_only_when_flagged_directly():
    cov = {"lines": set(), "calls": set(), "module": {1}}
    assert coverage.reached(cov, 1, 1) is True
    assert coverage.reached(cov, 2, 5) is False


def test_transforming_js_runners_and_other_languages_are_left_alone():
    assert coverage.instrument("javascript", "npx karma start", "lib.js") == ("npx karma start", {})
    assert coverage.instrument("typescript", "npx ts-node t.ts", "lib.ts") == ("npx ts-node t.ts", {})
    assert coverage.instrument("java", "mvn test", "A.java") == ("mvn test", {})
    cmd, files = coverage.instrument("python", "python -m pytest t.py", "pkg/lib.py")
    assert "SLCOV_TARGET='pkg/lib.py'" in cmd and ".slcovhook/sitecustomize.py" in files


def _lib(tmp_path):
    (tmp_path / "lib.py").write_text("X = 1\n\ndef f(a):\n    if a:\n        return 1\n    return 2\n\ndef g():\n    return 3\n")
    return str(tmp_path)


@pytest.mark.parametrize("body,expect", [
    ("from lib import g\nassert g() == 3\n", False),
    ("from lib import f\nassert f(0) == 2\n", True),
    ("import lib\n", False),
])
def test_python_tracer_on_local_backend(tmp_path, body, expect):
    repo = _lib(tmp_path)
    cmd, files = coverage.instrument("python", "python t_sl.py", "lib.py")
    r = Sandbox("none", timeout=60).run(repo, "python", cmd, {"t_sl.py": body, **files})
    assert r.exit_code == 0, r.output
    assert coverage.reached(coverage.executed("python", r.output, "lib.py"), 3, 6) is expect


def test_exit_code_is_preserved(tmp_path):
    repo = _lib(tmp_path)
    cmd, files = coverage.instrument("python", "python t_sl.py", "lib.py")
    r = Sandbox("none", timeout=60).run(repo, "python", cmd, {"t_sl.py": "from lib import f\nassert f(1) == 2\n", **files})
    assert r.exit_code != 0 and "AssertionError" in r.output
    assert coverage.reached(coverage.executed("python", r.output, "lib.py"), 4, 5) is True


DOCKER = os.environ.get("SL_DOCKER_TESTS") == "1"


@pytest.mark.skipif(not DOCKER, reason="needs Docker (SL_DOCKER_TESTS=1)")
def test_go_and_node_in_docker(tmp_path):
    go = tmp_path / "go"
    go.mkdir()
    (go / "go.mod").write_text("module example.com/m\n\ngo 1.22\n")
    (go / "lib.go").write_text("package m\n\nfunc F(n int) int {\n\tif n > 0 {\n\t\treturn n\n\t}\n\treturn 0\n}\n\nfunc G() int { return 1 }\n")
    sb = Sandbox("docker", timeout=180)
    for test, expect in (("G()", False), ("F(1)", True)):
        cmd, files = coverage.instrument("go", "go test ./... -run TestX", "lib.go")
        r = sb.run(str(go), "go", cmd, {"x_test.go": f"package m\nimport \"testing\"\nfunc TestX(t *testing.T) {{ _ = {test} }}\n", **files})
        assert r.exit_code == 0, r.output
        assert coverage.reached(coverage.executed("go", r.output, "lib.go"), 3, 7) is expect
    js = tmp_path / "js"
    js.mkdir()
    (js / "lib.js").write_text("function f(n) {\n  if (n > 0) return n;\n  return 0;\n}\nfunction g() { return 1; }\nmodule.exports = { f, g };\n")
    for call, expect in (("g()", False), ("f(1)", True)):
        cmd, files = coverage.instrument("javascript", "node --test t_sl.js", "lib.js")
        r = sb.run(str(js), "javascript", cmd, {"t_sl.js": f"const t=require('node:test');const l=require('./lib');t('x',()=>l.{call});\n", **files})
        assert r.exit_code == 0, r.output
        assert coverage.reached(coverage.executed("javascript", r.output, "lib.js"), 1, 3) is expect


def test_jest_and_vitest_get_istanbul_flags_on_the_runner_segment():
    cmd, files = coverage.instrument("javascript", "npm ci >/dev/null && npx jest --ci src/a.sl.test.js", "src/a.js")
    assert files == {}
    jest_part = cmd.split("&&")[1]
    assert "--coverage --coverageReporters=json" in jest_part and "--collectCoverageFrom='src/a.js'" in jest_part
    assert "--coverageThreshold='{}'" in jest_part  # a project's thresholds can't fail the run
    v, _ = coverage.instrument("typescript", "npx vitest run src/a.sl.test.ts", "src/a.ts")
    assert "node_modules/@vitest/coverage-v8" in v and "--coverage.include='src/a.ts'" in v
    assert "else npx vitest run src/a.sl.test.ts; fi" in v  # unchanged without a coverage provider
    assert coverage.instrument("typescript", "npx tsx src/a.sl.test.ts", "src/a.ts") == ("npx tsx src/a.sl.test.ts", {})


def test_istanbul_and_jacoco_output_is_parsed():
    out = '@@SLCOV@@ {"lines": [2, 3, 4], "calls": [1]}\nPASS\n'
    cov = coverage.executed("javascript", out, "src/a.js")
    assert coverage.reached(cov, 3, 3) is True and coverage.reached(cov, 7, 8) is False
    jout = "@@SLCOV@@java 5 3\n@@SLCOV@@java 6 2\n@@SLCOV@@java 8 0\nBUILD SUCCESS\n"
    jc = coverage.executed("java", jout, "src/main/java/com/ex/Calc.java")
    assert jc["lines"] == {5, 6}
    assert coverage.reached(jc, 8, 8) is False and coverage.reached(jc, 4, 6) is True
    assert coverage.strip(jout) == "BUILD SUCCESS"


def test_java_needs_maven_and_a_standard_layout():
    cmd, _ = coverage.instrument("java", "mvn $MAVEN_ARGS -Dtest=X test", "src/main/java/com/ex/Calc.java")
    assert '"-DargLine=-javaagent:' in cmd and "destfile=$__w/.slcov/jacoco.exec" in cmd
    assert "! grep -q argLine pom.xml" in cmd  # projects with their own argLine keep it
    assert "-v pkg='com/ex' -v f='Calc.java'" in cmd
    assert coverage.instrument("java", "./gradlew test", "src/main/java/A.java") == ("./gradlew test", {})
    assert coverage.instrument("java", "mvn test", "lib/A.java") == ("mvn test", {})
