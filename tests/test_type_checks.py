"""Type-check evidence: parsing each tool's output and keeping only errors the change introduces.
(The tools themselves run in the sandbox; see the Docker check in the commit message.)"""
from types import SimpleNamespace

from secondlook import diff as diffmod
from secondlook.pipeline import type_checks

DIFF = ("diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1,3 +1,3 @@\n"
        " export function len(s: string): number {\n-  return s.length;\n+  return s.length + 'x';\n }\n")


class FakeVerifier:
    """Stands in for the sandbox: returns canned tool output per checkout."""

    def __init__(self, head_out, base_out):
        self.sandbox = object()
        self.outs = {"head": head_out, "base": base_out}

    def prepare(self, *a):
        return True

    def _run(self, repo_dir, lang, t, **kw):
        return SimpleNamespace(error=None, timed_out=False, exit_code=0, output=self.outs[repo_dir])


def _plan_dir(tmp_path):
    (tmp_path / "tsconfig.json").write_text("{}")
    return str(tmp_path)


def test_parsers():
    tsc = type_checks._errors({"tool": "tsc", "rx": type_checks._TSC},
                              "src/a.ts(2,3): error TS2322: Type 'string' is not assignable to type 'number'.\n")
    assert tsc == [("src/a.ts", 2, "TS2322: Type 'string' is not assignable to type 'number'.")]
    vet = type_checks._errors({"tool": "go vet", "rx": type_checks._VET},
                              "# example.com/m\n./m.go:6:9: fmt.Sprintf format %d has arg \"n\" of wrong type string\n")
    assert vet == [("m.go", 6, 'fmt.Sprintf format %d has arg "n" of wrong type string')]
    mypy = type_checks._errors({"tool": "mypy", "rx": type_checks._MYPY},
                               'm.py:2: error: Incompatible return value type (got "str", expected "int")  [return-value]\n')
    assert mypy == [("m.py", 2, 'Incompatible return value type (got "str", expected "int")')]


def test_only_new_errors_on_changed_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(type_checks, "plan", lambda files, head: [
        {"language": "typescript", "tool": "tsc", "rx": type_checks._TSC, "command": "tsc"}])
    head = ("src/a.ts(2,3): error TS2322: Type 'string' is not assignable to type 'number'.\n"
            "src/a.ts(3,1): error TS1005: '}' expected.\n"          # line 3 not changed by the PR
            "src/b.ts(9,1): error TS2304: Cannot find name 'x'.\n")  # file not in the PR
    found = type_checks.new_errors(FakeVerifier(head, ""), diffmod.parse(DIFF), "head", "base")
    assert [(c.path, c.line, c.category, c.tier) for c in found] == [("src/a.ts", 2, "type-error", "confirmed")]
    # The same error already on the base (even at another line) is not new.
    base = "src/a.ts(7,3): error TS2322: Type 'string' is not assignable to type 'number'.\n"
    assert type_checks.new_errors(FakeVerifier(head, base), diffmod.parse(DIFF), "head", "base") == []


def test_plan_needs_project_configuration(tmp_path):
    files = diffmod.parse(DIFF)
    assert type_checks.plan(files, str(tmp_path)) == []                       # no tsconfig.json
    assert [r["tool"] for r in type_checks.plan(files, _plan_dir(tmp_path))] == ["tsc"]
    py = diffmod.parse("diff --git a/m.py b/m.py\n--- a/m.py\n+++ b/m.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n")
    assert type_checks.plan(py, str(tmp_path)) == []                          # mypy not configured
    (tmp_path / "pyproject.toml").write_text("[tool.mypy]\nstrict = true\n")
    assert [r["tool"] for r in type_checks.plan(py, str(tmp_path))] == ["mypy"]
