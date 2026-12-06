# One command to run the whole thing:   make run            (or: make run DATA=path/to/folder)
DATA ?= data/samples
SETTLEMENT ?= 2026-12-07
UV ?= uv

# Fresh machine without uv: install a pinned copy into ./.tools (needs python3 with venv) and use that.
ifeq ($(shell command -v $(UV) 2>/dev/null),)
override UV := .tools/bin/uv
BOOTSTRAP := .tools/bin/uv
endif

.PHONY: run test bench bench-ql api ui lint sync clean docker

sync: $(BOOTSTRAP)
	$(UV) sync --frozen --group dev --extra api

run: $(BOOTSTRAP)
	$(UV) run --frozen --no-dev --extra api bondpx run --data $(DATA) --settlement $(SETTLEMENT)

test: sync
	$(UV) run --frozen pytest

bench: sync
	$(UV) run --frozen bondpx bench --n 100000 --ticks 2000000 --out bench/results.json

bench-ql: sync
	$(UV) run --frozen bondpx bench-ql --n 10000 --runs 3 --out bench/ql_comparison.json

api ui: sync
	@echo "UI + API on http://127.0.0.1:8000  (Ctrl+C to stop)"
	$(UV) run --frozen bondpx serve

lint: sync
	$(UV) run --frozen ruff check src tests

docker:
	docker build -t bondpx . && docker run --rm bondpx

clean:
	rm -rf out .tools .pytest_cache .hypothesis .ruff_cache .coverage

.tools/bin/uv:
	python3 -m venv .tools
	.tools/bin/pip install --quiet uv==0.13.8
