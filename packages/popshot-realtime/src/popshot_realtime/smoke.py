from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from websockets.asyncio.client import connect

from popshot_realtime.config import AppConfig


@dataclass(frozen=True)
class SmokeResult:
    transcript: str
    assistant_transcript: str
    output_audio: bytes
    event_types: tuple[str, ...]


def _synthesize_prompt(config: AppConfig, prompt: str) -> bytes:
    headers = {}
    if config.tts.api_key:
        headers["Authorization"] = f"Bearer {config.tts.api_key.get_secret_value()}"
    response = httpx.post(
        f"{config.tts.base_url.rstrip('/')}/audio/speech",
        headers=headers,
        json={
            "model": config.tts.model,
            "input": prompt,
            "voice": config.tts.voice,
            "response_format": "pcm",
            "stream_format": "audio",
            "speed": config.tts.speed,
        },
        timeout=60,
    )
    response.raise_for_status()
    if response.headers.get("content-type", "").split(";", 1)[0] != "audio/pcm":
        raise RuntimeError("Kokoro smoke prompt did not return audio/pcm")
    return response.content


def _session_update(config: AppConfig) -> dict[str, Any]:
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "instructions": "Reply in one short sentence.",
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "turn_detection": {"type": "server_vad", "interrupt_response": True},
                },
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "voice": config.tts.voice,
                },
            },
        },
    }


async def run_realtime_smoke(
    config: AppConfig,
    *,
    prompt: str = "Hello, introduce yourself briefly.",
    timeout_s: float = 180,
    output_path: Path | None = None,
) -> SmokeResult:
    input_audio = await asyncio.to_thread(_synthesize_prompt, config, prompt)
    websocket_url = f"ws://{config.server.host}:{config.server.port}{config.server.websocket_path}"
    event_types: list[str] = []
    transcript = ""
    assistant_transcript = ""
    output_audio = bytearray()

    async with asyncio.timeout(timeout_s):
        async with connect(websocket_url, max_size=None) as websocket:
            first = json.loads(await websocket.recv())
            if first.get("type") != "session.created":
                raise RuntimeError(f"expected session.created, got {first.get('type')!r}")
            event_types.append(first["type"])
            await websocket.send(json.dumps(_session_update(config)))

            chunk_bytes = 2400 * 2  # 100 ms of mono PCM16 at 24 kHz
            audio_with_tail = input_audio + (b"\x00" * 24000 * 2)
            for offset in range(0, len(audio_with_tail), chunk_bytes):
                chunk = audio_with_tail[offset : offset + chunk_bytes]
                await websocket.send(
                    json.dumps(
                        {
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(chunk).decode("ascii"),
                        }
                    )
                )
                await asyncio.sleep(0)

            while True:
                event = json.loads(await websocket.recv())
                event_type = event.get("type", "")
                event_types.append(event_type)
                if event_type == "error":
                    error = event.get("error", {})
                    raise RuntimeError(f"Realtime error {error.get('type')}: {error.get('message')}")
                if event_type == "conversation.item.input_audio_transcription.completed":
                    transcript = event.get("transcript", "")
                elif event_type == "response.output_audio_transcript.done":
                    assistant_transcript = event.get("transcript", "")
                elif event_type == "response.output_audio.delta":
                    output_audio.extend(base64.b64decode(event["delta"]))
                elif event_type == "response.done":
                    status = event.get("response", {}).get("status")
                    if status != "completed":
                        raise RuntimeError(f"Realtime response finished with status {status!r}")
                    break

    required = {
        "input_audio_buffer.speech_started",
        "input_audio_buffer.speech_stopped",
        "conversation.item.input_audio_transcription.completed",
        "response.created",
        "response.output_audio.delta",
        "response.output_audio.done",
        "response.done",
    }
    missing = sorted(required.difference(event_types))
    if missing:
        raise RuntimeError(f"Realtime smoke is missing required events: {', '.join(missing)}")
    if not transcript.strip():
        raise RuntimeError("Realtime smoke produced an empty user transcription")
    if not output_audio:
        raise RuntimeError("Realtime smoke produced no assistant audio")
    if output_path is not None:
        output_path.write_bytes(output_audio)
    return SmokeResult(
        transcript=transcript,
        assistant_transcript=assistant_transcript,
        output_audio=bytes(output_audio),
        event_types=tuple(event_types),
    )
