from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ServerConfig(StrictModel):
    host: str
    port: int = Field(ge=1, le=65535)
    websocket_path: Literal["/v1/realtime"]
    log_level: Literal["debug", "info", "warning", "error"]


class VADConfig(StrictModel):
    provider: Literal["silero-vad"]
    repository: str
    revision: str
    sample_rate: Literal[16000]
    threshold: float = Field(gt=0, lt=1)
    min_silence_ms: int = Field(gt=0)
    min_speech_ms: int = Field(gt=0)


class STTConfig(StrictModel):
    provider: Literal["parakeet-tdt"]
    backend: Literal["mlx", "nano-parakeet"]
    device: Literal["mps", "cuda", "cpu"]
    repository: str
    revision: str
    language: str | None = None


class LLMConfig(StrictModel):
    provider: Literal["ollama"]
    protocol: Literal["openai-chat-completions"]
    base_url: str
    model: str
    expected_digest: str
    api_key: SecretStr | None = None
    temperature: float = Field(ge=0, le=2)


class TTSHTTPConfig(StrictModel):
    base_url: str
    model: Literal["kokoro"]
    voice: str
    response_format: Literal["pcm", "wav"]
    stream_format: Literal["audio", "sse"]
    speed: float = Field(ge=0.25, le=4)
    api_key: SecretStr | None = None


class DockerKokoroTTSConfig(TTSHTTPConfig):
    provider: Literal["kokoro-http"]
    container_name: str
    expected_image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class OnnxKokoroTTSConfig(TTSHTTPConfig):
    provider: Literal["kokoro-onnx-http"]
    model_repository: Literal["onnx-community/Kokoro-82M-v1.0-ONNX"]
    model_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    model_root: str
    graph: Literal[
        "model.onnx",
        "model_fp16.onnx",
        "model_quantized.onnx",
        "model_q8f16.onnx",
        "model_uint8.onnx",
        "model_uint8f16.onnx",
        "model_q4.onnx",
        "model_q4f16.onnx",
    ]
    expected_graph_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    execution_provider: Literal["cpu", "coreml"]
    sample_rate: Literal[24000]
    max_context_tokens: Literal[512]


class CacheConfig(StrictModel):
    huggingface_home: str
    torch_home: str
    nltk_data: str
    runtime_home: str
    offline: bool


class SecurityConfig(StrictModel):
    allow_non_loopback_bind: bool = False
    allow_remote_backends: bool = False


class PipelineConfig(StrictModel):
    num_pipelines: int = Field(default=1, ge=1)
    enable_live_transcription: bool = True
    live_transcription_update_interval: float = Field(default=0.5, gt=0)
    kokoro_request_timeout_s: float = Field(default=60.0, gt=0)


class AppConfig(StrictModel):
    schema_version: Literal[1]
    profile: str
    platform: Literal["macos-arm64", "linux-x86_64"]
    server: ServerConfig
    vad: VADConfig
    stt: STTConfig
    llm: LLMConfig
    tts: DockerKokoroTTSConfig | OnnxKokoroTTSConfig = Field(discriminator="provider")
    cache: CacheConfig
    security: SecurityConfig
    runtime: PipelineConfig

    @model_validator(mode="after")
    def validate_local_boundary(self) -> AppConfig:
        expected_stt = {
            "macos-arm64": ("mlx", "mps"),
            "linux-x86_64": ("nano-parakeet", "cuda"),
        }[self.platform]
        if (self.stt.backend, self.stt.device) != expected_stt:
            expected_backend, expected_device = expected_stt
            raise ValueError(f"{self.platform} requires STT backend {expected_backend!r} on device {expected_device!r}")
        if not self.security.allow_non_loopback_bind and self.server.host not in _LOOPBACK_HOSTS:
            raise ValueError("server.host must be loopback unless allow_non_loopback_bind is explicitly enabled")
        if not self.security.allow_remote_backends:
            for label, value in (("llm.base_url", self.llm.base_url), ("tts.base_url", self.tts.base_url)):
                host = urlparse(value).hostname
                if host not in _LOOPBACK_HOSTS:
                    raise ValueError(f"{label} must be loopback unless allow_remote_backends is explicitly enabled")
        return self


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"expected a boolean, got {value!r}")


_ENV_OVERRIDES: dict[str, tuple[tuple[str, ...], Any]] = {
    "POPSHOT_BIND_HOST": (("server", "host"), str),
    "POPSHOT_PORT": (("server", "port"), int),
    "POPSHOT_LOG_LEVEL": (("server", "log_level"), str),
    "POPSHOT_VAD_MIN_SPEECH_MS": (("vad", "min_speech_ms"), int),
    "POPSHOT_OLLAMA_BASE_URL": (("llm", "base_url"), str),
    "POPSHOT_OLLAMA_MODEL": (("llm", "model"), str),
    "POPSHOT_LLM_API_KEY": (("llm", "api_key"), str),
    "POPSHOT_KOKORO_BASE_URL": (("tts", "base_url"), str),
    "POPSHOT_KOKORO_VOICE": (("tts", "voice"), str),
    "POPSHOT_TTS_API_KEY": (("tts", "api_key"), str),
    "POPSHOT_HF_HOME": (("cache", "huggingface_home"), str),
    "POPSHOT_TORCH_HOME": (("cache", "torch_home"), str),
    "POPSHOT_NLTK_DATA": (("cache", "nltk_data"), str),
    "POPSHOT_RUNTIME_CACHE": (("cache", "runtime_home"), str),
    "POPSHOT_OFFLINE": (("cache", "offline"), _bool),
    "POPSHOT_NUM_PIPELINES": (("runtime", "num_pipelines"), int),
    "POPSHOT_ENABLE_LIVE_TRANSCRIPTION": (("runtime", "enable_live_transcription"), _bool),
    "POPSHOT_ALLOW_NON_LOOPBACK_BIND": (("security", "allow_non_loopback_bind"), _bool),
    "POPSHOT_ALLOW_REMOTE_BACKENDS": (("security", "allow_remote_backends"), _bool),
}
_CONTROL_ENV = {"POPSHOT_PROFILE"}


def repository_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _load_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        return tomllib.load(stream)


def _deep_merge(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, Mapping) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _set_nested(data: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    target = data
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value


def load_config(
    profile: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    root: Path | None = None,
) -> AppConfig:
    env = dict(os.environ if environ is None else environ)
    selected = profile or env.get("POPSHOT_PROFILE", "macos-local")
    if not selected.replace("-", "").replace("_", "").isalnum():
        raise ValueError(f"invalid profile name: {selected!r}")

    unknown = sorted(
        key for key in env if key.startswith("POPSHOT_") and key not in _ENV_OVERRIDES and key not in _CONTROL_ENV
    )
    if unknown:
        raise ValueError(f"unknown Popshot environment variables: {', '.join(unknown)}")

    repo = root or repository_root()
    profile_dir = repo / "config" / "profiles"
    data = _deep_merge(_load_toml(profile_dir / "base.toml"), _load_toml(profile_dir / f"{selected}.toml"))
    for name, (path, cast) in _ENV_OVERRIDES.items():
        if name in env and env[name] != "":
            _set_nested(data, path, cast(env[name]))
    return AppConfig.model_validate(data)


def redacted_json(config: AppConfig) -> str:
    return json.dumps(config.model_dump(mode="json"), indent=2, sort_keys=True)
