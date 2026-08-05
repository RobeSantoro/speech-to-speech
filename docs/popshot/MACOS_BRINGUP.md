# Step 2: macOS local pipeline bring-up

This stage binds the pinned foundation to the selected local chain and stops before Popshot app integration:

```text
ws://127.0.0.1:8000/v1/realtime
  → Silero VAD v5 (pinned Torch Hub commit)
  → Parakeet TDT 0.6B v3 (pinned local MLX snapshot)
  → Ministral 3 8B (local Ollama Chat Completions)
  → Kokoro-82M (selected loopback Docker or local ONNX HTTP service)
```

## One-time preparation

The runtime install and model downloads are explicit. Neither `serve` nor tests fetch model data.

```bash
make runtime-sync
uv run --package popshot-realtime --no-sync popshot-realtime models-fetch silero
uv run --package popshot-realtime --no-sync popshot-realtime models-fetch parakeet
uv run --package popshot-realtime --no-sync popshot-realtime models-fetch nltk
make step2-verify
```

`runtime-args` resolves both caches offline and prints the exact upstream invocation without secrets. It fails if either immutable artifact is absent.

## Start and exercise

Terminal 1:

```bash
make serve
```

Terminal 2:

```bash
make smoke
```

The smoke command asks the existing Kokoro service to synthesize a short user prompt, sends that PCM through `/v1/realtime`, and requires VAD speech boundaries, a non-empty Parakeet transcription, an Ollama response, streamed Kokoro assistant audio, and a completed response. Pass `--output /path/to/output.pcm` directly to the CLI if a raw 24 kHz PCM16 artifact is useful for listening; generated audio remains ignored by Git.

The commands above retain the Docker-backed `macos-local` default. To select
the separately started ONNX service, use `PROFILE=macos-local-onnx` for doctor,
runtime-args, serve, and smoke. Preparation, identity checks, benchmarks, and
shutdown ownership are documented in [optional local Kokoro ONNX TTS](KOKORO_ONNX.md).

## Runtime behavior

- `serve` validates the Ollama digest and Kokoro HTTP availability, then validates either Docker image/privacy identity or the selected ONNX model/graph/provider identity before loading inference models.
- The pinned Parakeet Hugging Face snapshot is exposed through `~/.cache/popshot-realtime/models/parakeet`, a managed symlink that gives MLX Audio the architecture name absent from this conversion's `config.json`; model files are never copied or edited.
- `HF_HUB_OFFLINE=1` is set for runtime. The Silero repository must already exist under the configured Torch Hub cache.
- NLTK data acquisition is explicit; imports and startup never call `nltk.download`. NLTK and TorchInductor caches live under `~/.cache/popshot-realtime`, not the source tree.
- LLM and TTS API keys, if enabled locally, are placed in process environment variables rather than generated command arguments.
- The external Kokoro handler streams `audio/pcm`, converts statefully from 24 kHz mono PCM16 to 16 kHz, yields 512-sample chunks, and closes an interrupted HTTP stream promptly.
- The Realtime router converts the internal 16 kHz audio to the client's declared output rate; the smoke client declares 24 kHz.

## Step 2 acceptance

- `make step2-verify` passes.
- The Step 2 suite includes the upstream OpenAI SDK/WebSocket, Realtime service/router, Chat Completions, and session-lifecycle regressions with the explicit pinned NLTK cache.
- `make doctor` verifies exact live service identities and, for Docker profiles,
  the privacy opt-out.
- `make serve` reaches a ready `/v1/realtime` endpoint with no network model fetch.
- `make smoke` completes one synthetic spoken turn through all four stages and receives non-empty assistant audio.
- Server shutdown is graceful and does not restart, replace, or mutate Ollama or
  the selected Kokoro deployment.
- No file under `/Users/robesantoro/POP/popshot-app` is changed.

The Popshot-owned macOS interactive client now adds CoreAudio acoustic echo cancellation without beginning `popshot-app` integration. Build, diagnostics, fallback behavior, and the required live speakerphone acceptance procedure are documented in [macOS full-duplex AEC](AEC.md). The separate server-side Linux/CUDA profile is documented in [Linux x86_64/CUDA bring-up](LINUX_BRINGUP.md); Linux AEC, UI behavior, production authentication/TLS, deployment, load testing, and product telemetry remain later work.

## Verified checkpoint

Verified locally on 2026-07-31:

- `make step2-verify` passed its locked-resolution, lint, format, type, configuration, provenance, contract, service-identity, adapter, and runtime-artifact checks.
- 14 Popshot foundation tests, 3 Kokoro HTTP adapter tests, and 218 upstream Realtime/SDK/Chat Completions lifecycle tests passed.
- `make smoke` transcribed `Hello, introduce yourself briefly.`, received a one-sentence local Ministral response, streamed 228,864 bytes of Kokoro PCM across 35 Realtime events, and completed successfully.
- The test server then shut down gracefully. Ollama and the existing Kokoro container were verified but not restarted or modified.
- `/Users/robesantoro/POP/popshot-app` was not accessed or changed.
