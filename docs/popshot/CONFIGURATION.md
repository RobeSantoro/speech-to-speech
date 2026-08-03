# Configuration and secrets

`config/profiles/base.toml` contains the complete schema. `config/profiles/macos-local.toml` and `config/profiles/linux-local.toml` contain platform-specific local overrides. Merge precedence is:

```text
base.toml < selected profile < allowlisted environment variables
```

The direct CLI default is `macos-local`; select another profile with `--profile` or `POPSHOT_PROFILE`. Make targets select `linux-local` on Linux and `macos-local` elsewhere unless `PROFILE` is supplied explicitly. Unknown `POPSHOT_*` names are fatal so misspelled settings cannot silently fall back.

| Variable | Purpose | Secret |
|---|---|---|
| `POPSHOT_PROFILE` | Profile name | No |
| `POPSHOT_BIND_HOST`, `POPSHOT_PORT`, `POPSHOT_LOG_LEVEL` | Public service listener | No |
| `POPSHOT_OLLAMA_BASE_URL`, `POPSHOT_OLLAMA_MODEL` | Local LLM endpoint and tag | No |
| `POPSHOT_KOKORO_BASE_URL`, `POPSHOT_KOKORO_VOICE` | Existing TTS service | No |
| `POPSHOT_LLM_API_KEY`, `POPSHOT_TTS_API_KEY` | Optional Bearer tokens if local services enable authentication | Yes |
| `POPSHOT_HF_HOME`, `POPSHOT_TORCH_HOME`, `POPSHOT_NLTK_DATA`, `POPSHOT_RUNTIME_CACHE`, `POPSHOT_OFFLINE` | Model and runtime cache behavior | No |
| `POPSHOT_NUM_PIPELINES`, `POPSHOT_ENABLE_LIVE_TRANSCRIPTION` | Runtime concurrency/transcription behavior | No |
| `POPSHOT_ALLOW_NON_LOOPBACK_BIND` | Explicit escape hatch for the public listener | No |
| `POPSHOT_ALLOW_REMOTE_BACKENDS` | Explicit escape hatch for non-local Ollama/Kokoro URLs | No |

The repository does not automatically load dotenv files. Copy `.env.example` to ignored `.env.local`, populate it, and source it explicitly, or use the operating-system secret manager. Never put real keys in TOML, command arguments, logs, fixtures, or GitHub Actions YAML. `popshot-realtime config` renders Pydantic secret fields redacted.

Loopback is a security invariant for this stage. Binding externally or selecting remote backends requires a visibly named override and does not itself add authentication or TLS.
