# Repository Instructions

- Never include `codex` in branch names or pull request titles.
- Keep release pull requests focused on version metadata and release documentation.
- Do not commit local build artifacts such as `dist/`, `build/`, or generated wheel/sdist files.
- Treat `src/speech_to_speech/` as the controlled Hugging Face upstream surface. Keep local patches there minimal and list every one in `PATCHES.md`.
- Put Popshot-owned code in `packages/popshot-realtime/`; do not add product-specific behavior to upstream modules unless the wrapper boundary cannot express it.
- The supported local foundation profile is `config/profiles/macos-local.toml`. Do not silently download models during normal startup.
- Do not modify PopShot app checkouts (`RobeSantoro/popshot-app`) from this repository.

## Foundation checks

Run `make verify` before committing foundation changes. Use `make doctor` to check the already-running local Ollama and Kokoro services without starting or replacing either service.

## Publishing

Do not publish the upstream `speech-to-speech` distribution from this fork. `.github/workflows/publish.yml` is retained for upstream-delta visibility but its publish job is disabled and tags do not trigger it. A future Popshot distribution workflow requires an explicit packaging and release decision.
