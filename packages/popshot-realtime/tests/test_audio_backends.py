from __future__ import annotations

from typing import Any

import pytest

from popshot_realtime.audio import (
    AudioBackendConfig,
    AudioBackendOverflowError,
    AudioBackendStartupError,
    AudioBackendTopologyError,
    create_audio_backend,
    resolve_aec_backend,
)
from popshot_realtime.audio.coreaudio import _NativeLibrary
from popshot_realtime.audio.sounddevice_backend import SoundDeviceBackend


def test_auto_selects_coreaudio_only_for_apple_silicon() -> None:
    assert resolve_aec_backend("auto", system="Darwin", machine="arm64") == "coreaudio"
    assert resolve_aec_backend("auto", system="Linux", machine="x86_64") == "none"


def test_explicit_coreaudio_rejects_unsupported_platform() -> None:
    with pytest.raises(AudioBackendStartupError, match="requires macOS"):
        resolve_aec_backend("coreaudio", system="Linux", machine="x86_64")


def test_coreaudio_rejects_explicit_sounddevice_indices_before_loading_native_library() -> None:
    with pytest.raises(AudioBackendTopologyError, match="default input/output pair"):
        create_audio_backend("coreaudio", AudioBackendConfig(input_device=3))


def test_missing_coreaudio_helper_fails_with_build_and_fallback_commands(tmp_path: Any) -> None:
    with pytest.raises(AudioBackendStartupError, match="make aec-build.*--aec-backend none"):
        _NativeLibrary(tmp_path / "missing.dylib")


def test_sounddevice_playback_queue_is_bounded() -> None:
    backend = SoundDeviceBackend(AudioBackendConfig(max_playback_buffer_ms=100))
    with pytest.raises(AudioBackendOverflowError, match="playback queue overflowed"):
        backend.submit_playback(b"\0" * 3202)
    assert backend.diagnostics().playback_overflows == 1


def test_sounddevice_playback_queue_warns_at_high_water() -> None:
    backend = SoundDeviceBackend(AudioBackendConfig(max_playback_buffer_ms=100))
    with pytest.warns(RuntimeWarning, match="exceeded 80%"):
        backend.submit_playback(b"\0" * 2600)


def test_sounddevice_capture_overflow_is_fatal() -> None:
    backend = SoundDeviceBackend(AudioBackendConfig(chunk_size=160, max_capture_buffer_ms=100))
    for _ in range(11):
        backend._capture_callback(b"\0" * 320, 160, None, None)  # type: ignore[attr-defined]
    with pytest.raises(AudioBackendOverflowError, match="capture queue overflowed"):
        backend.read_capture(0)


def test_sounddevice_close_is_idempotent() -> None:
    calls: list[str] = []

    class Stream:
        def stop(self) -> None:
            calls.append("stop")

        def close(self) -> None:
            calls.append("close")

    backend = SoundDeviceBackend(AudioBackendConfig())
    backend._input_stream = Stream()  # type: ignore[attr-defined]
    backend._output_stream = Stream()  # type: ignore[attr-defined]
    backend.close()
    backend.close()
    assert calls == ["stop", "close", "stop", "close"]


def test_sounddevice_callback_zero_fills_underrun() -> None:
    class Buffer(bytearray):
        pass

    backend = SoundDeviceBackend(AudioBackendConfig())
    out: Any = Buffer(8)
    backend._playback_callback(out, 4, None, None)  # type: ignore[attr-defined]
    assert bytes(out) == b"\0" * 8
    assert backend.diagnostics().playback_underruns == 1
