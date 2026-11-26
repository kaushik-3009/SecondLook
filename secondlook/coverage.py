"""Which lines of a file did a test actually execute?

A generated test that *passes* is evidence the code is correct only if it ran the
code in question. On the benchmark, half of the suspicions dropped because their
test passed were real bugs: the test simply never reached the buggy path. So the
verifier asks, for every test run, which lines of the suspected file executed.

`instrument()` wraps the test command so that, after it finishes, the executed
lines are printed on marker lines; `executed()` reads them back and `strip()`
removes them from the output shown to people. Everything is best effort: when a
language or runner isn't supported, `executed()` returns None ("unknown") and the
caller keeps its old behaviour.

  python      a tiny line tracer loaded through `sitecustomize` (any runner: pytest,
              unittest, plain scripts; no package needed)
  go          `go test -coverprofile` (statement blocks with their counts)
  javascript  NODE_V8_COVERAGE, only for runners that execute the source file as is
              (node, node --test, mocha, tap); jest/vitest transform the code, so
              their offsets wouldn't map to source lines
"""
from __future__ import annotations

import json
import re

MARK = "@@SLCOV@@"
OUT_DIR = "$__w/.slcov"  # $__w: the checkout root, captured before the test command runs
HOOK_DIR = ".slcovhook"

# Loaded by every Python process started with PYTHONPATH=<hook dir>. Records lines executed
# in the target file only, so the overhead is one cheap check per function call elsewhere.
_PY_HOOK = r'''
import atexit, json, linecache, os, sys, threading
_T = os.environ.get("SLCOV_TARGET", "")
_OUT = os.environ.get("SLCOV_OUT", "")
_lines, _calls, _module = set(), set(), set()
def _local(frame, event, arg):
    if event == "line":
        if frame.f_code.co_name != "<module>":
            _lines.add(frame.f_lineno)
        else:
            # def/class lines run at import whether or not anything is called: not evidence.
            text = linecache.getline(frame.f_code.co_filename, frame.f_lineno).lstrip()
            if not text.startswith(("def ", "async def ", "class ", "@")):
                _module.add(frame.f_lineno)
    return _local
def _global(frame, event, arg):
    fn = frame.f_code.co_filename
    if _T and fn.endswith(_T) and (len(fn) == len(_T) or fn[-len(_T) - 1] in "/\\"):
        if frame.f_code.co_name != "<module>":
            _calls.add(frame.f_code.co_firstlineno)
        return _local
    return None
def _dump():
    try:
        os.makedirs(_OUT, exist_ok=True)
        with open(os.path.join(_OUT, f"py-{os.getpid()}.json"), "w") as f:
            json.dump({"lines": sorted(_lines), "calls": sorted(_calls), "module": sorted(_module)}, f)
    except Exception:
        pass
if _T and _OUT:
    sys.settrace(_global)
    threading.settrace(_global)
    atexit.register(_dump)
'''

# Converts V8 block coverage (byte offsets, nested ranges) into executed line numbers.
_JS_DUMP = r'''
const fs = require("fs"), path = require("path");
const dir = process.argv[1], target = process.argv[2], root = process.argv[3];
let src; try { src = fs.readFileSync(path.join(root, target), "utf8"); } catch (e) { process.exit(0); }
const starts = [0]; for (let i = 0; i < src.length; i++) if (src[i] === "\n") starts.push(i + 1);
const lines = new Set(); let seen = false;
for (const f of (fs.existsSync(dir) ? fs.readdirSync(dir) : [])) {
  let data; try { data = JSON.parse(fs.readFileSync(path.join(dir, f), "utf8")); } catch (e) { continue; }
  for (const s of data.result || []) {
    const u = (s.url || "").replace(/^file:\/\//, "");
    if (!(u === path.join(root, target) || u.endsWith("/" + target))) continue;
    seen = true;
    const ranges = [];
    for (const fn of s.functions) for (const r of fn.ranges) ranges.push(r);
    for (let ln = 0; ln < starts.length; ln++) {
      let off = starts[ln]; const end = ln + 1 < starts.length ? starts[ln + 1] : src.length;
      while (off < end && /\s/.test(src[off])) off++;
      if (off >= end) continue;
      let best = null;
      for (const r of ranges) if (r.startOffset <= off && off < r.endOffset &&
          (!best || r.endOffset - r.startOffset <= best.endOffset - best.startOffset)) best = r;
      if (best && best.count > 0) lines.add(ln + 1);
    }
  }
}
if (seen) console.log("@@SLCOV@@ " + JSON.stringify({lines: [...lines].sort((a, b) => a - b)}));
'''

_JS_TRANSFORMING = re.compile(r"\b(jest|vitest|ts-node|tsx|ava|karma|react-scripts|babel-node)\b")
_JS_EXT = (".js", ".cjs", ".mjs", ".jsx", ".ts", ".tsx", ".mts", ".cts")
IST_DIR = "$__w/.slcov/ist"
JACOCO_VERSION = "0.8.12"
# Fetched during dependency setup (see sandbox.DEFAULT_SETUP["java"]).
JACOCO_AGENT = f"/work/.slm2/org/jacoco/org.jacoco.agent/{JACOCO_VERSION}/org.jacoco.agent-{JACOCO_VERSION}-runtime.jar"
JACOCO_CLI = f"/work/.slm2/org/jacoco/org.jacoco.cli/{JACOCO_VERSION}/org.jacoco.cli-{JACOCO_VERSION}-nodeps.jar"

# Istanbul's coverage-final.json (jest --coverage, vitest coverage) -> executed lines of one file.
# Statement and function ranges are already mapped back to source through source maps (ts-jest, babel).
_IST_DUMP = r'''
const fs = require("fs");
const file = process.argv[1], target = process.argv[2];
let data; try { data = JSON.parse(fs.readFileSync(file, "utf8")); } catch (e) { process.exit(0); }
for (const [p, cov] of Object.entries(data)) {
  const norm = p.split("\\").join("/");
  if (!(norm === target || norm.endsWith("/" + target))) continue;
  const lines = new Set(), calls = new Set();
  for (const [id, loc] of Object.entries(cov.statementMap || {})) {
    if (!(cov.s || {})[id]) continue;
    const a = loc.start.line, b = loc.end.line;
    if (b - a > 30) { lines.add(a); continue; }  // a wrapper statement says little about its insides
    for (let l = a; l <= b; l++) lines.add(l);
  }
  for (const [id, fn] of Object.entries(cov.fnMap || {})) if ((cov.f || {})[id]) calls.add(fn.decl ? fn.decl.start.line : fn.loc.start.line);
  console.log("@@SLCOV@@ " + JSON.stringify({lines: [...lines], calls: [...calls]}));
}
'''


def _js_runner(command: str) -> str | None:
    if re.search(r"\bvitest\b", command):
        return "vitest"
    if re.search(r"\bjest\b", command):
        return "jest"
    return None


def supported(language: str, command: str, target: str) -> bool:
    if language == "python":
        return target.endswith(".py")
    if language == "go":
        return target.endswith(".go") and "go test" in command
    if language in ("javascript", "typescript"):
        if not target.endswith(_JS_EXT):
            return False
        if _js_runner(command):
            return True  # istanbul coverage through the runner (vitest: only if its provider is installed)
        return language == "javascript" and target.endswith((".js", ".cjs", ".mjs")) and not _JS_TRANSFORMING.search(command)
    if language == "java":
        return target.endswith(".java") and re.search(r"\bmvn\b|\$MAVEN_ARGS", command) is not None
    return False


def _append_to_runner(command: str, runner: str, flags: str) -> str:
    """Add flags to the shell segment that invokes the runner (`a && npx jest x` -> flags after `x`)."""
    parts = re.split(r"(\s*(?:&&|;|\|\|)\s*)", command)
    for i in range(len(parts) - 1, -1, -2):
        if re.search(rf"\b{runner}\b", parts[i]):
            parts[i] = parts[i].rstrip() + " " + flags
            break
    return "".join(parts)


def instrument(language: str, command: str, target: str) -> tuple[str, dict[str, str]]:
    """Returns (command, extra files to drop into the checkout). The command keeps the
    test's exit code; coverage lines are appended to its output."""
    if not supported(language, command, target):
        return command, {}
    t = target.lstrip("./")
    if language == "python":
        cmd = (f"__w=$PWD; export SLCOV_TARGET={_q(t)} SLCOV_OUT={OUT_DIR} PYTHONPATH=$__w/{HOOK_DIR}${{PYTHONPATH:+:$PYTHONPATH}}; "
               f"rm -rf {OUT_DIR}; ( {command} ); __rc=$?; "
               f"for f in {OUT_DIR}/py-*.json; do [ -f \"$f\" ] && printf '{MARK} %s\\n' \"$(cat \"$f\")\"; done; exit $__rc")
        return cmd, {f"{HOOK_DIR}/sitecustomize.py": _PY_HOOK}
    if language == "go":
        prof = f"{OUT_DIR}/go.out"
        inner = command.replace("go test", f"go test -coverprofile={prof}", 1)
        cmd = (f"__w=$PWD; rm -rf {OUT_DIR}; mkdir -p {OUT_DIR}; ( {inner} ); __rc=$?; "
               f"[ -f {prof} ] && grep -F {_q('/' + t + ':')} {prof} | sed 's/^/{MARK}go /'; exit $__rc")
        return cmd, {}
    if language in ("javascript", "typescript") and _js_runner(command):
        runner = _js_runner(command)
        report = f"{IST_DIR}/coverage-final.json"
        if runner == "jest":
            # An empty threshold so a project's coverage thresholds can't turn this run into a failure.
            flags = (f"--coverage --coverageReporters=json --coverageDirectory={IST_DIR} "
                     f"--collectCoverageFrom={_q(t)} --coverageThreshold={_q('{}')}")
            inner = _append_to_runner(command, runner, flags)
        else:
            flags = (f"--coverage.enabled=true --coverage.reporter=json --coverage.reportsDirectory={IST_DIR} "
                     f"--coverage.include={_q(t)} --coverage.thresholds.lines=0 --coverage.thresholds.functions=0 "
                     f"--coverage.thresholds.branches=0 --coverage.thresholds.statements=0")
            with_cov = _append_to_runner(command, runner, flags)
            # vitest needs a coverage provider package; without one, run the test unchanged.
            inner = (f"if [ -d node_modules/@vitest/coverage-v8 ] || [ -d node_modules/@vitest/coverage-istanbul ]; "
                     f"then {with_cov}; else {command}; fi")
        cmd = (f"__w=$PWD; rm -rf {OUT_DIR}; mkdir -p {IST_DIR}; ( {inner} ); __rc=$?; "
               f"[ -f {report} ] && node -e {_q(_IST_DUMP)} {report} {_q(t)} 2>/dev/null; exit $__rc")
        return cmd, {}
    if language == "javascript":
        cmd = (f"__w=$PWD; rm -rf {OUT_DIR}; mkdir -p {OUT_DIR}/v8; ( export NODE_V8_COVERAGE={OUT_DIR}/v8; {command} ); __rc=$?; "
               f"node -e {_q(_JS_DUMP)} {OUT_DIR}/v8 {_q(t)} \"$__w\" 2>/dev/null; exit $__rc")
        return cmd, {}
    if language == "java":
        # JaCoCo agent through surefire's argLine. Projects that set their own argLine are left alone:
        # replacing it could change how their tests run.
        m = re.match(r"(?:.*/)?src/main/java/(.+)/([^/]+\.java)$", t) or re.match(r"(?:.*/)?src/main/java/([^/]+\.java)$", t)
        if not m:
            return command, {}
        pkg, fname = (m.group(1), m.group(2)) if m.lastindex == 2 else ("", m.group(1))
        exe = "$__w/.slcov/jacoco.exec"
        agent = f"-DargLine=-javaagent:{JACOCO_AGENT}=destfile={exe}"
        inner_cov = re.sub(r"\bmvn\b", lambda _: f'mvn "{agent}"', command, count=1)  # "..." so $__w expands
        cmd = (f"__w=$PWD; rm -rf {OUT_DIR}; mkdir -p {OUT_DIR}; "
               f"if [ -f {JACOCO_AGENT} ] && [ -f {JACOCO_CLI} ] && ! grep -q argLine pom.xml 2>/dev/null; "
               f"then ( {inner_cov} ); else ( {command} ); fi; __rc=$?; "
               f"if [ -f {exe} ]; then java -jar {JACOCO_CLI} report {exe} --classfiles target/classes "
               f"--sourcefiles src/main/java --xml {OUT_DIR}/jacoco.xml >/dev/null 2>&1; "
               f"[ -f {OUT_DIR}/jacoco.xml ] && tr '<' '\\n' < {OUT_DIR}/jacoco.xml | awk -v pkg={_q(pkg)} -v f={_q(fname)} '"
               "/^package name=/{ split($0,a,\"\\\"\"); inpkg=(a[2]==pkg) } "
               "/^sourcefile name=/{ split($0,a,\"\\\"\"); insrc=(inpkg && a[2]==f) } "
               "/^\\/sourcefile/{ insrc=0 } "
               "insrc && /^line nr=/{ n=$0; sub(/.*nr=\"/,\"\",n); sub(/\".*/,\"\",n); c=$0; sub(/.*ci=\"/,\"\",c); sub(/\".*/,\"\",c); "
               f"print \"{MARK}java \" n \" \" c }}' ; fi; exit $__rc")
        return cmd, {}
    return command, {}


def executed(language: str, output: str, target: str | None = None) -> dict | None:
    """{"lines": set, "calls": set, "module": set} of executed lines in the target, or
    None when nothing was recorded (unsupported, or the run never got that far)."""
    lines, calls, module, found = set(), set(), set(), False
    for raw in (output or "").splitlines():
        if not raw.startswith(MARK):
            continue
        rest = raw[len(MARK):].strip()
        if rest.startswith("java "):
            m = re.match(r"java (\d+) (\d+)$", rest)  # JaCoCo: line number, covered instructions
            if m:
                found = True
                if int(m.group(2)) > 0:
                    lines.add(int(m.group(1)))
            continue
        if rest.startswith("go "):
            # "<import path>/<file>.go:12.34,15.2 3 1"  (start line.col,end line.col statements count)
            m = re.match(r"go \S+:(\d+)\.\d+,(\d+)\.\d+ \d+ (\d+)$", rest)
            if m:
                found = True
                if int(m.group(3)) > 0:
                    lines.update(range(int(m.group(1)), int(m.group(2)) + 1))
            continue
        try:
            d = json.loads(rest)
        except ValueError:
            continue
        found = True
        lines.update(d.get("lines", []))
        calls.update(d.get("calls", []))
        module.update(d.get("module", []))
    if not found:
        return None
    return {"lines": lines, "calls": calls, "module": module}


def reached(cov: dict | None, start: int, end: int, slack: int = 0) -> bool | None:
    """Did the run execute the flagged range? None = unknown."""
    if cov is None:
        return None
    rng = set(range(max(1, start - slack), max(start, end) + slack + 1))
    if rng & cov["lines"] or rng & cov["calls"]:
        return True
    # Module-level code (constants, top-level statements) counts only when the flag is on it.
    return bool(set(range(start, max(start, end) + 1)) & cov["module"])


def strip(output: str) -> str:
    return "\n".join(l for l in (output or "").splitlines() if not l.startswith(MARK))


def _q(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"
