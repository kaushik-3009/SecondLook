# Benchmark mining (`bench/mine.py`)

`bench/mine.py` builds `bench/data/instances.jsonl` (the benchmark) and
`bench/data/manifest.json` (provenance) from the git history of 27 popular
Python, JavaScript/TypeScript and Go repositories. It uses only the Python
standard library and the `git` CLI.

```
python bench/mine.py                    # full run, default repos, writes bench/data/
python bench/mine.py --help             # --repos --per-repo --out --seed --max-commits --fetch --jobs
```

Repositories are bare-cloned (full history) into
`${SECONDLOOK_CACHE:-~/.cache/secondlook}/repos/<owner>__<name>`. Existing
clones are **not** fetched unless `--fetch` is passed, so reruns are reproducible.
Given the same repository HEADs (recorded in `manifest.json`) and options, the
output is byte-identical. Candidates are sorted by sha and shuffled with a seeded
RNG for each repo and kind.

## Method

**Bug instances ("revert the fix").** Take a non-merge commit F (parent P) whose
subject looks like a fix (`FIX_RE`: fix/bug/crash/incorrect/wrong/regression/panic/
nil/race/leak/broken/…; conventional `fix:` prefix) and does not look like
docs/typo/lint/CI/test/deps/version-bump/style/perf/etc. (`EXCLUDE_RE`). Split its
files into *source* (target extensions, not tests/docs/examples/vendored/
generated/build config) and *test* (`test_*.py`, `*_test.py`, `tests/`,
`*_test.go`, `testdata/`, `*.test|spec.[jt]s`, `test/`, `__tests__/`, …). Then
require all of the following:

- 1–3 source files, each modified (not added or deleted), and not generated.
- 1–40 changed source lines in total, with at least one non-comment, non-blank
  change. A fix that only inserts lines may add at most 12.

The PR is **head = P** (buggy) and **base = P + the source part of F**. The diff
(base→head) is the reverse of the fix's source changes. The fix's test changes
are excluded from the diff and stored as `hidden_test_patch`, which applies on
head. Ground truth is the P-side lines the fix removed or modified. For a
pure-insertion hunk, it is the head lines just before and after the insertion
point. Fixes that also touch tests are preferred: 214 of the 216 bug instances
have one.

**Clean instances.** Take a non-merge commit C whose subject looks like a
feature or refactor (feat/add/support/refactor/improve/allow/implement/…). The
whole message must not match `FIX_RE`, and the subject must not be about
tests/CI/tooling. C must change 1–4 source files and 3–80 source lines. The PR
is base = P, head = C. The diff covers both source and test files. Ground truth
is `[]`.

Each repo contributes at most `--per-repo` instances (default 12: 8 bug and
4 clean). The miner checks every instance and drops failures:
`git apply -R --check` of `diff` must succeed on head, and
`git apply --check` of `hidden_test_patch` must succeed on head. Both checks
run against a temporary index, so no worktree is needed.

## Schema (one JSON object per line, sorted by `id`)

`id` (`<py|js|ts|go>-<repo name, non [A-Za-z0-9_-] → '-'>-<sha7 of F or C>`),
`kind` (`bug`|`clean`), `language` (`python`|`javascript`|`typescript`|`go`;
`typescript` when any changed source file is `.ts`), `repo`, `repo_url`,
`head_sha` (bug: P, clean: C), `parent_sha` (P), `source_sha` (bug: F, clean: C),
`title`, `diff` (unified `-U3`, `a/` `b/` prefixes, base→head),
`ground_truth` (`[{"path", "lines": [...]}]` with head-side line numbers),
`hidden_test_patch`, `source_message` (analysis only, never show it to the reviewer),
`stats` (`src_lines_changed`, `files`).

Bug titles are synthesized from the file and function names in the hunk headers,
for example "Refactor parse_args" or "Update index.js". Clean titles are the
original commit subject.

## Known limitations

- **Easier than real PRs.** A bug PR's diff is exactly the reverted fix, so every
  changed line is near the bug. In real PRs the bug is surrounded by unrelated
  changes. Localisation scores are therefore optimistic.
- **Title style leaks the kind.** Bug titles are synthetic and terse, while
  clean titles are real commit subjects. A reviewer should not be scored on
  titles, or the titles should be hidden or neutralised for both kinds.
- **Clean PRs are assumed bug-free.** Some of them likely introduced bugs that
  were fixed later. "False positives" on clean PRs are an upper bound.
- **Regex fix detection is noisy.** A few "fixes" are really features, compatibility
  shims, data or regex tweaks (for example validator.js phone patterns), or
  refactors. Some reverts are not observable behaviour bugs.
- **Ground truth for deletion-only bugs** (where the fix added a guard) points to
  the lines around where code is missing, not at a "wrong" line.
- **Old history.** Some instances come from old revisions (Python 2-era code,
  lodash `lodash.js` monolith, early express). Their hidden tests may not run
  on a modern toolchain.
- **Repo-specific scoping.** The `mde/ejs` history also contains the Geddy
  framework, so only `lib/ejs.js` and `lib/utils.js` are mined there.
  Generated, locale and fp files are excluded for some repos (see
  `DEFAULT_REPOS`).
- TypeScript has few instances (12 bug / 3 clean). JS and TS are balanced as one
  group (72 bug / 36 clean).
