import json
from types import SimpleNamespace

import httpx
import pytest

from popshot_realtime import services
from popshot_realtime.config import load_config
from popshot_realtime.services import (
    CheckResult,
    check_kokoro_http,
    check_kokoro_image,
    check_kokoro_onnx,
    check_ollama,
)


def test_ollama_probe_checks_exact_digest() -> None:
    config = load_config(environ={})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200,
            content=json.dumps(
                {"models": [{"name": config.llm.model, "digest": config.llm.expected_digest.removeprefix("sha256:")}]}
            ),
        )

    result = check_ollama(config, httpx.MockTransport(handler))

    assert result.ok


def test_ollama_probe_rejects_digest_drift() -> None:
    config = load_config(environ={})
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json={"models": [{"name": config.llm.model, "digest": "0" * 64}]})
    )

    result = check_ollama(config, transport)

    assert not result.ok
    assert "digest drift" in result.detail


def test_kokoro_probe_uses_openai_compatible_models_endpoint() -> None:
    config = load_config(environ={})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"object": "list", "data": [{"id": "kokoro", "object": "model"}]})

    result = check_kokoro_http(config, httpx.MockTransport(handler))

    assert result.ok


def test_onnx_probe_checks_exact_health_identity_and_voice() -> None:
    config = load_config("macos-local-onnx", environ={})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(
            200,
            json={
                "model": {
                    "id": config.tts.model,
                    "repository": config.tts.model_repository,
                    "revision": config.tts.model_revision,
                    "model_root": config.tts.model_root,
                    "graph": config.tts.graph,
                    "graph_sha256": config.tts.expected_graph_sha256,
                    "execution_provider": config.tts.execution_provider,
                    "active_execution_providers": ["CPUExecutionProvider"],
                    "sample_rate": config.tts.sample_rate,
                    "max_context_tokens": config.tts.max_context_tokens,
                    "validated_voices": [config.tts.voice],
                }
            },
        )

    result = check_kokoro_onnx(config, httpx.MockTransport(handler))

    assert result.ok
    assert "CPUExecutionProvider" in result.detail


def test_onnx_probe_rejects_graph_drift() -> None:
    config = load_config("macos-local-onnx", environ={})
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            json={
                "model": {
                    "id": config.tts.model,
                    "repository": config.tts.model_repository,
                    "revision": config.tts.model_revision,
                    "model_root": config.tts.model_root,
                    "graph": "model.onnx",
                    "graph_sha256": "0" * 64,
                    "execution_provider": config.tts.execution_provider,
                    "sample_rate": config.tts.sample_rate,
                    "max_context_tokens": config.tts.max_context_tokens,
                    "validated_voices": [config.tts.voice],
                }
            },
        )
    )

    result = check_kokoro_onnx(config, transport)

    assert not result.ok
    assert "graph" in result.detail
    assert "graph_sha256" in result.detail


def test_onnx_probe_rejects_requested_provider_that_is_not_active() -> None:
    config = load_config("macos-local-onnx", environ={})
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            json={
                "model": {
                    "id": config.tts.model,
                    "repository": config.tts.model_repository,
                    "revision": config.tts.model_revision,
                    "model_root": config.tts.model_root,
                    "graph": config.tts.graph,
                    "graph_sha256": config.tts.expected_graph_sha256,
                    "execution_provider": config.tts.execution_provider,
                    "active_execution_providers": ["CoreMLExecutionProvider"],
                    "sample_rate": config.tts.sample_rate,
                    "max_context_tokens": config.tts.max_context_tokens,
                    "validated_voices": [config.tts.voice],
                }
            },
        )
    )

    result = check_kokoro_onnx(config, transport)

    assert not result.ok
    assert "CPUExecutionProvider" in result.detail


def test_docker_probe_preserves_image_and_usage_opt_out_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config("macos-local", environ={})
    calls: list[list[str]] = []

    def run(args: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(args)
        output = json.dumps(config.tts.expected_image_id) if len(calls) == 1 else "disabled\n"
        return SimpleNamespace(returncode=0, stdout=output, stderr="")

    monkeypatch.setattr(services.shutil, "which", lambda _name: "/usr/local/bin/docker")
    monkeypatch.setattr(services.subprocess, "run", run)

    result = check_kokoro_image(config)

    assert result.ok
    assert calls[0][:3] == ["docker", "inspect", "kokoro"]
    assert "KOKORO_DISABLE_USAGE_COUNTS=1" in calls[1][-1]


def test_onnx_dispatch_never_inspects_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config("macos-local-onnx", environ={})
    monkeypatch.setattr(services, "check_kokoro_http", lambda _config: CheckResult("http", True, "ok"))
    monkeypatch.setattr(services, "check_kokoro_onnx", lambda _config: CheckResult("onnx", True, "ok"))
    monkeypatch.setattr(
        services,
        "check_kokoro_image",
        lambda _config: pytest.fail("ONNX doctor must not inspect Docker"),
    )

    results = services.tts_checks(config)

    assert [result.component for result in results] == ["http", "onnx"]
