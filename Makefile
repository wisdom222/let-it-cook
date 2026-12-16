PY := .venv/bin/python
CLI := $(PY) -m letitcook.cli
RUNS ?= 8
SEED ?= 23
SPEECH_MODEL ?= sensevoice:small

.PHONY: help install app app-debug app-stable brain-only open brain doctor venv test test-python test-swift test-protocol check lint bench bench-memory bench-speech dmg dmg-check icon upstream-review

help:
	@printf '%s\n' 'make install       Build the Mac app and install its local Python environment' \
	  'make venv          Set up offline testing tools in .venv' \
	  'make check         Run lint, repository checks and both test suites' \
	  'make bench         Measure local recall and simulated speech tasks' \
	  'make bench-speech  Test an installed speech model with synthetic Mac voices' \
	  'make dmg           Bundle the runtime and test the mounted disk image' \
	  'make upstream-review   Fetch and compare Freefall main without merging'

install app:
	scripts/install.sh
app-debug:
	scripts/install.sh --debug
app-stable:
	LET_IT_COOK_LOCAL_SIGN=1 scripts/install.sh
brain-only:
	scripts/install.sh --brain
open:
	open "app/build/Let it Cook.app"
brain:
	$(CLI) serve
doctor:
	$(CLI) doctor

venv:
	scripts/install.sh --dev

test: test-python test-swift
test-python:
	@mkdir -p .scratch/test-home
	HOME="$(CURDIR)/.scratch/test-home" $(PY) -m pytest -p no:cacheprovider
test-swift:
	app/scripts/test.sh
test-protocol:
	$(PY) -m pytest -p no:cacheprovider tests/test_protocol_spec.py
	app/scripts/test.sh --filter ProtocolSpecTests
lint:
	.venv/bin/ruff check src scripts tests app/scripts
	.venv/bin/ruff format --check src scripts tests app/scripts
	$(PY) scripts/ci/gate.py pins
	$(PY) scripts/ci/gate.py conflicts
	$(PY) scripts/ci/gate.py leaks
check: lint test

bench: bench-memory
	$(PY) scripts/bench_speed.py --label cook --runs $(RUNS) --seed $(SEED)
bench-memory:
	@for set in base development followup dialogue conversation similar overlap; do $(PY) scripts/bench_recall.py --sample $$set || exit 1; done

bench-speech:
	$(PY) scripts/bench_speech.py $(SPEECH_MODEL)

dmg:
	scripts/build_dmg.sh --check
dmg-check:
	scripts/check_dmg.sh
icon:
	cat app/Sources/LetItCookCore/CookSymbol.swift app/scripts/make_icon.swift | swift -

upstream-review:
	scripts/review_upstream.sh
