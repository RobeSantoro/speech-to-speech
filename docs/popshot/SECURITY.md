# Foundation security notes

- The listener, Ollama, and Kokoro default to IPv4 loopback. Non-loopback bind/backend values are rejected unless a specifically named escape hatch is enabled.
- Escape hatches do not provide authentication, TLS, rate limiting, origin controls, or authorization. Those are required before any non-loopback deployment.
- Local services currently require no application secrets. Optional API keys enter only through environment variables represented as Pydantic secret values and are redacted from configuration output.
- The existing Kokoro image is required to set `KOKORO_DISABLE_USAGE_COUNTS=1`; Docker-profile doctor checks it without printing container environment contents. ONNX-profile doctor validates local graph/provider identity and never inspects Docker.
- Model loaders execute third-party code. Silero is fixed to a reviewed Git commit; Hugging Face models are fixed to immutable revisions. Upgrade review must include loader code, not only weights.
- Model caches and generated audio are outside Git. Treat recorded microphone audio and transcripts as sensitive local data.
- `make doctor` is read-only: it queries loopback HTTP services and only the selected deployment metadata. It never pulls a model/image, starts a service/container, or changes service configuration.
- Dependency and model lockfiles improve reproducibility but are not malware scanning or a software bill of materials. Add vulnerability scanning and formal SBOM generation before production distribution.
