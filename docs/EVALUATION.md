# Evaluation

The project's central claim is that executing a targeted test before commenting makes an LLM reviewer
**precise enough to leave on**. This document defines how that claim is measured.

> **Status (2026-11-16).** The benchmark, the scorer, the labelling tool, the oracle, and the run
> configurations for every ablation are built and committed. The LLM-backed runs need an
> `ANTHROPIC_API_KEY`, which this environment does not have, so the results table currently holds only
> the non-LLM baselines. See *Producing the numbers* below; it is a single command per run.

## 1. Benchmark

### Construction ("revert the fix")

`bench/mine.py` scans the history of 27 popular repositories (9 Python, 9 JavaScript/TypeScript, 9 Go)
for non-merge commits whose message describes a bug fix and whose source change is small (1–3 source files,
1–40 changed lines). For a fix commit **F** with parent **P**:

- **head** = P (the buggy code, old tests), **base** = P + the *source* part of F;
- the PR diff (base → head) therefore re-introduces the bug;
- **ground truth** = the head-side lines the fix modified (for pure insertions, the lines around the
  insertion point);
- the fix's own test changes are kept out of the PR and stored as `hidden_test_patch` (an oracle, never
  shown to the reviewer).

**Clean PRs** are real feature/refactor commits (C, parent P) of similar size, so any comment on them
counts as a false positive (an assumption; see *Limitations*).

All PR titles are replaced at run time by a neutral template ("Update a.py, b.go"), because mined bug
titles are synthetic while clean titles are real commit subjects, which would leak the label.

### Two variants

| Dataset | File | PRs | Bug / clean | Bug-PR size (median changed lines) | Purpose |
|---|---|---|---|---|---|
| `plain` | `bench/data/instances.jsonl` | 324 | 216 / 108 | 6 | Detection *given* the location |
| **`diluted`** (default) | `bench/data/instances_diluted.jsonl` | 275 | 167 / 108 | 29 (p90 70); clean median 37 | Realistic PRs: the bug is mixed with unrelated work |

Language split of the diluted set: Python 58 bug / 36 clean, JS/TS 42 / 36, Go 67 / 36. Built from 27 repos,
pinned to the HEADs recorded in `bench/data/manifest.json`.

**Why the diluted set exists.** In `plain`, the diff *is* the bug, so localisation is free. A
non-LLM baseline that comments on the first added line of the largest hunk scores **99.5% recall** there.
`bench/dilute.py` adds a *distractor* to every bug PR: the source change of a real non-fix commit made
shortly after the fix in the same repo, touching different files, which applies cleanly to P. The same
baseline drops to **28.7% recall** on the diluted set, so recall there measures something.

### Oracle check (no LLM)

`python -m bench.oracle` applies each fix's own regression test (`hidden_test_patch`) and runs it in the
sandbox on head and base. An instance is **discriminating** when the test fails on head and passes on base.
This validates the benchmark (the bug is real and observable) and the sandbox (dependency setup + offline
execution per language), and it gives an *upper bound* for what execution-based verification can confirm
with the repo's own tooling. Results are written to `bench/results/oracle.json`; see §5.

## 2. Metrics (`bench/score.py`)

A posted comment **matches** a ground-truth bug when it is on the same file and its line range
(flagged line, end line, and the commented range including any suggestion) is within ±3 lines of a
ground-truth line.

| Metric | Definition |
|---|---|
| **Recall** | share of bug PRs with ≥ 1 matching *posted* comment (bootstrap 95% CI over PRs) |
| Candidate recall | same over all stage-1 candidates: the ceiling that filtering can keep |
| **Precision (auto)** | matching posted comments / all posted comments (bug and clean PRs). A lower bound: an unmatched comment may flag a different real issue |
| **Precision (est.)** | auto precision corrected with hand labels: matched + labelled-real + (labelled-real rate × unlabelled unmatched), over all posted. With no labels it equals the auto value |
| **False comments per clean PR** | posted comments on clean PRs / clean PRs (also a label-corrected variant) |
| Precision by tier | the same, split by `confirmed` / `plausible` / `unverified` |
| Latency p50 / p95 | per-PR pipeline wall time (context + LLM + sandbox) |
| Cost per PR | mean and p95 of API cost (tokens × list price, cache reads/writes priced separately) |

### Hand labelling

`python -m bench.label --run full --n 40` samples unmatched posted comments (half from clean PRs, half
from bug PRs; seeded), shows the diff excerpt, the comment and the *hidden* original commit message, and
records `real` / `not real` in `bench/labels/labels.jsonl`. Labels are keyed by
(instance, path, line, title), so identical comments from other runs reuse them. `--export sheet.md` /
`--import sheet.md` support labelling in an editor or by a second person.

## 3. Ablations

| Run | Command | Question |
|---|---|---|
| `full` | `python -m bench.run --name full` | Opus 5.5, repo context, sandbox verification |
| `no-verify` | `--no-verify` | How much does execution improve precision? Without stage 2 a candidate is posted if its self-reported confidence ≥ 0.6 |
| `no-context` | `--no-context` | Diff only: no touched-function bodies, callers, related tests, conventions |
| `sonnet` | `--model claude-sonnet-5-5` | Second model, same pipeline |
| `heuristic` | `--reviewer heuristic` | Non-LLM floor: comment on the largest hunk |

`bench.score` reports each ablation as a *paired* difference on the instances both runs completed.

## 4. Producing the numbers

```bash
export ANTHROPIC_API_KEY=…
make bench-all SAMPLE=120 JOBS=3     # stratified 120-PR subset, all runs, then score
# or the full 275-PR set: make bench-all JOBS=4
python -m bench.label --run full --n 40
make bench                           # rescore with labels
git add bench/runs bench/cache bench/results bench/labels && git commit -m "benchmark results"
```

Every LLM response is written to a content-addressed cache (`bench/cache/`). Committing `bench/runs/*`
(predictions) and `bench/cache/` gives two levels of reproducibility:

- `make bench`: recomputes every metric from the committed predictions (seconds; no network, no key).
  CI fails if the committed `bench/results/` is stale.
- `make bench-replay`: re-executes the whole pipeline (checkouts, context, sandbox runs) with LLM calls
  served from the cache (`--replay` makes a cache miss an error). Sandbox outcomes are deterministic up to
  test flakiness.

Rough cost, to be replaced by measured numbers: Opus 5.5 at effort `high` is estimated at $0.3–1.5 per PR
(stage 1 ≈ 15–40k input tokens; each verified candidate adds a test-writing call, a judge call and, on
infrastructure failures, up to two repairs). That is ≈ $100–250 for a full diluted run; Sonnet 5.5 costs
about half.

## 5. Results

Generated tables: [`bench/results/REPORT.md`](../bench/results/REPORT.md). Current committed numbers:

| Run | Dataset | PRs | Recall | Precision (auto) | False comments / clean PR |
|---|---|---|---|---|---|
| heuristic | diluted | 275 | 28.7% (22.0–35.2) | 17.4% | 1.00 |
| heuristic-plain | plain | 324 | 99.5% (98.5–100) | 66.6% | 1.00 |
| **ernie** (`baidu/ernie-5.5-flash-preview:free`) | diluted, 30-PR stratified sample | 30 | **50.0%** (26.7–75.0) | **69.2%** | **0.08** |
| **nemotron** (`nvidia/nemotron-3.5-super-vl:free`) | same 30 | 30 | 22.2% (5.3–42.9) | 50.0% | 0.00 |
| full / no-verify / no-context / sonnet (Claude) | diluted | — | *pending Anthropic key* | | |

Free-model runs via OpenRouter, 20 requests/minute, $0. Verification tiers: ERNIE's **confirmed**
comments were 83% precise (5/6) vs 57% for **plausible** (4/7), which is the execution-verification effect
on a small sample. Latency p50/p95: ERNIE 79s/408s, Nemotron 92s/499s. Caveats: n=30, so the CIs are wide;
"precision (auto)" is a lower bound until unmatched comments are hand-labelled; repos whose dependencies
weren't already in the sandbox cache couldn't install here (no container egress), so those PRs fell back
to the skeptic tier.

**Oracle, all 214 bug PRs with a hidden test** (`make oracle-proxy` in this cloud environment;
summary in `bench/results/oracle.json`, per-PR rows in `bench/runs/_oracle/results.jsonl`):

| | Go | JS/TS | Python | All |
|---|---|---|---|---|
| **Fails on head, passes on base** (bug observable by execution) | **45/72 (62%)** | **26/71 (37%)** | **30/71 (42%)** | **101/214 (47%)** |
| Couldn't build/run on either side | 9 | 34 | 31 | 74 |
| Passes on both (test doesn't exercise the reverted change) | 5 | 7 | 8 | 20 |
| Fails on both | 7 | 4 | 1 | 12 |
| Other (asymmetric infra, no test command) | 6 | 0 | 1 | 7 |

Why the rest don't run, from inspecting the outputs: code too old for today's toolchains (Python 2 syntax,
pytest "yield tests", `imp`/`pkg_resources` removed from Python 3.12, Go code rejected by Go 1.24),
upstream tests that call an API the fix itself added (they can't compile against the buggy code), JS repos
whose dependency install fails under `npm ci --ignore-scripts` or needs a build step, and test-only
dependencies the project never declared.

What it means for the headline metrics:
- **47% is the ceiling for "confirmed by execution" recall with the project's own tooling.** The reviewer
  writes its own tests, so it isn't bound to the upstream test, but it runs in the same environments.
- `confirmed`-tier precision is the interesting number on these 101 PRs; on the rest, the pipeline should
  fall back to `plausible` (skeptic pass) or stay silent, which the tier breakdown in `REPORT.md` shows.

Getting here fixed seven sandbox bugs, among them a dead Docker daemon reported as a *failing test*
(which would have "confirmed" untested bugs), npm/DNS errors and Node loader errors counted as failures,
pip silently skipping unknown extras, PEP 735 dependency groups not installed, and a cache-write race
between worker threads.

## 6. Live metrics (dogfooding)

The production service records, per inline comment: 👍/👎 reactions (hourly sweep), whether the author
changed the flagged lines (on re-review and on close), and deletion. The dashboard reports accept rate
(👍 > 👎 among reacted comments), dismiss rate, and the flagged-lines-changed rate.
`secondlook export-feedback --out live.jsonl` dumps one row per comment with a `useful` label
(👍 majority or lines changed → true, 👎 majority → false), which is reported next to benchmark precision.
Note: these signals are biased toward engaged authors, and "lines changed" can be a coincidence. Treat them
as a check on the benchmark, not a replacement for it.

## 7. Limitations

- **Synthetic PRs.** Reverted fixes are real bugs that were really fixed, but the PR around them is
  constructed. The diluted set adds realistic noise, not a realistic PR narrative.
- **Clean ≠ bug-free.** A comment on a clean PR may be a true positive that was never fixed upstream.
  Hand labels on clean-PR comments correct for this (`false_comments_per_clean_pr_labeled`).
- **Regex-mined fixes.** A few "fix" commits are cosmetic (e.g. aliasing, regex data tweaks). The
  oracle's discriminating flag identifies the subset with an observable failure; scoring on that subset is
  a stricter variant.
- **Ground-truth locality.** A correct comment on a caller rather than the fixed line counts as a miss
  under ±3 lines; hand labelling catches these.
- **Contamination.** These repositories are popular and the fixes are public; a model may have seen them.
  Precision on clean PRs and the verification-gain ablation are less affected than raw recall.
