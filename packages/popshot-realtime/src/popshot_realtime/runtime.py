from __future__ import annotations

import os
import platform
import sys
from dataclasses import dataclass
from pathlib import Path

from huggingface_hub import snapshot_download
from huggingface_hub.errors import LocalEntryNotFoundError

from popshot_realtime.config import AppConfig
from popshot_realtime.services import CheckResult, check_kokoro_http, check_kokoro_image, check_ollama
from popshot_realtime.system_prompt import CHAT_SYSTEM_PROMPT


@dataclass(frozen=True)
class RuntimeArtifacts:
    parakeet_snapshot: Path
    parakeet_model_path: Path
    silero_repository: Path


def resolve_runtime_artifacts(config: AppConfig) -> RuntimeArtifacts:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise RuntimeError("the macos-local runtime requires Apple Silicon macOS")

    try:
        parakeet = Path(
            snapshot_download(
                repo_id=config.stt.repository,
                revision=config.stt.revision,
                cache_dir=str(Path(config.cache.huggingface_home).expanduser()),
                local_files_only=True,
            )
        )
    except LocalEntryNotFoundError as exc:
        raise RuntimeError("pinned Parakeet snapshot is absent; run models-fetch parakeet") from exc

    model_root = Path(config.cache.runtime_home).expanduser() / "models"
    model_root.mkdir(parents=True, exist_ok=True)
    parakeet_model_path = model_root / "parakeet"
    if parakeet_model_path.is_symlink():
        if parakeet_model_path.resolve() != parakeet.resolve():
            parakeet_model_path.unlink()
    elif parakeet_model_path.exists():
        raise RuntimeError(f"managed Parakeet model path is not a symlink: {parakeet_model_path}")
    if not parakeet_model_path.exists():
        parakeet_model_path.symlink_to(parakeet, target_is_directory=True)

    silero = (
        Path(config.cache.torch_home).expanduser()
        / "hub"
        / f"snakers4_silero-vad_{config.vad.revision.replace('/', '_')}"
    )
    if not (silero / "hubconf.py").is_file():
        raise RuntimeError("pinned Silero repository is absent; run models-fetch silero")
    nltk_data = Path(config.cache.nltk_data).expanduser()
    nltk_paths = (
        nltk_data / "tokenizers/punkt_tab",
        nltk_data / "taggers/averaged_perceptron_tagger_eng",
    )
    if not all(path.is_dir() for path in nltk_paths):
        raise RuntimeError("required NLTK data is absent; run models-fetch nltk")
    return RuntimeArtifacts(
        parakeet_snapshot=parakeet,
        parakeet_model_path=parakeet_model_path,
        silero_repository=silero,
    )


def runtime_argv(config: AppConfig, artifacts: RuntimeArtifacts) -> list[str]:
    args = [
        "--mode",
        "realtime",
        "--stt",
        "parakeet-tdt",
        "--parakeet_tdt_model_name",
        str(artifacts.parakeet_model_path),
        "--parakeet_tdt_device",
        "mps",
        "--llm_backend",
        "chat-completions",
        "--model_name",
        config.llm.model,
        "--init_chat_prompt",
        CHAT_SYSTEM_PROMPT,
        "--responses_api_base_url",
        config.llm.base_url,
        "--tts",
        "kokoro",
        "--kokoro_base_url",
        config.tts.base_url,
        "--kokoro_voice",
        config.tts.voice,
        "--kokoro_speed",
        str(config.tts.speed),
        "--kokoro_response_format",
        config.tts.response_format,
        "--kokoro_stream_format",
        config.tts.stream_format,
        "--kokoro_request_timeout_s",
        str(config.runtime.kokoro_request_timeout_s),
        "--ws_host",
        config.server.host,
        "--ws_port",
        str(config.server.port),
        "--log_level",
        config.server.log_level,
        "--num_pipelines",
        str(config.runtime.num_pipelines),
        "--live_transcription_update_interval",
        str(config.runtime.live_transcription_update_interval),
    ]
    args.append(
        "--enable_live_transcription" if config.runtime.enable_live_transcription else "--no_enable_live_transcription"
    )
    return args


def live_preflight(config: AppConfig) -> list[CheckResult]:
    return [check_ollama(config), check_kokoro_http(config), check_kokoro_image(config)]


def serve(config: AppConfig) -> None:
    failures = [result for result in live_preflight(config) if not result.ok]
    if failures:
        joined = "; ".join(f"{result.component}: {result.detail}" for result in failures)
        raise RuntimeError(f"local service preflight failed: {joined}")
    artifacts = resolve_runtime_artifacts(config)

    os.environ["TORCH_HOME"] = str(Path(config.cache.torch_home).expanduser())
    os.environ["HF_HOME"] = str(Path(config.cache.huggingface_home).expanduser())
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["NLTK_DATA"] = str(Path(config.cache.nltk_data).expanduser())
    os.environ["TORCHINDUCTOR_CACHE_DIR"] = str(Path(config.cache.runtime_home).expanduser() / "torchinductor")
    os.environ["OPENAI_API_KEY"] = config.llm.api_key.get_secret_value() if config.llm.api_key else "ollama-local"
    if config.tts.api_key:
        os.environ["KOKORO_API_KEY"] = config.tts.api_key.get_secret_value()

    from speech_to_speech.s2s_pipeline import main as upstream_main

    previous_argv = sys.argv
    sys.argv = ["speech-to-speech", *runtime_argv(config, artifacts)]
    try:
        upstream_main()
    finally:
        sys.argv = previous_argv
