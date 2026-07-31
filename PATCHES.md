# Local patch inventory

Baseline: `huggingface/speech-to-speech` `v0.2.11`, commit `5ac2730e88a111229c5b56b94b515a1bd4d30c65`.

1. `src/speech_to_speech/VAD/vad_handler.py` resolves the Silero Torch Hub repository to commit `6478567951ae5c9979ad7b234185b5515f4be7a1` instead of the mutable default branch.
2. Root `pyproject.toml` fixes Python to 3.11, fixes uv to 0.9.16, limits lock resolution to macOS arm64 and Linux x86_64, and declares the Popshot workspace package.
3. Root base dependencies no longer install Qwen3-TTS, MLX-LM, or the in-process Kokoro phonemizer stack. Popshot uses Ollama and the existing external Kokoro service; the upstream handlers remain in source and optional extras remain upstream-owned.
4. Repository policy, ignored local artifacts, foundation CI, and the README notice are Popshot maintenance changes rather than runtime patches.
5. Upstream publishing is disabled, and the heavyweight upstream regression workflow is manual. Only the lightweight Popshot foundation workflow runs automatically at this stage.
6. `KokoroTTSHandler` and its argument dataclass support an explicit OpenAI-compatible HTTP backend. The original in-process MLX/native backends remain unchanged when no base URL is supplied. The HTTP path converts streamed 24 kHz PCM16 to the upstream pipeline's 16 kHz PCM16 contract and honors cancellation.
7. Pipeline import/startup no longer downloads NLTK data, and TorchInductor no longer defaults to a cache inside `src/`. The Popshot preparation command owns explicit NLTK acquisition and external cache locations.
8. The Popshot launcher exposes the immutable Parakeet snapshot through a managed `parakeet` symlink because MLX Audio infers an otherwise-missing architecture field from the local directory name. No model files are copied or modified.
9. The Realtime response state tracks `response.created` emission separately from response-ID allocation. This preserves the protocol event when assistant transcript metadata arrives before the first audio chunk; focused regression tests cover implicit and explicit response paths.
10. Realtime WebSocket connections inherit the configured `init_chat_prompt` when their per-connection `RuntimeConfig` is created. This affects `src/speech_to_speech/s2s_pipeline.py` and `src/speech_to_speech/api/openai_realtime/service.py`; `tests/openai_realtime/test_realtime_service.py` verifies that every registered session receives the initial instructions. Drop this patch on upgrade only after upstream propagates initial LLM instructions into realtime connection state.
11. `LMOutputProcessor` removes every `*` character from model text before emitting client transcript events or forwarding text to TTS. This affects `src/speech_to_speech/LLM/lm_output_processor.py`; `tests/test_lm_output_processor.py` covers mixed markdown-like text and asterisk-only chunks. Retain this Popshot output policy across upstream upgrades unless an equivalent configurable sanitizer is available.

Do not add a patch without documenting its purpose, affected files, test coverage, and whether it can be dropped at the next upstream upgrade.
