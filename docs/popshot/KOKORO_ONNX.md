# Optional local Kokoro ONNX TTS

## Architecture and selection

Popshot keeps its existing generic Kokoro HTTP handler and supplies a separate,
externally managed service from `/Users/robesantoro/POP/kokoro-server`. The
service implements the same OpenAI-compatible 24 kHz PCM contract as the
Docker-backed service. This avoids another patch under the controlled
`src/speech_to_speech/` surface, preserves the handler's 24→16 kHz conversion
and barge-in checks, and avoids loading one ONNX session per pipeline.

Selection is explicit and never based on service discovery:

| Profile | Endpoint | Deployment check |
|---|---|---|
| `macos-local` | `http://127.0.0.1:8880/v1` | Docker image ID and usage-count opt-out |
| `linux-local` | `http://127.0.0.1:8880/v1` | Linux Docker image ID and usage-count opt-out |
| `macos-local-onnx` | `http://127.0.0.1:8881/v1` | local model revision, root, graph SHA-256, provider, sample rate, context and voice |

The exact ONNX selection command is:

```bash
PROFILE=macos-local-onnx make serve
```

The Docker-backed macOS command remains:

```bash
PROFILE=macos-local make serve
```

## One-time preparation

The current profile requires the already-present checkout at
`/Users/robesantoro/POP/Kokoro-82M-v1.0-ONNX`, revision
`1939ad2a8e416c0acfeecc08a694d14ef25f2231`. Normal startup never downloads or
copies its graphs or voice files.

Prepare the standalone service:

```bash
cd /Users/robesantoro/POP/kokoro-server
uv sync --group dev --locked
make verify
```

On another machine, model acquisition must be a visible manual preparation
step: clone `https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX`, check
out the locked revision, run the required Git LFS fetch explicitly, and update
`model_root`. The server has no download fallback and exits nonzero for missing
or checksum-mismatched artifacts.

## Start, verify, and run Popshot

Terminal 1 owns only the ONNX service:

```bash
cd /Users/robesantoro/POP/kokoro-server
make serve
```

Terminal 2 verifies exact identities before starting the Realtime server:

```bash
cd /Users/robesantoro/POP/speech-to-speech
PROFILE=macos-local-onnx make models-plan
PROFILE=macos-local-onnx make doctor
PROFILE=macos-local-onnx make runtime-args
PROFILE=macos-local-onnx make serve
```

Terminal 3 can exercise the complete running stack:

```bash
cd /Users/robesantoro/POP/speech-to-speech
PROFILE=macos-local-onnx make smoke
```

Ctrl-C shuts down the process in its own terminal. Neither service starts,
replaces, restarts, or kills the other. Docker may remain stopped while the ONNX
profile is selected; ONNX doctor never invokes `docker inspect`.

## Model, language, graph, and provider

The service exposes only these validated English IDs:

```text
af_heart af_alloy af_aoede af_bella af_jessica af_kore af_nicole
af_nova af_river af_sarah af_sky am_adam am_echo am_eric am_fenrir
am_liam am_michael am_onyx am_puck am_santa bf_alice bf_emma
bf_isabella bf_lily bm_daniel bm_fable bm_george bm_lewis
```

`a*` voices use the American English eSpeak path and `b*` voices use British
English. Multilingual voice files are not exposed because this model card and
phonemizer path were validated only for English.

Graph selection accepts only fixed basenames from the checked-out `onnx/`
directory. The measured Apple Silicon default is `model.onnx` (FP32) with
`CPUExecutionProvider`. `model_quantized.onnx` remains selectable but was slower
in native tests. `coreml` is experimental, fails closed when unavailable, and
means only ONNX Runtime's CoreML Execution Provider—not WebGPU, MLX, or a claim
that work ran on the Apple Neural Engine.

Although the graph context is 512 tokens including two boundary pads, the
individual voice style tables have indices 0–509. The server therefore caps a
raw phoneme chunk at 509 tokens and uses a smaller 180-token operational default
for cancellation latency. Sentence/phrase and word splitting is token-aware;
synthesis and audio are processed one bounded chunk at a time.

## Cancellation and capacity

The existing speech-to-speech handler closes a stale HTTP stream and stops
emitting playback audio during barge-in. The service then sets the active ONNX
`RunOptions.terminate` flag and schedules no later text chunks. An inference may
consume work until the disconnect is observed, so phrases are bounded. The
service accepts one synthesis request with no waiting queue and returns `429`
when busy; request text, inference chunks, and per-chunk PCM memory all have
fixed limits.

## Benchmark and instrumentation

With the service running:

```bash
cd /Users/robesantoro/POP/kokoro-server
make benchmark
```

For a deliberate graph comparison, stop the running service with Ctrl-C, start
the alternate graph, and run `make benchmark` from another terminal:

```bash
make serve GRAPH=model_quantized.onnx PROVIDER=cpu
```

`/health`, the benchmark JSON, and service logs expose model load time,
synthesis time, first-audio time, audio duration, and realtime factor. On the
local Apple M3 Pro on 2026-08-05, a 100-token fixed prompt produced 6.50 seconds
of 24 kHz PCM16 audio:

| Graph / provider | Load | Synthesis (3 runs) | RTF |
|---|---:|---:|---:|
| FP32 / CPU | 1.82 s | 0.96–1.02 s | 0.147–0.156 |
| Q8 / CPU | 2.17 s | 2.85–3.09 s | 0.439–0.476 |

These are native server measurements, not browser results. Physical listening
and a live speakerphone barge-in pass remain manual acceptance checks whenever
the graph, phonemizer, ONNX Runtime, OS, or hardware changes.
