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

Reproduce committed results: `make bench`. Method and results: the [benchmarks page](https://second-look-gamma.vercel.app/benchmarks).

## Source code in the datasets

`data/*.jsonl` contains diffs, commit messages and author metadata taken from the public history of these
open-source projects, used here for evaluation. Each project's code remains under its own license; see
that project's repository.

BurntSushi/toml · Delgan/loguru · Masterminds/semver · chalk/chalk · date-fns/date-fns · dateutil/dateutil ·
expressjs/express · gin-gonic/gin · go-chi/chi · gorilla/mux · jd/tenacity · jshttp/cookie · lodash/lodash ·
marshmallow-code/marshmallow · mde/ejs · more-itertools/more-itertools · pallets/click · pallets/werkzeug ·
python-attrs/attrs · pytoolz/toolz · sindresorhus/ky · spf13/cobra · spf13/pflag · stretchr/testify ·
urfave/cli · validatorjs/validator.js · yargs/yargs

The repositories are fetched from GitHub when a benchmark runs; only the PR-sized excerpts above are committed.

## Why `cache/` is committed

`cache/` (about 2,000 files, 9 MB) holds every model response the published runs used, keyed by request
content. With it, `make bench` recomputes every number on the website offline, at no cost, and CI checks that
the committed results still reproduce.
