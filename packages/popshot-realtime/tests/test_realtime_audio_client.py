from __future__ import annotations

import asyncio
import base64
from collections import deque
from types import SimpleNamespace
from typing import Any

import pytest

from popshot_realtime.audio import AudioBackendOverflowError, AudioBackendStartupError, AudioDiagnostics
from popshot_realtime.realtime_client import (
    ListenAndPlayRealtimeArguments,
    RealtimeAudioController,
    audio_backend_config,
    build_session_update,
    listen_and_play_realtime,
    render_audio_ready,
    render_audio_stats,
)


class FakeBackend:
    def __init__(self, captures: list[bytes] | None = None) -> None:
        self.captures = deque(captures or [])
        self.playback: list[bytes] = []
        self.clear_calls = 0
        self.read_calls = 0
        self.active = False
        self.close_calls = 0

    def start(self) -> None:
        pass

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        self.read_calls += 1
        return self.captures.popleft() if self.captures else None

    def submit_playback(self, audio: bytes) -> None:
        self.playback.append(audio)
        self.active = True

    def clear_playback(self) -> None:
        self.playback.clear()
        self.active = False
        self.clear_calls += 1

    def playback_active(self) -> bool:
        return self.active

    def diagnostics(self) -> AudioDiagnostics:
        return AudioDiagnostics(backend="fake", running=True)

    def close(self) -> None:
        self.close_calls += 1


def test_session_update_preserves_server_vad_interruption() -> None:
    event = build_session_update(ListenAndPlayRealtimeArguments())
    assert event["session"]["audio"]["input"]["turn_detection"] == {
        "type": "server_vad",
        "threshold": 0.6,
        "interrupt_response": True,
    }


def test_session_update_accepts_a_less_sensitive_vad_threshold() -> None:
    event = build_session_update(ListenAndPlayRealtimeArguments(vad_threshold=0.7))
    assert event["session"]["audio"]["input"]["turn_detection"]["threshold"] == 0.7


@pytest.mark.parametrize("threshold", [0.0, 1.0, -0.1, 1.1])
def test_session_update_rejects_invalid_vad_threshold(threshold: float) -> None:
    with pytest.raises(ValueError, match="vad_threshold"):
        build_session_update(ListenAndPlayRealtimeArguments(vad_threshold=threshold))


def test_audio_config_preserves_existing_pcm_defaults_and_adds_bounds() -> None:
    config = audio_backend_config(ListenAndPlayRealtimeArguments())
    assert config.send_rate == 16000
    assert config.recv_rate == 16000
    assert config.chunk_size == 1024
    assert config.max_capture_buffer_ms == 2000
    assert config.max_playback_buffer_ms == 30000


def test_audio_ready_log_is_compact() -> None:
    diagnostics = AudioDiagnostics(
        backend="coreaudio-voice-processing",
        running=True,
        voice_processing_enabled=True,
        input_device_name="MacBook Pro Microphone",
        output_device_name="MacBook Pro Speakers",
        playback_rate=16000,
    )

    assert render_audio_ready(diagnostics) == (
        "AUDIO: ready | coreaudio-voice-processing | AEC on | MacBook Pro Microphone -> MacBook Pro Speakers | 16 kHz"
    )


def test_periodic_audio_stats_report_queue_duration_without_device_metadata() -> None:
    diagnostics = AudioDiagnostics(
        backend="coreaudio-voice-processing",
        running=True,
        capture_rate=16000,
        playback_rate=16000,
        capture_queued_frames=0,
        playback_queued_frames=85001,
        playback_underruns=5,
    )

    assert render_audio_stats(diagnostics) == (
        "AUDIO_STATS: capture=0.00s playback=5.31s processing=0f delay=0ms "
        "overflows=0/0 underruns=5 restarts=0 route_changes=0 aec_frames=0/0"
    )


def test_full_duplex_capture_is_forwarded_during_playback() -> None:
    backend = FakeBackend([b"human-over-tts"])
    controller = RealtimeAudioController(
        backend, recv_rate=16000, block_mic_during_playback=False, monotonic=lambda: 10.0
    )
    controller.response_created()
    assert controller.submit_playback(b"\1\0" * 160)
    assert controller.read_capture(0) == b"human-over-tts"
    assert backend.read_calls == 1


def test_legacy_mic_blocking_gate_drains_but_withholds_capture() -> None:
    backend = FakeBackend([b"human-over-tts"])
    controller = RealtimeAudioController(
        backend, recv_rate=16000, block_mic_during_playback=True, monotonic=lambda: 10.0
    )
    controller.response_created()
    controller.submit_playback(b"\1\0" * 160)
    assert controller.read_capture(0) is None
    assert backend.read_calls == 1


def test_speech_started_clears_playback_and_rejects_stale_deltas() -> None:
    backend = FakeBackend()
    controller = RealtimeAudioController(
        backend, recv_rate=16000, block_mic_during_playback=False, monotonic=lambda: 10.0
    )
    controller.response_created()
    assert controller.submit_playback(b"old")
    controller.speech_started()
    assert backend.clear_calls == 1
    assert not controller.submit_playback(b"stale")
    assert backend.playback == []


def test_new_response_starts_a_new_playback_epoch() -> None:
    backend = FakeBackend()
    controller = RealtimeAudioController(
        backend, recv_rate=16000, block_mic_during_playback=False, monotonic=lambda: 10.0
    )
    controller.speech_started()
    controller.response_created()
    assert controller.submit_playback(b"new")
    assert backend.playback == [b"new"]


def test_completed_response_rejects_late_audio_without_truncating_queued_playback() -> None:
    backend = FakeBackend()
    controller = RealtimeAudioController(
        backend, recv_rate=16000, block_mic_during_playback=False, monotonic=lambda: 10.0
    )
    controller.response_created()
    assert controller.submit_playback(b"queued")
    controller.response_done(cancelled=False)
    assert not controller.submit_playback(b"late")
    assert backend.playback == [b"queued"]


class FailingCaptureBackend(FakeBackend):
    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        raise AudioBackendOverflowError("capture overflow")


class FailingStartBackend(FakeBackend):
    def start(self) -> None:
        raise AudioBackendStartupError("graph startup failed")


class FakeRealtimeConnection:
    def __init__(self, events: list[Any] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.events = deque(events or [])
        self.audio_sent = asyncio.Event()
        self.exited = False

    async def send(self, event: dict[str, Any]) -> None:
        self.sent.append(event)
        if event["type"] == "input_audio_buffer.append":
            self.audio_sent.set()

    async def recv(self) -> Any:
        if self.events:
            return self.events.popleft()
        await asyncio.Event().wait()


class FakeConnectContext:
    def __init__(self, connection: FakeRealtimeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> FakeRealtimeConnection:
        return self.connection

    async def __aexit__(self, *_args: object) -> None:
        self.connection.exited = True


class FakeRealtime:
    def __init__(self, connection: FakeRealtimeConnection) -> None:
        self.connection = connection

    def connect(self, *, model: str) -> FakeConnectContext:
        assert model == "local"
        return FakeConnectContext(self.connection)


class FakeClient:
    def __init__(self, connection: FakeRealtimeConnection) -> None:
        self.realtime = FakeRealtime(connection)


async def wait_forever() -> None:
    await asyncio.Event().wait()


async def run_thread_inline(function: Any, *args: Any) -> Any:
    await asyncio.sleep(0)
    return function(*args)


async def test_backend_failure_cancels_tasks_and_closes_exactly_once(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FailingCaptureBackend()
    connection = FakeRealtimeConnection()
    monkeypatch.setattr(asyncio, "to_thread", run_thread_inline)

    with pytest.raises(AudioBackendOverflowError, match="capture overflow"):
        await listen_and_play_realtime(
            ListenAndPlayRealtimeArguments(aec_backend="none"),
            backend=backend,
            client=FakeClient(connection),
            stop_waiter=wait_forever,
        )

    assert connection.exited
    assert backend.close_calls == 1
    assert connection.sent[0]["type"] == "session.update"


async def test_startup_failure_closes_backend_exactly_once() -> None:
    backend = FailingStartBackend()
    connection = FakeRealtimeConnection()

    with pytest.raises(AudioBackendStartupError, match="graph startup failed"):
        await listen_and_play_realtime(
            ListenAndPlayRealtimeArguments(aec_backend="none"),
            backend=backend,
            client=FakeClient(connection),
            stop_waiter=wait_forever,
        )

    assert backend.close_calls == 1
    assert not connection.exited


class CaptureDuringPlaybackBackend(FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.capture_sent = False

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        self.read_calls += 1
        if not self.active:
            return None
        if self.capture_sent:
            return None
        self.capture_sent = True
        return b"near-end residual"

    def submit_playback(self, audio: bytes) -> None:
        super().submit_playback(audio)


def playback_events() -> list[Any]:
    return [
        SimpleNamespace(type="response.created"),
        SimpleNamespace(type="response.output_audio.delta", delta=base64.b64encode(b"tts").decode("ascii")),
    ]


async def test_mocked_realtime_sends_processed_capture_while_tts_plays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = CaptureDuringPlaybackBackend()
    connection = FakeRealtimeConnection(playback_events())
    monkeypatch.setattr(asyncio, "to_thread", run_thread_inline)

    await listen_and_play_realtime(
        ListenAndPlayRealtimeArguments(aec_backend="none"),
        backend=backend,
        client=FakeClient(connection),
        stop_waiter=connection.audio_sent.wait,
    )

    audio_events = [event for event in connection.sent if event["type"] == "input_audio_buffer.append"]
    assert base64.b64decode(audio_events[0]["audio"]) == b"near-end residual"
    assert backend.playback == [b"tts"]
    assert backend.close_calls == 1


async def test_mocked_realtime_legacy_gate_withholds_capture_during_tts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = CaptureDuringPlaybackBackend()
    connection = FakeRealtimeConnection(playback_events())
    monkeypatch.setattr(asyncio, "to_thread", run_thread_inline)

    async def stop_shortly() -> None:
        await asyncio.sleep(0.05)

    await listen_and_play_realtime(
        ListenAndPlayRealtimeArguments(aec_backend="none", block_mic_during_playback=True),
        backend=backend,
        client=FakeClient(connection),
        stop_waiter=stop_shortly,
    )

    assert not [event for event in connection.sent if event["type"] == "input_audio_buffer.append"]
    assert backend.read_calls >= 1
    assert backend.close_calls == 1
