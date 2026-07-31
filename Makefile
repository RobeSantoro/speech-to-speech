UV := uv
PROFILE ?= macos-local
UV_CACHE_DIR ?= .uv-cache
POPSHOT_NLTK_DATA ?= $(HOME)/.cache/popshot-realtime/nltk_data
NLTK_DATA ?= $(POPSHOT_NLTK_DATA)
export UV_CACHE_DIR
export NLTK_DATA
FOUNDATION_RUN := $(UV) run --package popshot-realtime --no-sync

.PHONY: bootstrap sync runtime-sync lock lock-check format lint typecheck test-foundation test-upstream test-runtime test-realtime contract foundation doctor models-plan runtime-args serve smoke verify step2-verify

bootstrap:
	$(UV) python pin 3.11
	$(UV) sync --package popshot-realtime --group dev --locked

sync:
	$(UV) sync --package popshot-realtime --group dev --locked

runtime-sync:
	$(UV) sync --all-packages --extra upstream --group dev --locked

lock:
	$(UV) lock

lock-check:
	$(UV) lock --check

format:
	$(FOUNDATION_RUN) ruff format packages/popshot-realtime/src packages/popshot-realtime/tests
	$(FOUNDATION_RUN) ruff check --fix packages/popshot-realtime/src packages/popshot-realtime/tests

lint:
	$(FOUNDATION_RUN) ruff check packages/popshot-realtime/src packages/popshot-realtime/tests
	$(FOUNDATION_RUN) ruff format --check packages/popshot-realtime/src packages/popshot-realtime/tests

typecheck:
	$(FOUNDATION_RUN) mypy packages/popshot-realtime/src

test-foundation:
	$(FOUNDATION_RUN) pytest packages/popshot-realtime/tests -q

test-upstream:
	$(MAKE) runtime-sync
	$(UV) run --no-sync pytest tests -q

test-runtime:
	$(UV) run --no-sync pytest tests/test_kokoro_http_handler.py -q

test-realtime:
	$(UV) run --no-sync pytest tests/openai_realtime tests/test_chat_completions_backend.py tests/test_websocket_session_lifecycle.py -q

contract:
	$(FOUNDATION_RUN) popshot-realtime --profile $(PROFILE) contract-check

foundation:
	$(FOUNDATION_RUN) popshot-realtime --profile $(PROFILE) foundation-check

doctor:
	$(FOUNDATION_RUN) popshot-realtime --profile $(PROFILE) doctor

models-plan:
	$(FOUNDATION_RUN) popshot-realtime --profile $(PROFILE) models-plan

runtime-args:
	$(FOUNDATION_RUN) popshot-realtime --profile $(PROFILE) runtime-args

serve:
	$(FOUNDATION_RUN) popshot-realtime --profile $(PROFILE) serve

smoke:
	$(FOUNDATION_RUN) popshot-realtime --profile $(PROFILE) smoke

verify: lock-check lint typecheck test-foundation contract foundation

step2-verify: verify test-runtime test-realtime doctor runtime-args
