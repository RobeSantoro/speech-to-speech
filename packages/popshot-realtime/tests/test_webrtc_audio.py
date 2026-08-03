from __future__ import annotations

import sys
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from popshot_realtime.audio import (
    AudioBackendConfig,
    AudioBackendOverflowError,
    AudioBackendStartupError,
    AudioStreamTiming,
    resolve_aec_backend,
)
from popshot_realtime.audio.sounddevice_backend import SoundDeviceBackend
from popshot_realtime.audio.webrtc import (
    PCM16FrameFramer,
    WebRTCAECStatistics,
    WebRTCAudioProcessor,
    _AudioEvent,
    _NativeLibrary,
)


class FakeEngine:
    def __init__(self, capture_rate: int = 16000, render_rate: int = 16000) -> None:
        self.capture_rate = capture_rate
        self.render_rate = render_rate
        self.calls: list[tuple[str, int | bytes]] = []
        self.capture_frames = 0
        self.render_frames = 0
        self.last_delay = 0
        self.close_calls = 0

    def process_render(self, frame: bytes) -> None:
        self.calls.append(("render", frame))
        self.render_frames += 1

    def process_capture(self, frame: bytes, stream_delay_ms: int) -> bytes:
        self.calls.append(("capture", stream_delay_ms))
        self.capture_frames += 1
        self.last_delay = stream_delay_ms
        return frame

    def statistics(self) -> WebRTCAECStatistics:
        return WebRTCAECStatistics(
            capture_rate=self.capture_rate,
            render_rate=self.render_rate,
            capture_frame_samples=self.capture_rate // 100,
            render_frame_samples=self.render_rate // 100,
            capture_frames=self.capture_frames,
            render_frames=self.render_frames,
            delay_updates=self.capture_frames,
            stream_delay_ms=self.last_delay,
        )

    def close(self) -> None:
        self.close_calls += 1


class FakeProcessor:
    def __init__(self) -> None:
        self.render: list[tuple[bytes, int]] = []
        self.capture: list[bytes] = []
        self.clears: list[int] = []
        self.configure_calls: list[tuple[float, float]] = []
        self.start_calls = 0
        self.close_calls = 0

    def start(self) -> None:
        self.start_calls += 1

    def configure_stream(self, *, input_latency_ms: float, output_latency_ms: float) -> None:
        self.configure_calls.append((input_latency_ms, output_latency_ms))

    def submit_render(self, audio: bytes, timing: AudioStreamTiming, playback_epoch: int) -> None:
        self.render.append((audio, playback_epoch))

    def submit_capture(self, audio: bytes, timing: AudioStreamTiming) -> None:
        self.capture.append(audio)

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        return self.capture.pop(0) if self.capture else None

    def playback_cleared(self, playback_epoch: int) -> None:
        self.clears.append(playback_epoch)

    def diagnostics(self) -> Any:
        raise AssertionError("not needed by this test")

    def close(self) -> None:
        self.close_calls += 1


@pytest.mark.parametrize("rate", [16000, 24000])
def test_ten_ms_framing_across_arbitrary_callback_sizes(rate: int) -> None:
    framer = PCM16FrameFramer(rate)
    source = bytes((index % 251 for index in range((rate // 100 * 3 + 17) * 2)))
    chunks = [source[:74], source[74:512], source[512:1000], source[1000:]]
    frames = [frame for chunk in chunks for frame in framer.push(chunk)]
    frame_bytes = rate // 100 * 2
    assert [len(frame) for frame in frames] == [frame_bytes] * 3
    assert b"".join(frames) == source[: frame_bytes * 3]
    assert framer.pending_samples == 17


def test_render_precedes_capture_and_portaudio_delay_is_updated() -> None:
    engine = FakeEngine()
    times = iter([10.0, 10.01])
    processor = WebRTCAudioProcessor(AudioBackendConfig(chunk_size=160), engine=engine, monotonic=lambda: next(times))
    processor.configure_stream(input_latency_ms=15.0, output_latency_ms=25.0)
    timing = AudioStreamTiming(
        callback_monotonic=9.99,
        input_adc_time=0.98,
        output_dac_time=1.03,
        current_time=1.0,
    )

    processor._process_event(_AudioEvent("render", b"\1\0" * 160, timing, 4))
    processor._process_event(_AudioEvent("capture", b"\2\0" * 160, timing))

    assert [kind for kind, _value in engine.calls] == ["render", "capture"]
    assert engine.last_delay == 60
    diagnostics = processor.diagnostics()
    assert diagnostics.device_delay_ms == pytest.approx(50.0)
    assert diagnostics.processing_delay_ms == pytest.approx(20.0)
    assert diagnostics.playback_epoch == 4
    processor.close()


def test_sounddevice_reference_uses_rendered_bytes_and_cancellation_epochs() -> None:
    processor = FakeProcessor()
    backend = SoundDeviceBackend(AudioBackendConfig(chunk_size=4), processor=processor)
    status = SimpleNamespace(input_overflow=False, output_underflow=False)

    backend.submit_playback(b"\1\0" * 4 + b"\7\0" * 4)
    first = bytearray(8)
    backend._playback_callback(first, 4, {}, status)
    backend.clear_playback()
    backend.submit_playback(b"\2\0" * 4)
    second = bytearray(8)
    backend._playback_callback(second, 4, {}, status)

    assert processor.render == [(b"\1\0" * 4, 0), (b"\2\0" * 4, 1)]
    assert processor.clears == [1]
    assert backend.diagnostics().playback_epoch == 1


def test_duplex_callback_keeps_capture_live_during_playback() -> None:
    processor = FakeProcessor()
    backend = SoundDeviceBackend(AudioBackendConfig(chunk_size=4), processor=processor)
    backend.submit_playback(b"\1\0" * 4)
    output = bytearray(8)
    backend._duplex_callback(
        b"near-end",
        output,
        4,
        {},
        SimpleNamespace(input_overflow=False, output_underflow=False),
    )
    assert processor.render == [(b"\1\0" * 4, 0)]
    assert processor.capture == [b"near-end"]


def test_processing_event_queue_overflow_is_fatal() -> None:
    engine = FakeEngine()
    processor = WebRTCAudioProcessor(
        AudioBackendConfig(chunk_size=160, max_capture_buffer_ms=100),
        engine=engine,
    )
    processor._running = True
    timing = AudioStreamTiming(callback_monotonic=0.0)
    for _ in range(processor._events.maxsize):
        processor.submit_capture(b"\0\0", timing)
    with pytest.raises(AudioBackendOverflowError, match="processing queue overflowed"):
        processor.submit_capture(b"\0\0", timing)
    processor._running = False
    processor.close()


def test_processed_capture_queue_overflow_is_fatal() -> None:
    engine = FakeEngine()
    processor = WebRTCAudioProcessor(
        AudioBackendConfig(chunk_size=160, max_capture_buffer_ms=100),
        engine=engine,
        monotonic=lambda: 1.0,
    )
    timing = AudioStreamTiming(callback_monotonic=1.0)
    event = _AudioEvent("capture", b"\0\0" * 160, timing)
    for _ in range(10):
        processor._process_event(event)
    with pytest.raises(AudioBackendOverflowError, match="processed-capture queue overflowed"):
        processor._process_event(event)
    assert processor._capture_overflows == 1
    processor.close()


@dataclass
class _FakeDefault:
    device: tuple[int, int] = (20, 20)


class _FakeRawStream:
    instances: list[_FakeRawStream] = []
    fail_start = False

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.stop_calls = 0
        self.close_calls = 0
        self.__class__.instances.append(self)

    def start(self) -> None:
        if self.fail_start:
            raise OSError("duplex start failed")

    def stop(self) -> None:
        self.stop_calls += 1

    def close(self) -> None:
        self.close_calls += 1


class _FakeSoundDevice:
    default = _FakeDefault()
    RawStream = _FakeRawStream

    @staticmethod
    def query_devices(index: int | None, direction: str) -> dict[str, object]:
        selected = 20 if index is None else index
        return {
            "name": f"{direction}-{selected}",
            "default_samplerate": 48000.0,
            "default_low_input_latency": 0.012,
            "default_low_output_latency": 0.018,
            "hostapi": 3,
        }


def test_explicit_linux_devices_are_passed_to_duplex_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeRawStream.instances.clear()
    _FakeRawStream.fail_start = False
    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSoundDevice())
    processor = FakeProcessor()
    backend = SoundDeviceBackend(
        AudioBackendConfig(input_device=7, output_device=20),
        processor=processor,
    )
    backend.start()
    try:
        stream = _FakeRawStream.instances[-1]
        assert stream.kwargs["device"] == (7, 20)
        diagnostics = backend.diagnostics()
        assert diagnostics.input_device_index == 7
        assert diagnostics.output_device_index == 20
        assert diagnostics.input_device_name == "input-7"
        assert diagnostics.output_device_name == "output-20"
        assert diagnostics.native_input_rate == 48000.0
        assert processor.configure_calls == [(12.0, 18.0)]
    finally:
        backend.close()


def test_start_failure_cleans_up_and_closed_backend_cannot_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeRawStream.instances.clear()
    _FakeRawStream.fail_start = True
    monkeypatch.setitem(sys.modules, "sounddevice", _FakeSoundDevice())
    processor = FakeProcessor()
    backend = SoundDeviceBackend(AudioBackendConfig(), processor=processor)
    with pytest.raises(AudioBackendStartupError, match="duplex start failed"):
        backend.start()
    assert processor.close_calls == 1
    backend.close()
    assert processor.close_calls == 1
    with pytest.raises(AudioBackendStartupError, match="already been closed"):
        backend.start()
    _FakeRawStream.fail_start = False


def test_processor_cleanup_is_idempotent_and_restart_after_close_fails() -> None:
    engine = FakeEngine()
    processor = WebRTCAudioProcessor(AudioBackendConfig(chunk_size=160), engine=engine)
    processor.start()
    processor.close()
    processor.close()
    assert engine.close_calls == 1
    with pytest.raises(AudioBackendStartupError, match="already been closed"):
        processor.start()


def test_missing_native_helper_has_build_command_and_explicit_fallback(tmp_path: Any) -> None:
    with pytest.raises(AudioBackendStartupError, match="make aec-linux-build.*--aec-backend none"):
        _NativeLibrary(tmp_path / "missing.so")


def test_backend_resolution_preserves_macos_and_enables_linux() -> None:
    assert resolve_aec_backend("auto", system="Darwin", machine="arm64") == "coreaudio"
    assert resolve_aec_backend("auto", system="Linux", machine="x86_64") == "webrtc"
    assert resolve_aec_backend("none", system="Linux", machine="x86_64") == "none"
    with pytest.raises(AudioBackendStartupError, match="Linux x86_64"):
        resolve_aec_backend("webrtc", system="Darwin", machine="arm64")
    with pytest.raises(AudioBackendStartupError, match="No automatic AEC backend"):
        resolve_aec_backend("auto", system="Linux", machine="aarch64")
