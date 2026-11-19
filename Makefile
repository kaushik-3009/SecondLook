# Second Look - common tasks.
PY ?= python
RUNS ?= full no-verify no-context sonnet
SAMPLE ?=
JOBS ?= 3
SAMPLE_ARG = $(if $(SAMPLE),--sample $(SAMPLE),)

VERSION ?=


.PHONY: deploy-fly
.PHONY: release help install test bench bench-glm bench-replay bench-run bench-all oracle oracle-proxy mine dilute label dev web worker migrate docker

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  %-14s %s\n", $$1, $$2}'

install: ## install the package + dev deps
	$(PY) -m pip install -e '.[dev]'

test: ## run the test suite (needs a local Postgres; see tests/conftest.py)
	$(PY) -m pytest -q

bench: ## THE reproduction command: score every committed run from committed data (no network, no API key)
	$(PY) -m bench.score

bench-replay: ## re-execute committed runs end to end from the committed LLM cache (needs Docker, no API key)
	@for r in $(RUNS); do $(PY) -m bench.run --name x --replay-of $$r --jobs $(JOBS) || exit 1; done
	$(PY) -m bench.score

bench-run: ## run the main configuration against the API (ANTHROPIC_API_KEY): make bench-run SAMPLE=120
	$(PY) -m bench.run --name full $(SAMPLE_ARG) --jobs $(JOBS)

bench-all: ## main run + the three ablations, then score
	$(PY) -m bench.run --name full $(SAMPLE_ARG) --jobs $(JOBS)
	$(PY) -m bench.run --name no-verify --no-verify $(SAMPLE_ARG) --jobs $(JOBS)
	$(PY) -m bench.run --name no-context --no-context $(SAMPLE_ARG) --jobs $(JOBS)
	$(PY) -m bench.run --name sonnet --model claude-sonnet-5-5 $(SAMPLE_ARG) --jobs $(JOBS)
	$(PY) -m bench.run --name heuristic --reviewer heuristic
	$(PY) -m bench.score

oracle: ## run the fixes' own regression tests in the sandbox (validates benchmark + sandbox, no API key)
	$(PY) -m bench.oracle --jobs $(JOBS) $(SAMPLE_ARG)

# Behind an HTTPS-inspecting proxy, point CA_BUNDLE at its certificate bundle.
CA_BUNDLE ?=
oracle-proxy: ## oracle through this host's HTTP(S) proxy (dev only: dependency installs get host networking)
	SANDBOX_SETUP_NETWORK=host SANDBOX_FORWARD_PROXY=1 $(if $(CA_BUNDLE),SANDBOX_CA_BUNDLE=$(CA_BUNDLE)) \
	  $(PY) -m bench.oracle --jobs $(JOBS) $(SAMPLE_ARG)

GLM_MODEL ?= z-ai/glm-5.3-flash
# Providers that enforce JSON-schema output, ordered by measured cost per call (scripts/provider_probe.py).
GLM_CHAIN ?= wafer/us,tenstorrent/fp8,darkbloom/fp4,wafer/nvfp4,makora/fp4,novita/fp8,reka,streamlake/fp8,morph/fp8
# Hard per-process spend caps (USD) for `make bench-glm`; a resumed run only counts its own spend.
GLM_BUDGET ?= 0.60
NOVERIFY_BUDGET ?= 0.10
NOCTX_BUDGET ?= 0.22
NOCTX_SAMPLE ?= 100
GLM_ENV = OPENROUTER_PROVIDERS=$(GLM_CHAIN) OPENROUTER_RPM=20 SANDBOX_SETUP_TIMEOUT=$${SANDBOX_SETUP_TIMEOUT:-300}

bench-glm: ## GLM-5.3-Flash: main run + no-verify + no-context ablations, each under a hard $ cap
	$(GLM_ENV) OPENROUTER_BUDGET_USD=$(GLM_BUDGET) $(PY) -m bench.run --name glm --model $(GLM_MODEL) --jobs 4 --verify-parallelism 2 $(SAMPLE_ARG)
	$(GLM_ENV) OPENROUTER_BUDGET_USD=$(NOVERIFY_BUDGET) $(PY) -m bench.run --name glm-no-verify --no-verify --model $(GLM_MODEL) --jobs 4 $(SAMPLE_ARG)
	$(GLM_ENV) OPENROUTER_BUDGET_USD=$(NOCTX_BUDGET) $(PY) -m bench.run --name glm-no-context --no-context --model $(GLM_MODEL) --jobs 4 --verify-parallelism 2 --sample $(NOCTX_SAMPLE)
	$(PY) -m bench.score

mine: ## re-mine the benchmark from git history (bench/data/instances.jsonl)
	$(PY) bench/mine.py

dilute: ## build the diluted benchmark (bench/data/instances_diluted.jsonl)
	$(PY) -m bench.dilute

label: ## hand-label unmatched comments of the main run
	$(PY) -m bench.label --run full --n 40

dev: ## Postgres + web + worker via docker compose
	docker compose up --build

web: ## run the web service locally
	$(PY) -m secondlook.cli web

worker: ## run a worker locally
	$(PY) -m secondlook.cli worker

migrate:
	$(PY) -m secondlook.cli migrate

docker:
	docker build -t secondlook --build-arg GIT_SHA=$$(git rev-parse --short HEAD) .

deploy-fly: ## deploy to Fly.io in one command: make deploy-fly APP=my-second-look
	./deploy/fly-deploy.sh $(APP)

release: ## cut a release: make release VERSION=0.4.0 (bumps version, dates CHANGELOG, commits, tags)
	@test -n "$(VERSION)" || (echo "usage: make release VERSION=x.y.z" && exit 1)
	$(PY) scripts/release.py $(VERSION)
