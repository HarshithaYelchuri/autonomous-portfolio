# Yubi Campus Challenge - Problem 5
#
# `docker run` is the authoritative one-command path because it is the one that is
# guaranteed reproducible on the evaluator's machine. This Makefile is a
# convenience wrapper for local iteration; it is intentionally a thin shell over
# the same two entry points.
#
# NOTE: recipe lines below MUST start with a real tab, not spaces.

IMAGE      ?= yubi-challenge-p5
PY         ?= python
VENV       ?= .venv311
TICKS      ?= 504
ACCOUNTS   ?= 50
SEED       ?= 20261206
OUT        ?= out

.PHONY: help run bench test test-docker docker-build docker-run gen-book validate clean freeze

help:
	@echo "make run          run the full simulation locally and assert invariants"
	@echo "make bench        emit bench/results.json and bench/report.md"
	@echo "make test         run the invariant + property suite"
	@echo "make docker-build build the runtime image"
	@echo "make docker-run   THE GRADED ONE-COMMAND PATH - no key, no network"
	@echo "make test-docker  run the suite inside the container"
	@echo "make gen-book     regenerate the 50-account client book"
	@echo "make validate     load and check config only"
	@echo "make clean        remove build and output artefacts"
	@echo "make freeze       re-resolve and rewrite requirements.lock"

run:
	$(PY) -m apm.cli --data-dir data --ticks $(TICKS) --accounts $(ACCOUNTS) --seed $(SEED) run

bench:
	$(PY) -m apm.cli --data-dir data --ticks $(TICKS) --accounts $(ACCOUNTS) --seed $(SEED) bench

test:
	$(PY) -m pytest -q

validate:
	$(PY) -m apm.cli --data-dir data validate

gen-book:
	$(PY) scripts/gen_client_book.py --accounts $(ACCOUNTS) --seed 5050

docker-build:
	docker build --target runtime -t $(IMAGE) .

docker-run:
	docker run --rm $(IMAGE) run

docker-bench:
	docker build --target runtime -t $(IMAGE) .
	docker run --rm $(IMAGE) bench

test-docker:
	docker build --target test -t $(IMAGE)-test .
	docker run --rm $(IMAGE)-test

clean:
	rm -rf $(OUT) bench/results.json bench/report.md
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
	rm -rf .pytest_cache .ruff_cache

# Re-resolve the lock file. Run this deliberately, review the diff, never as a
# side effect of a build.
freeze:
	$(PY) -m pip install --upgrade -r requirements-dev.txt
	$(PY) -m pip freeze > requirements.lock
	@echo "requirements.lock rewritten - review the diff before committing"
