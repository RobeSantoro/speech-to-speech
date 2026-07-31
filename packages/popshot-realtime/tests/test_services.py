import json

import httpx

from popshot_realtime.config import load_config
from popshot_realtime.services import check_kokoro_http, check_ollama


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
