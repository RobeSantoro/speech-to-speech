import json
from threading import Event

import httpx
import numpy as np
import pytest

from speech_to_speech.pipeline.messages import AUDIO_RESPONSE_DONE, EndOfResponse, TTSInput
from speech_to_speech.TTS.kokoro_handler import KokoroTTSHandler


def _handler(transport: httpx.MockTransport) -> KokoroTTSHandler:
    handler = KokoroTTSHandler.__new__(KokoroTTSHandler)
    handler.setup(
        Event(),
        base_url="http://kokoro.test/v1",
        voice="af_heart",
        response_format="pcm",
        stream_format="audio",
        http_transport=transport,
    )
    return handler


def test_external_kokoro_streams_and_resamples_pcm() -> None:
    source = (np.sin(np.linspace(0, 200, 24000)) * 12000).astype(np.int16).tobytes()
    seen_payload = {}

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "kokoro"}]})
        assert request.url.path == "/v1/audio/speech"
        seen_payload.update(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "audio/pcm"}, content=source)

    handler = _handler(httpx.MockTransport(respond))
    chunks = list(handler.process(TTSInput(text="Hello")))
    handler.cleanup()

    assert seen_payload["voice"] == "af_heart"
    assert seen_payload["response_format"] == "pcm"
    assert all(isinstance(chunk, bytes) and len(chunk) == 1024 for chunk in chunks)
    assert len(chunks) == 32
    assert any(chunk != b"\x00" * 1024 for chunk in chunks)


def test_external_kokoro_preserves_response_done_sentinel() -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json={"data": [{"id": "kokoro"}]}))
    handler = _handler(transport)

    assert list(handler.process(EndOfResponse())) == [AUDIO_RESPONSE_DONE]
    handler.cleanup()


def test_external_kokoro_rejects_non_pcm_stream_modes() -> None:
    handler = KokoroTTSHandler.__new__(KokoroTTSHandler)

    with pytest.raises(ValueError, match="requires response_format='pcm'"):
        handler.setup(Event(), base_url="http://kokoro.test/v1", response_format="wav")
