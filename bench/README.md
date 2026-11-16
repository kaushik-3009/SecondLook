# bench/

| Path | What |
|---|---|
| `data/instances.jsonl` | 324 "plain" PRs (216 bug = reverted real fixes, 108 clean) from 27 repos |
| `data/instances_diluted.jsonl` | 275 PRs where each bug is mixed with an unrelated real change (default dataset) |
| `data/manifest.json` | provenance: repo HEADs, filters, counts |
| `mine.py`, `dilute.py` | build the datasets from git history ([README_MINING.md](README_MINING.md)) |
| `run.py` | run a reviewer configuration → `runs/<name>/predictions.jsonl` (resumable, `--replay` from cache) |
| `score.py` | metrics + bootstrap CIs + paired ablations → `results/` (`REPORT.md`, `summary.json`) |
| `label.py` | hand-label unmatched comments → `labels/labels.jsonl` |
| `oracle.py` | run each fix's own regression test in the sandbox → `results/oracle.json` |
| `cache/` | content-addressed LLM responses (commit it to make runs replayable) |

Reproduce committed results: `make bench`. Method and metric definitions: [`docs/EVALUATION.md`](../docs/EVALUATION.md).
