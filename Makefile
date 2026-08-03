UV := uv
HOST_SYSTEM := $(shell uname -s)
ifeq ($(HOST_SYSTEM),Linux)
PROFILE ?= linux-local
else
PROFILE ?= macos-local
endif
UV_CACHE_DIR ?= .uv-cache
POPSHOT_NLTK_DATA ?= $(HOME)/.cache/popshot-realtime/nltk_data
NLTK_DATA ?= $(POPSHOT_NLTK_DATA)
export UV_CACHE_DIR
export NLTK_DATA
FOUNDATION_RUN := $(UV) run --package popshot-realtime --no-sync
AEC_NATIVE_DIR := packages/popshot-realtime/native
AEC_BUILD_DIR := .build/popshot-aec
AEC_LIBRARY := $(AEC_BUILD_DIR)/libpopshot_coreaudio_aec.dylib
AEC_DEPLOYMENT_TARGET ?= 14.0
AEC_ARCH ?= arm64

.PHONY: bootstrap sync client-sync runtime-sync lock lock-check format lint typecheck test-foundation test-upstream test-runtime test-realtime contract foundation doctor models-plan runtime-args serve smoke verify aec-build aec-native-test aec-verify step2-verify step3-verify

bootstrap:
	$(UV) python pin 3.11
	$(UV) sync --package popshot-realtime --group dev --locked

sync:
	$(UV) sync --package popshot-realtime --group dev --locked

client-sync:
	$(UV) sync --package popshot-realtime --extra client --group dev --locked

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

aec-build:
	mkdir -p $(AEC_BUILD_DIR)
	xcrun clang++ -std=c++17 -arch $(AEC_ARCH) -mmacosx-version-min=$(AEC_DEPLOYMENT_TARGET) \
		-fobjc-arc -fblocks -O2 -Wall -Wextra -Werror -dynamiclib \
		$(AEC_NATIVE_DIR)/popshot_coreaudio_aec.mm -I $(AEC_NATIVE_DIR) \
		-framework AVFAudio -framework AVFoundation -framework CoreAudio \
		-framework AudioToolbox -framework Foundation -o $(AEC_LIBRARY)

aec-native-test: aec-build
	$(FOUNDATION_RUN) python -m popshot_realtime.audio.native_verify

aec-verify: verify aec-native-test

step2-verify: verify test-runtime test-realtime doctor runtime-args

step3-verify: step2-verify aec-native-test
