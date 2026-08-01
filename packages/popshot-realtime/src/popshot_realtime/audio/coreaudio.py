from __future__ import annotations

import ctypes
import json
import os
import warnings
from pathlib import Path

from popshot_realtime.audio.base import (
    AudioBackendConfig,
    AudioBackendError,
    AudioBackendOverflowError,
    AudioBackendPermissionError,
    AudioBackendRouteChangedError,
    AudioBackendStartupError,
    AudioBackendTopologyError,
    AudioDiagnostics,
)
from popshot_realtime.config import repository_root

AEC_ABI_VERSION = 1
_ERROR_SIZE = 1024
_NAME_SIZE = 256


class _NativeConfig(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("capture_rate", ctypes.c_uint32),
        ("playback_rate", ctypes.c_uint32),
        ("capture_capacity_frames", ctypes.c_uint32),
        ("playback_capacity_frames", ctypes.c_uint32),
    ]


class _NativeDiagnostics(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("running", ctypes.c_uint32),
        ("voice_processing_enabled", ctypes.c_uint32),
        ("voice_processing_bypassed", ctypes.c_uint32),
        ("agc_enabled", ctypes.c_uint32),
        ("capture_rate", ctypes.c_double),
        ("playback_rate", ctypes.c_double),
        ("native_input_rate", ctypes.c_double),
        ("native_output_rate", ctypes.c_double),
        ("input_latency_ms", ctypes.c_double),
        ("output_latency_ms", ctypes.c_double),
        ("io_buffer_frames", ctypes.c_uint32),
        ("capture_queued_frames", ctypes.c_uint32),
        ("playback_queued_frames", ctypes.c_uint32),
        ("capture_overflows", ctypes.c_uint64),
        ("playback_overflows", ctypes.c_uint64),
        ("playback_underruns", ctypes.c_uint64),
        ("graph_restarts", ctypes.c_uint64),
        ("route_changes", ctypes.c_uint64),
        ("input_device_name", ctypes.c_char * _NAME_SIZE),
        ("input_device_uid", ctypes.c_char * _NAME_SIZE),
        ("output_device_name", ctypes.c_char * _NAME_SIZE),
        ("output_device_uid", ctypes.c_char * _NAME_SIZE),
    ]


def native_library_path() -> Path:
    override = os.environ.get("POPSHOT_AEC_LIBRARY")
    if override:
        return Path(override).expanduser().resolve()
    return repository_root() / ".build" / "popshot-aec" / "libpopshot_coreaudio_aec.dylib"


def _decode(value: ctypes.Array[ctypes.c_char]) -> str:
    return bytes(value).split(b"\0", 1)[0].decode("utf-8", errors="replace")


class _NativeLibrary:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or native_library_path()
        if not self.path.is_file():
            raise AudioBackendStartupError(
                f"CoreAudio AEC helper is missing at {self.path}; run make aec-build. "
                "Fallback: --aec-backend none --block-mic-during-playback"
            )
        try:
            self.lib = ctypes.CDLL(str(self.path))
        except OSError as exc:
            raise AudioBackendStartupError(f"could not load CoreAudio AEC helper {self.path}: {exc}") from exc
        self._configure_signatures()
        native_abi = int(self.lib.ps_aec_abi_version())
        if native_abi != AEC_ABI_VERSION:
            raise AudioBackendStartupError(
                f"stale CoreAudio AEC helper ABI {native_abi}; expected {AEC_ABI_VERSION}. Run make aec-build"
            )

    def _configure_signatures(self) -> None:
        lib = self.lib
        lib.ps_aec_abi_version.argtypes = []
        lib.ps_aec_abi_version.restype = ctypes.c_uint32
        lib.ps_aec_create.argtypes = [
            ctypes.POINTER(_NativeConfig),
            ctypes.POINTER(_NativeDiagnostics),
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.ps_aec_create.restype = ctypes.c_void_p
        lib.ps_aec_start.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.ps_aec_start.restype = ctypes.c_int
        lib.ps_aec_write_playback.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int16),
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.ps_aec_write_playback.restype = ctypes.c_int
        lib.ps_aec_read_capture.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int16),
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.ps_aec_read_capture.restype = ctypes.c_int
        lib.ps_aec_clear_playback.argtypes = [ctypes.c_void_p]
        lib.ps_aec_clear_playback.restype = None
        lib.ps_aec_get_diagnostics.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NativeDiagnostics)]
        lib.ps_aec_get_diagnostics.restype = ctypes.c_int
        lib.ps_aec_stop.argtypes = [ctypes.c_void_p]
        lib.ps_aec_stop.restype = None
        lib.ps_aec_destroy.argtypes = [ctypes.c_void_p]
        lib.ps_aec_destroy.restype = None
        lib.ps_aec_device_report.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.ps_aec_device_report.restype = ctypes.c_size_t
        lib.ps_aec_self_test.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.ps_aec_self_test.restype = ctypes.c_int

    def device_report(self) -> str:
        required = int(self.lib.ps_aec_device_report(None, 0))
        if required <= 1:
            return "No CoreAudio devices found."
        buffer = ctypes.create_string_buffer(required)
        self.lib.ps_aec_device_report(buffer, len(buffer))
        return buffer.value.decode("utf-8", errors="replace")

    def self_test(self) -> None:
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        if self.lib.ps_aec_self_test(error, len(error)) != 0:
            raise AudioBackendStartupError(error.value.decode("utf-8", errors="replace"))


class CoreAudioVoiceProcessingBackend:
    def __init__(self, config: AudioBackendConfig, *, library: _NativeLibrary | None = None) -> None:
        self.config = config
        self._native = library or _NativeLibrary()
        self._handle: int | None = None
        self._closed = False
        self._running = False
        self._playback_capacity_frames = config.recv_rate * config.max_playback_buffer_ms // 1000
        self._playback_high_water_warned = False
        native_config = _NativeConfig(
            abi_version=AEC_ABI_VERSION,
            capture_rate=config.send_rate,
            playback_rate=config.recv_rate,
            capture_capacity_frames=config.send_rate * config.max_capture_buffer_ms // 1000,
            playback_capacity_frames=config.recv_rate * config.max_playback_buffer_ms // 1000,
        )
        diagnostics = _NativeDiagnostics()
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        handle = self._native.lib.ps_aec_create(
            ctypes.byref(native_config), ctypes.byref(diagnostics), error, len(error)
        )
        if not handle:
            self._raise_native_error(error.value.decode("utf-8", errors="replace"))
        self._handle = int(handle)

    @staticmethod
    def _raise_native_error(message: str) -> None:
        normalized = message.lower()
        if "permission" in normalized or "microphone access" in normalized:
            raise AudioBackendPermissionError(
                f"{message}. Enable access in System Settings > Privacy & Security > Microphone and restart the host. "
                "Fallback: --aec-backend none --block-mic-during-playback"
            )
        if "topology" in normalized or "device" in normalized or "format" in normalized:
            raise AudioBackendTopologyError(
                f"{message}. CoreAudio AEC uses the current macOS default input/output pair. "
                "Fallback: --aec-backend none --block-mic-during-playback"
            )
        if "overflow" in normalized:
            raise AudioBackendOverflowError(message)
        if "route changed" in normalized:
            raise AudioBackendRouteChangedError(f"{message}. Fallback: --aec-backend none --block-mic-during-playback")
        raise AudioBackendError(
            f"{message or 'unknown CoreAudio AEC failure'}. Fallback: --aec-backend none --block-mic-during-playback"
        )

    def _require_handle(self) -> int:
        if self._handle is None:
            raise AudioBackendError("CoreAudio AEC backend is closed")
        return self._handle

    def start(self) -> None:
        if self._running:
            return
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        if self._native.lib.ps_aec_start(self._require_handle(), error, len(error)) != 0:
            self._raise_native_error(error.value.decode("utf-8", errors="replace"))
        self._running = True

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        capacity = self.config.chunk_size
        samples = (ctypes.c_int16 * capacity)()
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        frames = self._native.lib.ps_aec_read_capture(
            self._require_handle(), samples, capacity, max(0, round(timeout * 1000)), error, len(error)
        )
        if frames < 0:
            self._raise_native_error(error.value.decode("utf-8", errors="replace"))
        if frames == 0:
            return None
        return ctypes.string_at(samples, frames * 2)

    def submit_playback(self, audio: bytes) -> None:
        if len(audio) % 2:
            raise ValueError("playback PCM16 payload must contain complete samples")
        frames = len(audio) // 2
        if frames == 0:
            return
        samples = (ctypes.c_int16 * frames).from_buffer_copy(audio)
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        if self._native.lib.ps_aec_write_playback(self._require_handle(), samples, frames, error, len(error)) != 0:
            self._raise_native_error(error.value.decode("utf-8", errors="replace"))
        queued = self.diagnostics().playback_queued_frames
        if queued >= self._playback_capacity_frames * 4 // 5 and not self._playback_high_water_warned:
            warnings.warn(
                "CoreAudio playback queue exceeded 80%; inspect the Realtime consumer before it overflows",
                RuntimeWarning,
                stacklevel=2,
            )
            self._playback_high_water_warned = True
        elif queued < self._playback_capacity_frames // 2:
            self._playback_high_water_warned = False

    def clear_playback(self) -> None:
        if self._handle is not None:
            self._native.lib.ps_aec_clear_playback(self._handle)
        self._playback_high_water_warned = False

    def playback_active(self) -> bool:
        return self.diagnostics().playback_queued_frames > 0

    def diagnostics(self) -> AudioDiagnostics:
        native = _NativeDiagnostics()
        if self._native.lib.ps_aec_get_diagnostics(self._require_handle(), ctypes.byref(native)) != 0:
            raise AudioBackendError("could not read CoreAudio AEC diagnostics")
        return AudioDiagnostics(
            backend="coreaudio-voice-processing",
            running=bool(native.running),
            voice_processing_enabled=bool(native.voice_processing_enabled),
            voice_processing_bypassed=bool(native.voice_processing_bypassed),
            agc_enabled=bool(native.agc_enabled),
            input_device_name=_decode(native.input_device_name),
            input_device_uid=_decode(native.input_device_uid),
            output_device_name=_decode(native.output_device_name),
            output_device_uid=_decode(native.output_device_uid),
            capture_rate=native.capture_rate,
            playback_rate=native.playback_rate,
            native_input_rate=native.native_input_rate,
            native_output_rate=native.native_output_rate,
            input_latency_ms=native.input_latency_ms,
            output_latency_ms=native.output_latency_ms,
            io_buffer_frames=native.io_buffer_frames,
            capture_queued_frames=native.capture_queued_frames,
            playback_queued_frames=native.playback_queued_frames,
            capture_overflows=native.capture_overflows,
            playback_overflows=native.playback_overflows,
            playback_underruns=native.playback_underruns,
            graph_restarts=native.graph_restarts,
            route_changes=native.route_changes,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._running = False
        if self._handle is not None:
            self._native.lib.ps_aec_stop(self._handle)
            self._native.lib.ps_aec_destroy(self._handle)
            self._handle = None


def coreaudio_device_report() -> str:
    return _NativeLibrary().device_report()


def verify_native_library() -> dict[str, object]:
    native = _NativeLibrary()
    native.self_test()
    return {"abi_version": AEC_ABI_VERSION, "library": str(native.path), "self_test": "passed"}


def render_diagnostics(diagnostics: AudioDiagnostics) -> str:
    return json.dumps(diagnostics.to_dict(), indent=2, sort_keys=True)
