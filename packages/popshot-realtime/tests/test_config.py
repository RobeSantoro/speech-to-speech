from pathlib import Path

import pytest

from popshot_realtime.config import load_config, redacted_json

ROOT = Path(__file__).resolve().parents[3]


def test_macos_profile_loads_expected_local_stack() -> None:
    config = load_config(environ={}, root=ROOT)

    assert config.server.websocket_path == "/v1/realtime"
    assert config.vad.provider == "silero-vad"
    assert config.platform == "macos-arm64"
    assert config.stt.backend == "mlx"
    assert config.stt.device == "mps"
    assert config.stt.repository == "mlx-community/parakeet-tdt-0.6b-v3"
    assert config.llm.model == "ministral-3:8b"
    assert config.tts.provider == "kokoro-http"
    assert config.tts.voice == "if_sara"
    assert config.tts.speed == 1.1
    assert config.tts.expected_image_id == ("sha256:97e7f3b6ead26f7f467f79273f03ac5f0a69616426e8940e244982652b19b594")


def test_linux_profile_loads_cuda_stack_without_changing_macos_defaults() -> None:
    config = load_config("linux-local", environ={}, root=ROOT)

    assert config.platform == "linux-x86_64"
    assert config.stt.backend == "nano-parakeet"
    assert config.stt.device == "cuda"
    assert config.stt.repository == "nvidia/parakeet-tdt-0.6b-v3"
    assert config.stt.revision == "7c35754d166cca382ad1e53e68b01e7c575f3a1d"
    assert config.llm.model == "ministral-3:8b"
    assert config.tts.voice == "if_sara"
    assert config.tts.expected_image_id == ("sha256:d23457b6d84115b53f8f632fd65b77f6ffe2e4074f6ef7c977d46b5ffa9aff26")


def test_macos_onnx_profile_selects_explicit_local_graph_without_docker_metadata() -> None:
    config = load_config("macos-local-onnx", environ={}, root=ROOT)

    assert config.platform == "macos-arm64"
    assert config.stt.language == "en"
    assert config.tts.provider == "kokoro-onnx-http"
    assert config.tts.base_url == "http://127.0.0.1:8881/v1"
    assert config.tts.voice == "af_heart"
    assert config.tts.model_root == "/Users/robesantoro/POP/Kokoro-82M-v1.0-ONNX"
    assert config.tts.graph == "model.onnx"
    assert config.tts.execution_provider == "cpu"
    assert "container_name" not in config.tts.model_fields_set


def test_environment_overrides_are_allowlisted_and_typed() -> None:
    config = load_config(
        environ={
            "POPSHOT_PORT": "9000",
            "POPSHOT_VAD_MIN_SPEECH_MS": "192",
            "POPSHOT_KOKORO_VOICE": "am_michael",
        },
        root=ROOT,
    )

    assert config.server.port == 9000
    assert config.vad.min_speech_ms == 192
    assert config.tts.voice == "am_michael"


def test_unknown_popshot_environment_variable_is_fatal() -> None:
    with pytest.raises(ValueError, match="POPSHOT_TYPO"):
        load_config(environ={"POPSHOT_TYPO": "true"}, root=ROOT)


def test_non_loopback_bind_requires_explicit_escape_hatch() -> None:
    with pytest.raises(ValueError, match="loopback"):
        load_config(environ={"POPSHOT_BIND_HOST": "0.0.0.0"}, root=ROOT)

    config = load_config(
        environ={"POPSHOT_BIND_HOST": "0.0.0.0", "POPSHOT_ALLOW_NON_LOOPBACK_BIND": "true"},
        root=ROOT,
    )
    assert config.server.host == "0.0.0.0"


def test_secret_is_redacted() -> None:
    config = load_config(environ={"POPSHOT_LLM_API_KEY": "never-print-this"}, root=ROOT)

    rendered = redacted_json(config)

    assert "never-print-this" not in rendered
    assert "**********" in rendered
