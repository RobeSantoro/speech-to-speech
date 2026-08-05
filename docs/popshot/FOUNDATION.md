# Popshot Realtime foundation

## Outcome

This stage establishes a reproducible controlled fork for the future local realtime voice service:

```text
OpenAI Realtime WebSocket /v1/realtime
                  │
Silero VAD v5 → Parakeet TDT/MLX → local Ollama/Ministral 3 8B → selected Kokoro-82M HTTP API
```

Step 1 deliberately stops before instantiating that chain. Step 2 is now implemented and documented separately in `docs/popshot/MACOS_BRINGUP.md`; this document remains the foundation decision record.

## Repository decision

Use a **controlled fork with a thin Popshot-owned package**.

- A wrapper around a separately installed upstream release would preserve less source control: upstream currently contains the Realtime server and handler seams that may need small fixes, and several model loads use identifiers that are mutable unless patched.
- Vendoring a source snapshot would obscure ancestry and make upgrades manual file-copy exercises.
- The controlled fork keeps Git ancestry, tags, and the upstream test suite. `packages/popshot-realtime/` supplies the policy boundary so product behavior does not spread through upstream code.

The fork boundary is documented in `OWNERSHIP.md`; divergences from upstream are enumerated in `PATCHES.md`. The Hugging Face remote is `upstream`. A product `origin` is intentionally not configured until its real URL is supplied.

## Reproducibility policy

Reproducibility has four independent layers:

1. Source: `UPSTREAM.lock.toml` records both the annotated tag object and dereferenced commit.
2. Python: Python 3.11, uv 0.9.16 through 0.10.x (with CI pinned to 0.9.16), direct constraints in both `pyproject.toml` files, and committed `uv.lock` resolve macOS arm64 and Linux x86_64 markers.
3. Models: `models/models.lock.toml` uses full Git/Hugging Face revisions and service content/image digests. Human-readable names and tags are never considered identity.
4. Protocol: checked-in JSON fixtures define the minimum OpenAI Realtime subset currently promised at `/v1/realtime`.

Normal startup must not download or upgrade anything. Model acquisition is an explicit preparation operation. Ollama, Docker, and the optional ONNX service remain externally managed and are verified, not pulled, launched, or restarted, by this repository.

## Developer entry points

Shared prerequisites are Python 3.11, uv 0.9.16 through 0.10.x, and Ollama listening on loopback with the pinned `ministral-3:8b`. Apple Silicon defaults to the existing pinned `kokoro` container on port 8880 with `macos-local`, or explicitly selects the separately managed ONNX service on port 8881 with `macos-local-onnx`. Linux x86_64 with NVIDIA CUDA uses `linux-local`. CI uses uv 0.9.16 as the canonical lock-validation version. Follow the platform bring-up guide before live serving.

```bash
make lock-check      # prove pyproject inputs and uv.lock agree
make sync            # install only foundation tooling and dev dependencies
make verify          # lint, typecheck, unit tests, contract and provenance checks
make models-plan     # print every cache target and immutable identity; no download
make doctor          # live read-only checks against Ollama and the selected Kokoro deployment
```

Explicit model acquisition, when desired:

```bash
uv run popshot-realtime --profile macos-local models-fetch parakeet
uv run popshot-realtime --profile macos-local models-fetch silero
uv run popshot-realtime --profile macos-local models-fetch nltk
```

Installing and testing the entire controlled upstream surface is intentionally separate because it is large:

```bash
make test-upstream
```

## Acceptance criteria

Step 1 is complete when:

- the checkout has Git ancestry from the pinned upstream commit and the `upstream` remote;
- the Popshot-owned package is structurally separate from upstream source;
- the uv lock is current for the declared platforms and the foundation sync succeeds from it;
- configuration loads deterministically, rejects unknown `POPSHOT_*` variables, redacts secrets, and blocks accidental non-loopback exposure;
- model and service identities validate as immutable pins;
- the Realtime event fixtures validate and point to `/v1/realtime`;
- unit tests, lint, type checking, CI definition, and live local-service diagnostics pass;
- ownership, upstream upgrades, configuration, licenses, security, risks, and non-goals are documented.

## Risks and revalidation gates

- Upstream moves quickly. Revalidate CLI arguments, event behavior, handler construction, and dependency compatibility at every upstream upgrade.
- This conversion's `config.json` lacks the architecture field expected by `mlx-audio`; Step 2 uses a managed, architecture-named symlink to the immutable snapshot and tests it during live startup.
- The Kokoro image is locally tagged and has no registry RepoDigest. Its immutable identity is the local image ID; rebuilding requires a new inventory entry and license check.
- The current Docker source can perform anonymous aggregate usage counting. The existing container was verified with `KOKORO_DISABLE_USAGE_COUNTS=1`; `make doctor` treats loss of that setting as failure.
- Ollama tags are mutable. The doctor compares the installed manifest digest, while requests still use the human-readable model tag expected by Ollama.
- The contract fixtures cover the supported subset, not complete behavioral conformance with every OpenAI Realtime event or SDK release.
- Upstream PyPI publishing is disabled in this fork. The full upstream regression workflow is manual until the runtime layer is intentionally installed; the foundation workflow is the automatic gate.
- Linux uses nano-parakeet against a separately pinned NVIDIA checkpoint and CUDA Kokoro image. Revalidate PyTorch/CUDA/GPU compatibility and both live service identities on every image or dependency upgrade.

## Explicit non-goals

- No end-to-end server launch, model warm-up, latency benchmark, audio-quality tuning, or barge-in validation.
- No Kokoro TTS handler implementation and no detailed macOS pipeline wiring.
- No Linux CPU fallback or Linux acoustic echo-cancellation implementation.
- No model download as part of `sync`, tests, imports, or service startup.
- No Docker image pull/build/restart and no Ollama model pull/replacement.
- No changes to Popshot client integration, authentication, deployment, or production networking.
