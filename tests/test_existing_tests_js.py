"""Existing JavaScript/TypeScript tests: runner detection and which test files run (the Docker run is
exercised separately; jest needs packages from the network)."""
import json

from secondlook import diff as diffmod
from secondlook.pipeline import existing_tests


def _pkg(d, **pkg):
    (d / "package.json").write_text(json.dumps(pkg))


def test_runner_detection(tmp_path):
    _pkg(tmp_path, devDependencies={"vitest": "1"}, scripts={"test": "vitest"})
    assert existing_tests.js_runner(str(tmp_path)) == "vitest"
    _pkg(tmp_path, scripts={"test": "jest --ci"})
    assert existing_tests.js_runner(str(tmp_path)) == "jest"
    _pkg(tmp_path, devDependencies={"mocha": "10"})
    assert existing_tests.js_runner(str(tmp_path)) == "mocha"
    _pkg(tmp_path, devDependencies={"tap": "1"})
    assert existing_tests.js_runner(str(tmp_path)) is None
    (tmp_path / "package.json").write_text("{not json")
    assert existing_tests.js_runner(str(tmp_path)) is None


def test_plan_runs_related_test_files_that_exist_on_base(tmp_path):
    import subprocess

    for side in ("head", "base"):
        d = tmp_path / side
        (d / "src").mkdir(parents=True)
        _pkg(d, devDependencies={"jest": "29"})
        (d / "src" / "lib.ts").write_text("export const a = 1;\n")
        (d / "src" / "lib.test.ts").write_text("test('a', () => {});\n")
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        subprocess.run(["git", "-C", str(d), "add", "-A"], check=True)
    diff = "diff --git a/src/lib.ts b/src/lib.ts\n--- a/src/lib.ts\n+++ b/src/lib.ts\n@@ -1 +1 @@\n-export const a = 1;\n+export const a = 2;\n"
    runs = existing_tests.plan(diffmod.parse(diff), str(tmp_path / "head"), str(tmp_path / "base"))
    assert [(r["language"], r["test_file"], r["command"]) for r in runs] == [
        ("typescript", "src/lib.test.ts", "npx --no-install jest --ci --runTestsByPath src/lib.test.ts")]
    # A runner that differs between base and head (e.g. a migration) is not compared.
    _pkg(tmp_path / "base", devDependencies={"mocha": "10"})
    assert existing_tests.plan(diffmod.parse(diff), str(tmp_path / "head"), str(tmp_path / "base")) == []
