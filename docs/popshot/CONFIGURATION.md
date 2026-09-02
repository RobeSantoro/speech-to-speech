# Configuration and secrets

`config/profiles/base.toml` contains shared settings. `config/profiles/macos-local.toml` and `config/profiles/linux-local.toml` select the existing Docker-backed service; `config/profiles/macos-local-onnx.toml` selects the separately managed local ONNX service. Merge precedence is:

```text
base.toml < selected profile < allowlisted environment variables
```

The direct CLI default is `macos-local`; select another profile with `--profile` or `POPSHOT_PROFILE`. Make targets select `linux-local` on Linux and `macos-local` elsewhere unless `PROFILE` is supplied explicitly. Unknown `POPSHOT_*` names are fatal so misspelled settings cannot silently fall back.

| Variable | Purpose | Secret |
|---|---|---|
| `POPSHOT_PROFILE` | Profile name | No |
| `POPSHOT_BIND_HOST`, `POPSHOT_PORT`, `POPSHOT_LOG_LEVEL` | Public service listener | No |
| `POPSHOT_VAD_MIN_SPEECH_MS` | Active speech required to confirm a turn or barge-in | No |
| `POPSHOT_OLLAMA_BASE_URL`, `POPSHOT_OLLAMA_MODEL` | Local LLM endpoint and tag | No |
| `POPSHOT_KOKORO_BASE_URL`, `POPSHOT_KOKORO_VOICE` | Existing TTS service | No |
| `POPSHOT_LLM_API_KEY`, `POPSHOT_TTS_API_KEY` | Optional Bearer tokens if local services enable authentication | Yes |
| `POPSHOT_HF_HOME`, `POPSHOT_TORCH_HOME`, `POPSHOT_NLTK_DATA`, `POPSHOT_RUNTIME_CACHE`, `POPSHOT_OFFLINE` | Model and runtime cache behavior | No |
| `POPSHOT_NUM_PIPELINES`, `POPSHOT_ENABLE_LIVE_TRANSCRIPTION` | Runtime concurrency/transcription behavior | No |
| `POPSHOT_ALLOW_NON_LOOPBACK_BIND` | Explicit escape hatch for the public listener | No |
| `POPSHOT_ALLOW_REMOTE_BACKENDS` | Explicit escape hatch for non-local Ollama/Kokoro URLs | No |

The repository does not automatically load dotenv files. Copy `.env.example` to ignored `.env.local`, populate it, and source it explicitly, or use the operating-system secret manager. Never put real keys in TOML, command arguments, logs, fixtures, or GitHub Actions YAML. `popshot-realtime config` renders Pydantic secret fields redacted.

Loopback is a security invariant for this stage. Binding externally or selecting remote backends requires a visibly named override and does not itself add authentication or TLS.

TTS provider metadata is discriminated: Docker profiles require container name
and image ID, while the ONNX profile requires the exact local model repository,
revision, absolute root, graph and SHA-256, execution provider, 24 kHz rate, and
512-token context identity. Selection is always a named profile; doctor does not
autodetect or substitute one deployment for another. See [optional local Kokoro
ONNX TTS](KOKORO_ONNX.md).
