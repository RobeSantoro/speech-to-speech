# Code ownership boundary

This repository is a controlled fork of Hugging Face `speech-to-speech`, not a vendor drop and not a wrapper around a separately cloned mutable checkout.

| Path | Owner | Rule |
|---|---|---|
| `src/speech_to_speech/` | Hugging Face upstream, with reviewed Popshot patches | Keep patches minimal; record each in `PATCHES.md`. |
| `tests/` | Hugging Face upstream | Preserve as the upstream regression suite. |
| `packages/popshot-realtime/` | Popshot | Configuration policy, provenance checks, local-service probes, and future adapters. |
| `config/`, `models/`, `contracts/` | Popshot | Declarative profiles, immutable artifact identities, and public protocol fixtures. |
| `docs/popshot/`, `Makefile`, `.github/workflows/foundation.yml` | Popshot | Operations, upgrade policy, and foundation gates. |

The Git remote named `upstream` must remain the Hugging Face repository. The Popshot repository should be added later as `origin`; no URL is invented here. Although the checkout directory retains the legacy name `insanely-fast-whisper`, new packages, documentation, and the eventual remote use `popshot-realtime`.

Do not copy upstream source under another directory. Do not put Popshot application code here, and do not modify `/Users/robesantoro/POP/popshot-app` during foundation or pipeline bring-up.
