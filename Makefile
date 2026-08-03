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
WEBRTC_APM_VERSION := 2.1
WEBRTC_APM_SHA256 := ae9302824b2038d394f10213cab05312c564a038434269f11dbf68f511f9f9fe
WEBRTC_APM_URL := https://gstreamer.freedesktop.org/data/src/mirror/webrtc-audio-processing/webrtc-audio-processing-$(WEBRTC_APM_VERSION).tar.xz
WEBRTC_ABSL_VERSION := 20240722.0
WEBRTC_ABSL_SHA256 := f50e5ac311a81382da7fa75b97310e4b9006474f9560ac46f54a9967f07d4ae3
WEBRTC_ABSL_URL := https://github.com/abseil/abseil-cpp/releases/download/$(WEBRTC_ABSL_VERSION)/abseil-cpp-$(WEBRTC_ABSL_VERSION).tar.gz
WEBRTC_ABSL_PATCH := abseil-cpp_20240722.0-3_patch.zip
WEBRTC_ABSL_PATCH_SHA256 := 12dd8df1488a314c53e3751abd2750cf233b830651d168b6a9f15e7d0cf71f7b
WEBRTC_ABSL_PATCH_URL := https://wrapdb.mesonbuild.com/v2/abseil-cpp_20240722.0-3/get_patch
AEC_LINUX_SOURCE_DIR := .build/popshot-webrtc-aec-source
AEC_LINUX_BUILD_DIR := .build/popshot-webrtc-aec
AEC_LINUX_DOWNLOAD_DIR := .build/aec-downloads
AEC_LINUX_APM_ARCHIVE := $(AEC_LINUX_DOWNLOAD_DIR)/webrtc-audio-processing-$(WEBRTC_APM_VERSION).tar.xz
AEC_LINUX_ABSL_ARCHIVE := $(AEC_LINUX_DOWNLOAD_DIR)/abseil-cpp-$(WEBRTC_ABSL_VERSION).tar.gz
AEC_LINUX_ABSL_PATCH := $(AEC_LINUX_DOWNLOAD_DIR)/$(WEBRTC_ABSL_PATCH)
AEC_LINUX_PACKAGECACHE := $(AEC_LINUX_SOURCE_DIR)/subprojects/webrtc-audio-processing/subprojects/packagecache
AEC_LINUX_ROOT_PACKAGECACHE := $(AEC_LINUX_SOURCE_DIR)/subprojects/packagecache
AEC_LINUX_MESON := $(UV) run --package popshot-realtime --group aec-linux --no-sync meson

.PHONY: bootstrap sync client-sync runtime-sync lock lock-check format lint typecheck test-foundation test-upstream test-runtime test-realtime contract foundation doctor models-plan runtime-args serve smoke verify aec-build aec-native-test aec-verify aec-linux-sync aec-linux-prepare aec-linux-build aec-linux-unit-test aec-linux-native-test aec-linux-verify step2-verify step3-verify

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

aec-linux-sync:
	$(UV) sync --package popshot-realtime --extra client --group dev --group aec-linux --locked --inexact

aec-linux-prepare: aec-linux-sync
	mkdir -p $(AEC_LINUX_DOWNLOAD_DIR) $(AEC_LINUX_SOURCE_DIR)/subprojects
	test -f $(AEC_LINUX_APM_ARCHIVE) || curl -fsS -L $(WEBRTC_APM_URL) -o $(AEC_LINUX_APM_ARCHIVE)
	@echo "$(WEBRTC_APM_SHA256)  $(AEC_LINUX_APM_ARCHIVE)" | sha256sum -c -
	test -f $(AEC_LINUX_ABSL_ARCHIVE) || curl -fsS -L $(WEBRTC_ABSL_URL) -o $(AEC_LINUX_ABSL_ARCHIVE)
	@echo "$(WEBRTC_ABSL_SHA256)  $(AEC_LINUX_ABSL_ARCHIVE)" | sha256sum -c -
	test -f $(AEC_LINUX_ABSL_PATCH) || curl -fsS -L $(WEBRTC_ABSL_PATCH_URL) -o $(AEC_LINUX_ABSL_PATCH)
	@echo "$(WEBRTC_ABSL_PATCH_SHA256)  $(AEC_LINUX_ABSL_PATCH)" | sha256sum -c -
	mkdir -p $(AEC_LINUX_SOURCE_DIR)/subprojects/webrtc-audio-processing
	tar -xJf $(AEC_LINUX_APM_ARCHIVE) --strip-components=1 -C $(AEC_LINUX_SOURCE_DIR)/subprojects/webrtc-audio-processing
	mkdir -p $(AEC_LINUX_PACKAGECACHE) $(AEC_LINUX_ROOT_PACKAGECACHE)
	cp $(AEC_LINUX_ABSL_ARCHIVE) $(AEC_LINUX_PACKAGECACHE)/
	cp $(AEC_LINUX_ABSL_PATCH) $(AEC_LINUX_PACKAGECACHE)/
	cp $(AEC_LINUX_ABSL_ARCHIVE) $(AEC_LINUX_ROOT_PACKAGECACHE)/
	cp $(AEC_LINUX_ABSL_PATCH) $(AEC_LINUX_ROOT_PACKAGECACHE)/
	cp -p $(AEC_NATIVE_DIR)/webrtc_bridge.meson.build $(AEC_LINUX_SOURCE_DIR)/meson.build
	cp -p $(AEC_NATIVE_DIR)/popshot_webrtc_aec.cc $(AEC_NATIVE_DIR)/popshot_webrtc_aec.h $(AEC_LINUX_SOURCE_DIR)/

aec-linux-build: aec-linux-prepare
	@if test -f $(AEC_LINUX_BUILD_DIR)/build.ninja; then \
		$(AEC_LINUX_MESON) setup $(AEC_LINUX_BUILD_DIR) $(AEC_LINUX_SOURCE_DIR) --reconfigure --wrap-mode=nodownload; \
	else \
		$(AEC_LINUX_MESON) setup $(AEC_LINUX_BUILD_DIR) $(AEC_LINUX_SOURCE_DIR) --wrap-mode=nodownload; \
	fi
	$(AEC_LINUX_MESON) compile -C $(AEC_LINUX_BUILD_DIR)

aec-linux-unit-test:
	$(FOUNDATION_RUN) pytest packages/popshot-realtime/tests/test_webrtc_audio.py -q

aec-linux-native-test: aec-linux-build
	$(FOUNDATION_RUN) python -m popshot_realtime.audio.webrtc_native_verify
	$(FOUNDATION_RUN) pytest packages/popshot-realtime/tests/test_webrtc_native_quality.py -q

aec-linux-verify: verify aec-linux-unit-test aec-linux-native-test

step2-verify: verify test-runtime test-realtime doctor runtime-args

step3-verify: step2-verify aec-native-test
