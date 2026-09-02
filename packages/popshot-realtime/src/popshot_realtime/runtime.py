from __future__ import annotations

import importlib
import os
import platform
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from huggingface_hub import snapshot_download
from huggingface_hub.errors import LocalEntryNotFoundError

from popshot_realtime.config import AppConfig
from popshot_realtime.services import CheckResult, check_ollama, tts_checks
from popshot_realtime.system_prompt import CHAT_SYSTEM_PROMPT


@dataclass(frozen=True)
class RuntimeArtifacts:
    parakeet_snapshot: Path
    parakeet_model_path: Path
    silero_repository: Path


def validate_runtime_host(
    config: AppConfig,
    *,
    system: str | None = None,
    machine: str | None = None,
    cuda_available: bool | None = None,
) -> None:
    actual_system = system or platform.system()
    actual_machine = machine or platform.machine()
    expected = {
        "macos-arm64": ("Darwin", "arm64"),
        "linux-x86_64": ("Linux", "x86_64"),
    }[config.platform]
    if (actual_system, actual_machine) != expected:
        raise RuntimeError(
            f"the {config.profile} runtime requires {expected[0]} {expected[1]}, got {actual_system} {actual_machine}"
        )
    if config.stt.device == "cuda":
        if cuda_available is None:
            import torch

            cuda_available = torch.cuda.is_available()
        if not cuda_available:
            raise RuntimeError("the linux-local runtime requires an available NVIDIA CUDA device; check nvidia-smi")


def resolve_runtime_artifacts(config: AppConfig) -> RuntimeArtifacts:
    validate_runtime_host(config)

    allow_patterns = None
    if config.stt.backend == "nano-parakeet":
        allow_patterns = [f"{config.stt.repository.rsplit('/', 1)[-1]}.nemo"]
    try:
        parakeet = Path(
            snapshot_download(
                repo_id=config.stt.repository,
                revision=config.stt.revision,
                cache_dir=str(Path(config.cache.huggingface_home).expanduser()),
                local_files_only=True,
                allow_patterns=allow_patterns,
            )
        )
    except LocalEntryNotFoundError as exc:
        raise RuntimeError("pinned Parakeet snapshot is absent; run models-fetch parakeet") from exc

    if config.stt.backend == "mlx":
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
    else:
        parakeet_model_path = parakeet / f"{config.stt.repository.rsplit('/', 1)[-1]}.nemo"
        if not parakeet_model_path.is_file():
            raise RuntimeError(f"pinned Parakeet checkpoint is absent: {parakeet_model_path}")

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
    parakeet_model_name = str(artifacts.parakeet_model_path) if config.stt.backend == "mlx" else config.stt.repository
    args = [
        "--mode",
        "realtime",
        "--stt",
        "parakeet-tdt",
        "--parakeet_tdt_model_name",
        parakeet_model_name,
        "--parakeet_tdt_device",
        config.stt.device,
        "--thresh",
        str(config.vad.threshold),
        "--sample_rate",
        str(config.vad.sample_rate),
        "--min_silence_ms",
        str(config.vad.min_silence_ms),
        "--min_speech_ms",
        str(config.vad.min_speech_ms),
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


@contextmanager
def _pinned_nano_parakeet_download(config: AppConfig, artifacts: RuntimeArtifacts) -> Iterator[None]:
    if config.stt.backend != "nano-parakeet":
        yield
        return

    module = importlib.import_module("nano_parakeet")
    original_download = getattr(module, "hf_hub_download")
    expected_filename = f"{config.stt.repository.rsplit('/', 1)[-1]}.nemo"

    def pinned_download(repo_id: str, filename: str, *_args: object, **_kwargs: object) -> str:
        if repo_id != config.stt.repository or filename != expected_filename:
            raise RuntimeError(f"unexpected nano-parakeet model request: {repo_id}/{filename}")
        return str(artifacts.parakeet_model_path)

    setattr(module, "hf_hub_download", pinned_download)
    try:
        yield
    finally:
        setattr(module, "hf_hub_download", original_download)


def live_preflight(config: AppConfig) -> list[CheckResult]:
    return [check_ollama(config), *tts_checks(config)]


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
        with _pinned_nano_parakeet_download(config, artifacts):
            upstream_main()
    finally:
        sys.argv = previous_argv
