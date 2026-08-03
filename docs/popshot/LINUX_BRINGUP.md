# Linux x86_64/CUDA local pipeline bring-up

The `linux-local` profile preserves the same loopback Realtime service contract as macOS while replacing only the platform-specific STT and Kokoro identities:

```text
ws://127.0.0.1:8000/v1/realtime
  → Silero VAD v5 (pinned Torch Hub commit)
  → NVIDIA Parakeet TDT 0.6B v3 (pinned .nemo checkpoint, nano-parakeet, CUDA)
  → Ministral 3 8B (local Ollama Chat Completions)
  → Kokoro-82M (existing loopback Linux CUDA Docker service)
```

## Prerequisites

- Linux x86_64 with an NVIDIA GPU visible to `nvidia-smi` and PyTorch CUDA.
- Python 3.11 managed by uv 0.9.16 through 0.10.x.
- Ollama on `127.0.0.1:11434` with the pinned `ministral-3:8b` digest.
- Container `kokoro` on `127.0.0.1:8880`, using the pinned `hwdsl2/kokoro-server:cuda` image and `KOKORO_DISABLE_USAGE_COUNTS=1`.

The repository checks these services but never starts, replaces, pulls, or restarts them. CUDA absence is fatal; the Linux profile never silently falls back to CPU.

## One-time preparation

The runtime installation and model acquisition are explicit. Normal startup remains offline and never downloads a model.

```bash
make runtime-sync
make models-plan

uv run --package popshot-realtime --no-sync popshot-realtime --profile linux-local models-fetch silero
uv run --package popshot-realtime --no-sync popshot-realtime --profile linux-local models-fetch parakeet
uv run --package popshot-realtime --no-sync popshot-realtime --profile linux-local models-fetch nltk
```

The Parakeet fetch downloads only `parakeet-tdt-0.6b-v3.nemo` from the full pinned Hugging Face revision. At runtime, the Popshot wrapper redirects nano-parakeet's internal Hub lookup to that exact local file while `HF_HUB_OFFLINE=1` is set.

## Verify and serve

On Linux, Make selects `linux-local` automatically. Supplying `PROFILE=linux-local` explicitly is equivalent.

```bash
make verify
make doctor
make runtime-args
make serve
```

In another terminal:

```bash
make smoke
```

`doctor` requires the exact Ollama digest, Kokoro HTTP model advertisement, Docker image ID, and usage-count opt-out. `runtime-args` additionally requires the pinned Parakeet, Silero, and NLTK artifacts to already be present.

## Current totem audio client

Linux uses the repository-local WebRTC APM/AEC3 backend. Device indices are
assigned by PortAudio and can change after rebooting or reconnecting USB
devices, so confirm them before relying on the saved commands:

```bash
uv run --package popshot-realtime --no-sync popshot-listen-realtime \
  --aec-backend webrtc --list-audio-devices
```

On the current totem, the Samson Go Mic is input device `7` and the default
speaker route is output device `20`. Verify that duplex graph without
connecting to the Realtime server:

```bash
uv run --package popshot-realtime --no-sync popshot-listen-realtime \
  --aec-backend webrtc \
  --input-device 7 \
  --output-device 20 \
  --chunk-size 160 \
  --aec-doctor
```

With the backend already serving on loopback, run the client with a more
sensitive Silero speech-confidence threshold so visitors can speak normally:

```bash
uv run --package popshot-realtime --no-sync python \
  scripts/listen_and_play_realtime.py \
  --host 127.0.0.1 \
  --port 8000 \
  --aec-backend webrtc \
  --input-device 7 \
  --output-device 20 \
  --chunk-size 160 \
  --vad-threshold 0.45 \
  --max-playback-buffer-ms 60000
```

If the speaker or headphones are connected to the Samson output jack, use
`--output-device 7`. Lower VAD thresholds are more sensitive; test `0.50`,
`0.45`, and then `0.40` at the intended visitor distance rather than lowering
it until ambient sound causes false turns. See [AEC.md](AEC.md) for build,
diagnostic, fallback, and physical-acceptance details.

## Platform boundary

The Linux profile changes no macOS runtime argument or model identity. Apple
Silicon continues to use MLX/MPS, its managed architecture-named Parakeet
symlink, and CoreAudio VoiceProcessingIO AEC. Linux x86_64 uses WebRTC APM/AEC3
over the sounddevice/PortAudio graph; it never silently falls back to the
non-AEC backend.
