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


def supported(language: str, command: str, target: str) -> bool:
    if language == "python":
        return target.endswith(".py")
    if language == "go":
        return target.endswith(".go") and "go test" in command
    if language == "javascript":
        return target.endswith((".js", ".cjs", ".mjs")) and not _JS_TRANSFORMING.search(command)
    return False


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
    if language == "javascript":
        cmd = (f"__w=$PWD; rm -rf {OUT_DIR}; mkdir -p {OUT_DIR}/v8; ( export NODE_V8_COVERAGE={OUT_DIR}/v8; {command} ); __rc=$?; "
               f"node -e {_q(_JS_DUMP)} {OUT_DIR}/v8 {_q(t)} \"$__w\" 2>/dev/null; exit $__rc")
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
