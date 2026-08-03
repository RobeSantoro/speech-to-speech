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

## Platform boundary

The Linux profile changes no macOS runtime argument or model identity. Apple Silicon continues to use MLX/MPS and its managed architecture-named Parakeet symlink. CoreAudio VoiceProcessingIO AEC remains macOS-only; Linux clients currently use the existing non-AEC sounddevice path.
