from pathlib import Path
from types import SimpleNamespace

import pytest

from popshot_realtime import runtime
from popshot_realtime.config import load_config
from popshot_realtime.runtime import RuntimeArtifacts, runtime_argv, validate_runtime_host
from popshot_realtime.system_prompt import CHAT_SYSTEM_PROMPT


def test_runtime_arguments_select_the_local_stack_without_secrets() -> None:
    config = load_config(environ={"POPSHOT_LLM_API_KEY": "secret-llm", "POPSHOT_TTS_API_KEY": "secret-tts"})
    args = runtime_argv(
        config,
        RuntimeArtifacts(
            parakeet_snapshot=Path("/cache/parakeet-snapshot"),
            parakeet_model_path=Path("/runtime/models/parakeet"),
            silero_repository=Path("/cache/silero-repository"),
        ),
    )
    rendered = " ".join(args)
    system_prompt = args[args.index("--init_chat_prompt") + 1]

    assert "--stt parakeet-tdt" in rendered
    assert "--parakeet_tdt_model_name /runtime/models/parakeet" in rendered
    assert "--thresh 0.6" in rendered
    assert "--sample_rate 16000" in rendered
    assert "--min_silence_ms 64" in rendered
    assert "--min_speech_ms 384" in rendered
    assert "--llm_backend chat-completions" in rendered
    assert "ministral-3:8b" in rendered
    assert system_prompt == CHAT_SYSTEM_PROMPT
    assert "--tts kokoro" in rendered
    assert "--kokoro_base_url http://127.0.0.1:8880/v1" in rendered
    assert "--ws_host 127.0.0.1" in rendered
    assert "secret-llm" not in rendered
    assert "secret-tts" not in rendered


def test_linux_runtime_arguments_select_nano_parakeet_cuda() -> None:
    config = load_config("linux-local", environ={})
    args = runtime_argv(
        config,
        RuntimeArtifacts(
            parakeet_snapshot=Path("/cache/nvidia-snapshot"),
            parakeet_model_path=Path("/cache/nvidia-snapshot/parakeet-tdt-0.6b-v3.nemo"),
            silero_repository=Path("/cache/silero-repository"),
        ),
    )
    rendered = " ".join(args)

    assert "--parakeet_tdt_model_name nvidia/parakeet-tdt-0.6b-v3" in rendered
    assert "--parakeet_tdt_device cuda" in rendered
    assert "/cache/nvidia-snapshot" not in rendered


def test_runtime_arguments_accept_a_shorter_vad_confirmation_window() -> None:
    config = load_config("linux-local", environ={"POPSHOT_VAD_MIN_SPEECH_MS": "192"})
    args = runtime_argv(
        config,
        RuntimeArtifacts(
            parakeet_snapshot=Path("/cache/nvidia-snapshot"),
            parakeet_model_path=Path("/cache/nvidia-snapshot/parakeet-tdt-0.6b-v3.nemo"),
            silero_repository=Path("/cache/silero-repository"),
        ),
    )

    assert args[args.index("--min_speech_ms") + 1] == "192"


def test_onnx_runtime_arguments_reuse_the_kokoro_http_handler() -> None:
    config = load_config("macos-local-onnx", environ={})
    args = runtime_argv(
        config,
        RuntimeArtifacts(
            parakeet_snapshot=Path("/cache/parakeet-snapshot"),
            parakeet_model_path=Path("/runtime/models/parakeet"),
            silero_repository=Path("/cache/silero-repository"),
        ),
    )
    rendered = " ".join(args)

    assert "--tts kokoro" in rendered
    assert "--kokoro_base_url http://127.0.0.1:8881/v1" in rendered
    assert "--kokoro_response_format pcm" in rendered
    assert "--kokoro_stream_format audio" in rendered


def test_runtime_host_validation_is_profile_specific() -> None:
    macos = load_config("macos-local", environ={})
    linux = load_config("linux-local", environ={})

    validate_runtime_host(macos, system="Darwin", machine="arm64")
    validate_runtime_host(linux, system="Linux", machine="x86_64", cuda_available=True)
    with pytest.raises(RuntimeError, match="requires Darwin arm64"):
        validate_runtime_host(macos, system="Linux", machine="x86_64")
    with pytest.raises(RuntimeError, match="requires an available NVIDIA CUDA device"):
        validate_runtime_host(linux, system="Linux", machine="x86_64", cuda_available=False)


def test_linux_runtime_redirects_nano_parakeet_to_pinned_checkpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config("linux-local", environ={})
    checkpoint = Path("/cache/nvidia-snapshot/parakeet-tdt-0.6b-v3.nemo")
    artifacts = RuntimeArtifacts(
        parakeet_snapshot=checkpoint.parent,
        parakeet_model_path=checkpoint,
        silero_repository=Path("/cache/silero-repository"),
    )
    original = object()
    module = SimpleNamespace(hf_hub_download=original)
    monkeypatch.setattr(runtime.importlib, "import_module", lambda _name: module)

    with runtime._pinned_nano_parakeet_download(config, artifacts):
        assert module.hf_hub_download("nvidia/parakeet-tdt-0.6b-v3", "parakeet-tdt-0.6b-v3.nemo") == str(checkpoint)
        with pytest.raises(RuntimeError, match="unexpected nano-parakeet model request"):
            module.hf_hub_download("mutable/repository", "model.nemo")

    assert module.hf_hub_download is original
