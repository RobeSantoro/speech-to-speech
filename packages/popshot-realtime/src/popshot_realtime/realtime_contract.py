from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from popshot_realtime.config import repository_root

CLIENT_EVENTS = frozenset(
    {
        "session.update",
        "input_audio_buffer.append",
        "conversation.item.create",
        "response.create",
        "response.cancel",
    }
)

SERVER_EVENTS = frozenset(
    {
        "session.created",
        "session.updated",
        "conversation.item.created",
        "conversation.item.input_audio_transcription.delta",
        "conversation.item.input_audio_transcription.completed",
        "input_audio_buffer.speech_started",
        "input_audio_buffer.speech_stopped",
        "response.created",
        "response.output_text.delta",
        "response.output_text.done",
        "response.output_audio.delta",
        "response.output_audio.done",
        "response.output_audio_transcript.done",
        "response.function_call_arguments.done",
        "response.done",
        "error",
    }
)


def validate_event(event: dict[str, Any], direction: Literal["client", "server"]) -> list[str]:
    errors: list[str] = []
    event_type = event.get("type")
    allowed = CLIENT_EVENTS if direction == "client" else SERVER_EVENTS
    if not isinstance(event_type, str):
        return ["event.type must be a string"]
    if event_type not in allowed:
        errors.append(f"unsupported {direction} event type: {event_type}")
    if event_type == "input_audio_buffer.append" and not isinstance(event.get("audio"), str):
        errors.append("input_audio_buffer.append.audio must be a Base64 string")
    if event_type == "response.output_audio.delta" and not isinstance(event.get("delta"), str):
        errors.append("response.output_audio.delta.delta must be a Base64 string")
    return errors


def validate_contract_fixtures(root: Path | None = None) -> list[str]:
    fixture_dir = (root or repository_root()) / "contracts" / "openai-realtime"
    errors: list[str] = []
    for path in sorted(fixture_dir.glob("*.json")):
        direction: Literal["client", "server"] = "client" if path.name.startswith("client-") else "server"
        try:
            event = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{path.name}: {exc}")
            continue
        errors.extend(f"{path.name}: {error}" for error in validate_event(event, direction))
    if not list(fixture_dir.glob("*.json")):
        errors.append("no OpenAI Realtime contract fixtures found")
    return errors
