# Evaluation

The project's central claim is that executing a targeted test before commenting makes an LLM reviewer
**precise enough to leave on**. This document defines how that claim is measured.

Current results: [`bench/results/REPORT.md`](../bench/results/REPORT.md) (generated) and the
[benchmarks page](https://second-look-gamma.vercel.app/benchmarks).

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
`--import sheet.md --by human|ai` support labelling in an editor or by a second person; each label records
who made it and why.

**Current labels are AI labels, not human ones.** The 40 items in `bench/labels/sheet-glm-opus.md` (20 from
clean PRs, 20 from bug PRs of the main GLM run) were judged by a separate AI agent that read each comment
against the real source at the PR head and, for several items, ran the code. Result: 24 real, 16 not real
(clean PRs 9/20 real, bug PRs 15/20). Some "real" items on bug PRs come from the benchmark's dilution (a
hunk grafted from another commit that does not compile on its own) rather than from the original change,
so treat the estimate as optimistic. Headline precision and the per-tier numbers never use labels;
only `precision_est` and `false_comments_per_clean_pr_labeled` do, extrapolated separately for clean and
bug PRs. For the main run that gives an estimated 84% of comments pointing at a real issue (vs 59%
ground-truth) and 0.22 false comments per clean PR (vs 0.31). A human pass over the same sheet is the
right next step before quoting these.

## 3. Ablations

| Run | Command | Question |
|---|---|---|
| `glm` | `make bench-glm` (first step) | GLM-5.3-Flash via OpenRouter, repo context, sandbox verification: the main configuration |
| `glm-no-verify` | `--no-verify` | What does execution add? Without stage 2 a suspicion is posted if its self-reported confidence ≥ 0.6 |
| `glm-no-context` | `--no-context` | Diff only: no touched-function bodies, callers, related tests, conventions (40-PR sample) |
| `ernie`, `nemotron` | `--model …` | Two free models, same pipeline (30-PR sample) |
| `heuristic` | `--reviewer heuristic` | Non-LLM floor: comment on the largest hunk |
| `full`, `sonnet` | `--model claude-…` | Claude runs; need an Anthropic key |

`bench.score` reports each ablation as a *paired* difference on the instances both runs completed.
`bench/policy.py` replays alternative **posting policies** over a run's recorded candidates (tier, confidence,
verification outcome) with no model calls; a test checks that replaying the run's own policy reproduces its
scored numbers exactly.

## 4. Producing the numbers

```bash
export OPENROUTER_API_KEY=…
make bench-glm                       # main run + ablations, each under a hard $ cap (GLM_BUDGET=…)
python -m bench.policy glm           # posting-policy what-ifs, free
python -m bench.label --run glm --n 40
make bench                           # rescore (with labels)
```

Every LLM response is written to a content-addressed cache (`bench/cache/`). Committing `bench/runs/*`
(predictions) and `bench/cache/` gives two levels of reproducibility:

- `make bench`: recomputes every metric from the committed predictions (seconds; no network, no key).
  CI fails if the committed `bench/results/` is stale.
- `make bench-replay`: re-executes the whole pipeline with LLM calls served from the cache (`--replay`
  makes a cache miss an error). Sandbox outcomes are deterministic up to test flakiness.

Measured cost: GLM-5.3-Flash through the provider chain cost **$0.0027 per pull request** (p95 well under a
cent); the full benchmark campaign (275-PR main run, 275-PR no-verify ablation, 40-PR no-context ablation,
provider probes) cost **$0.97** in total.

## 5. Results

Generated tables: [`bench/results/REPORT.md`](../bench/results/REPORT.md); website:
[benchmarks](https://second-look-gamma.vercel.app/benchmarks).

| Run | PRs | Bugs found (95% CI) | Precision (auto) | False comments / clean PR | p50 / p95 | Cost / PR |
|---|---|---|---|---|---|---|
| **glm** (GLM-5.3-Flash, full pipeline) | 275 | **53.3%** (45.5–61.5) | **59.4%** | **0.31** | 52s / 289s | $0.0027 |
| glm-no-verify | 275 | 68.9% (62.0–75.9) | 61.2% | 0.41 | (stage 1 shared) | (shared) |
| glm-no-context | 39 | 50.0% (28.6–69.6) | 56.5% | 0.13 | 57s / 293s | $0.0023 |
| ernie (ERNIE 5.5 Flash, free) | 30 | 50.0% (26.7–75.0) | 69.2% | 0.08 | 79s / 408s | free |
| nemotron (Nemotron 3.5 Super, free) | 30 | 22.2% (5.3–42.9) | 50.0% | 0.00 | 92s / 499s | free |
| heuristic | 275 | 28.7% (22.0–35.2) | 17.4% | 1.00 | — | — |
| heuristic-plain (plain set) | 324 | 99.5% (98.5–100) | 66.6% | 1.00 | — | — |

The no-verify run reused the main run's stage-1 responses from the cache (identical prompts), so its
candidates are *exactly* the same; the difference is purely what verification and filtering do with them.
That also means its cost and latency columns aren't comparable.

### What verification did, honestly

- Stage 1 already put a candidate on the real bug in **84%** of bug PRs. The full pipeline posted on 53%, the
  confidence-only rule on 69%.
- With verification, **false comments on clean PRs fell from 0.41 to 0.31**, and precision did *not* rise
  (59.4% vs 61.2%).
- By verification outcome, the share of *candidates* (posted or not) that hit the real bug. The site's
  "65% precise when confirmed" counts *posted* comments instead: 59 of 91.

  | Outcome | Hit the real bug |
  |---|---|
  | confirmed by a failing test | 65% (64/98) |
  | not executable, skeptic upheld | 56% (36/64) |
  | **refuted by a passing test** | **47% (42/89)** |
  | not executable, skeptic rejected | 33% (25/76) |
  | untestable | 30% (8/27) |

  A failing test is strong evidence. A *passing* test is weak evidence: about half the time the generated
  test simply didn't exercise the bug. And the skeptic pass vetoed many real bugs. Part of this is the
  environment: repos missing from the dependency cache couldn't install here (no container egress), so many
  suspicions were never executed at all.

### Posting policy change (v0.5.0)

Replaying policies over the same candidates (`bench/policy.py`), tuned on a random half of the PRs (by id
hash) and evaluated on the other half:

| Held-out half | Bugs found | Precision | False / clean PR |
|---|---|---|---|
| v0.4 policy (skeptic decides untested suspicions) | 56.8% | 57.1% | 0.38 |
| **v0.5 policy** (proven → post; refuted → drop; untested → post only at confidence ≥ 0.85) | 54.1% | **62.0%** | **0.30** |

The new policy is the default from v0.5.0 (`unproven_min_confidence: 0.85`; the skeptic pass is opt-in). It
also removes one model call per untested suspicion. These numbers are a replay of recorded candidates, not a
fresh run; the next benchmark run measures the policy live.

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
  fall back to `plausible` (confidence ≥ `unproven_min_confidence`) or stay silent, which the tier breakdown in `REPORT.md` shows.

Getting here fixed seven sandbox bugs, among them a dead Docker daemon reported as a *failing test*
(which would have "confirmed" untested bugs), npm/DNS errors and Node loader errors counted as failures,
pip silently skipping unknown extras, PEP 735 dependency groups not installed, and a cache-write race
between worker threads.

### New evidence in 0.6.0, measured without a model

`python -m bench.evidence --run glm` replays the main run's *stored* tests in the sandbox, with no model
calls, to estimate what the 0.6.0 evidence changes would have done (`bench/results/evidence-glm.json`).

**Coverage gate.** The 89 suspicions refuted by a passing test were rerun with coverage on.
- Only 46 passed again; **39 now fail**. Reruns use environments rebuilt since the original run and some
  tests are order- or time-sensitive, so a single passing run was weaker evidence than it looked. This alone
  is a reason to treat a pass as "refuted" only with corroboration.
- Of the 35 reproduced passes where coverage is known (Python, Go, plain Node), **14 (40%) never executed the
  flagged lines**. Six of those 14 were the real bug. The coverage gate stops dropping them.
- Projected effect, if those 14 end as inconclusive and post only at confidence ≥ 0.85: 7 more comments, 4 of
  them on the real bug, **4 more bug PRs found (recall about 53% → 56%)**, precision about unchanged, and 2 more
  comments on clean PRs (0.31 → 0.32 per clean PR). In a live run the retry gets told the test missed the
  code, so some of these would instead be confirmed; the projection is conservative.
- Even tests that *did* reach the code and pass were the real bug 48% of the time (21 cases). Reaching the
  code is necessary, not sufficient: hence the optional `double_check_refutations`.

**Fix check.** 78 posted, confirmed comments carried a suggested fix. Applying it and rerunning the proving
test: **42 fixes passed, 20 failed** (a third of those that could be judged were wrong), 16 couldn't be judged. From 0.6.0 those 20 are
withheld and the 42 are labelled "Fix checked".

**End to end, with the model** (`bench/runs/glm-v06`, 39 PRs from the same stratified sample as the
no-context ablation, $0.09). On the same pull requests, 0.5.0 → 0.6.0: precision **60% → 70%**, false comments
per clean PR **0.27 → 0.13**, bugs found **54% → 54%**, cost $0.0029 → $0.0023 per PR, p50 latency 52 s → 41 s.
Confirmed comments were 85% precise (11 of 13). A sample this small moves a lot with a handful of comments,
so treat it as a direction. (This run's per-check fields, such as which fixes were checked, weren't saved by
the benchmark writer at the time; a replay from the cache can't reproduce them because judge prompts contain
live test output. The breakdowns above come from the 123-PR replay instead.)

**Existing tests** on a random sample of 40 Python and Go PRs: 1 of 31 bug PRs flagged (on the real bug),
0 of 9 clean PRs. That this benchmark gives the check little to find is expected: every bug in it shipped,
so by construction it got past the project's own CI. The check targets everyday regressions, where a
nearby test already covers the behaviour, and costs no model call.

**Static checks** (parse errors for Python/Go/JS, new undefined Python names) over all 599 benchmark PRs:
one finding, `reduce` used without an import in toolz, on a "clean" PR. The independent AI labelling had
already judged that comment a real bug. No false alarms.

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
