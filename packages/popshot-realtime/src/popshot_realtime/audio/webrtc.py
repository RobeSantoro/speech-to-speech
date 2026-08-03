from __future__ import annotations

import ctypes
import math
import os
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Callable, Literal, Protocol

from popshot_realtime.audio.base import (
    AudioBackendConfig,
    AudioBackendError,
    AudioBackendOverflowError,
    AudioBackendStartupError,
    AudioDiagnostics,
    AudioStreamTiming,
)
from popshot_realtime.audio.sounddevice_backend import SoundDeviceBackend
from popshot_realtime.config import repository_root

WEBRTC_AEC_ABI_VERSION = 1
_ERROR_SIZE = 1024


class _NativeConfig(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("capture_rate", ctypes.c_uint32),
        ("render_rate", ctypes.c_uint32),
    ]


class _NativeStats(ctypes.Structure):
    _fields_ = [
        ("abi_version", ctypes.c_uint32),
        ("enabled", ctypes.c_uint32),
        ("bypassed", ctypes.c_uint32),
        ("capture_rate", ctypes.c_uint32),
        ("render_rate", ctypes.c_uint32),
        ("capture_frame_samples", ctypes.c_uint32),
        ("render_frame_samples", ctypes.c_uint32),
        ("capture_frames", ctypes.c_uint64),
        ("render_frames", ctypes.c_uint64),
        ("delay_updates", ctypes.c_uint64),
        ("stream_delay_ms", ctypes.c_int32),
        ("delay_estimate_ms", ctypes.c_int32),
        ("echo_return_loss_db", ctypes.c_double),
        ("echo_return_loss_enhancement_db", ctypes.c_double),
        ("divergent_filter_fraction", ctypes.c_double),
        ("residual_echo_likelihood", ctypes.c_double),
        ("residual_echo_likelihood_recent_max", ctypes.c_double),
    ]


@dataclass(frozen=True)
class WebRTCAECStatistics:
    enabled: bool = True
    bypassed: bool = False
    capture_rate: int = 0
    render_rate: int = 0
    capture_frame_samples: int = 0
    render_frame_samples: int = 0
    capture_frames: int = 0
    render_frames: int = 0
    delay_updates: int = 0
    stream_delay_ms: int = 0
    delay_estimate_ms: int | None = None
    echo_return_loss_db: float | None = None
    echo_return_loss_enhancement_db: float | None = None
    divergent_filter_fraction: float | None = None
    residual_echo_likelihood: float | None = None
    residual_echo_likelihood_recent_max: float | None = None


def _optional_float(value: float) -> float | None:
    return value if math.isfinite(value) else None


def native_library_path() -> Path:
    override = os.environ.get("POPSHOT_WEBRTC_AEC_LIBRARY")
    if override:
        return Path(override).expanduser().resolve()
    return repository_root() / ".build" / "popshot-webrtc-aec" / "libpopshot_webrtc_aec.so"


class _NativeLibrary:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or native_library_path()
        if not self.path.is_file():
            raise AudioBackendStartupError(
                f"Linux WebRTC AEC helper is missing at {self.path}; run make aec-linux-build. "
                "Explicit fallback: --aec-backend none --block-mic-during-playback"
            )
        try:
            self.lib = ctypes.CDLL(str(self.path))
        except OSError as exc:
            raise AudioBackendStartupError(
                f"could not load Linux WebRTC AEC helper {self.path}: {exc}. Run make aec-linux-build"
            ) from exc
        try:
            self._configure_signatures()
            native_abi = int(self.lib.ps_webrtc_aec_abi_version())
        except AttributeError as exc:
            raise AudioBackendStartupError(
                f"invalid Linux WebRTC AEC helper {self.path}: required ABI symbols are missing. "
                "Run make aec-linux-build"
            ) from exc
        if native_abi != WEBRTC_AEC_ABI_VERSION:
            raise AudioBackendStartupError(
                f"stale Linux WebRTC AEC helper ABI {native_abi}; expected {WEBRTC_AEC_ABI_VERSION}. "
                "Run make aec-linux-build"
            )

    def _configure_signatures(self) -> None:
        lib = self.lib
        lib.ps_webrtc_aec_abi_version.argtypes = []
        lib.ps_webrtc_aec_abi_version.restype = ctypes.c_uint32
        lib.ps_webrtc_aec_create.argtypes = [ctypes.POINTER(_NativeConfig), ctypes.c_char_p, ctypes.c_size_t]
        lib.ps_webrtc_aec_create.restype = ctypes.c_void_p
        lib.ps_webrtc_aec_process_render.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int16),
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.ps_webrtc_aec_process_render.restype = ctypes.c_int
        lib.ps_webrtc_aec_process_capture.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int16),
            ctypes.POINTER(ctypes.c_int16),
            ctypes.c_size_t,
            ctypes.c_int32,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.ps_webrtc_aec_process_capture.restype = ctypes.c_int
        lib.ps_webrtc_aec_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NativeStats)]
        lib.ps_webrtc_aec_get_stats.restype = ctypes.c_int
        lib.ps_webrtc_aec_destroy.argtypes = [ctypes.c_void_p]
        lib.ps_webrtc_aec_destroy.restype = None
        lib.ps_webrtc_aec_self_test.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.ps_webrtc_aec_self_test.restype = ctypes.c_int

    def self_test(self) -> None:
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        if self.lib.ps_webrtc_aec_self_test(error, len(error)) != 0:
            raise AudioBackendStartupError(error.value.decode("utf-8", errors="replace"))


class _APMEngine(Protocol):
    def process_render(self, frame: bytes) -> None: ...

    def process_capture(self, frame: bytes, stream_delay_ms: int) -> bytes: ...

    def statistics(self) -> WebRTCAECStatistics: ...

    def close(self) -> None: ...


class WebRTCAudioProcessingEngine:
    """Thin Python owner for one native WebRTC APM instance."""

    def __init__(
        self,
        capture_rate: int,
        render_rate: int,
        *,
        library: _NativeLibrary | None = None,
    ) -> None:
        self.capture_rate = capture_rate
        self.render_rate = render_rate
        self.capture_frame_samples = capture_rate // 100
        self.render_frame_samples = render_rate // 100
        self._native = library or _NativeLibrary()
        self._handle: int | None = None
        config = _NativeConfig(
            abi_version=WEBRTC_AEC_ABI_VERSION,
            capture_rate=capture_rate,
            render_rate=render_rate,
        )
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        handle = self._native.lib.ps_webrtc_aec_create(ctypes.byref(config), error, len(error))
        if not handle:
            raise AudioBackendStartupError(
                error.value.decode("utf-8", errors="replace") or "could not create WebRTC APM"
            )
        self._handle = int(handle)

    def _require_handle(self) -> int:
        if self._handle is None:
            raise AudioBackendError("WebRTC APM engine is closed")
        return self._handle

    @staticmethod
    def _error_message(error: ctypes.Array[ctypes.c_char], fallback: str) -> str:
        return error.value.decode("utf-8", errors="replace") or fallback

    def process_render(self, frame: bytes) -> None:
        expected = self.render_frame_samples * 2
        if len(frame) != expected:
            raise ValueError(f"render frame must contain {expected} bytes (10 ms)")
        samples = (ctypes.c_int16 * self.render_frame_samples).from_buffer_copy(frame)
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        result = self._native.lib.ps_webrtc_aec_process_render(
            self._require_handle(), samples, self.render_frame_samples, error, len(error)
        )
        if result != 0:
            raise AudioBackendError(self._error_message(error, "WebRTC render processing failed"))

    def process_capture(self, frame: bytes, stream_delay_ms: int) -> bytes:
        expected = self.capture_frame_samples * 2
        if len(frame) != expected:
            raise ValueError(f"capture frame must contain {expected} bytes (10 ms)")
        input_samples = (ctypes.c_int16 * self.capture_frame_samples).from_buffer_copy(frame)
        output_samples = (ctypes.c_int16 * self.capture_frame_samples)()
        error = ctypes.create_string_buffer(_ERROR_SIZE)
        result = self._native.lib.ps_webrtc_aec_process_capture(
            self._require_handle(),
            input_samples,
            output_samples,
            self.capture_frame_samples,
            stream_delay_ms,
            error,
            len(error),
        )
        if result != 0:
            raise AudioBackendError(self._error_message(error, "WebRTC capture processing failed"))
        return ctypes.string_at(output_samples, expected)

    def statistics(self) -> WebRTCAECStatistics:
        native = _NativeStats(abi_version=WEBRTC_AEC_ABI_VERSION)
        if self._native.lib.ps_webrtc_aec_get_stats(self._require_handle(), ctypes.byref(native)) != 0:
            raise AudioBackendError("could not read WebRTC APM statistics")
        return WebRTCAECStatistics(
            enabled=bool(native.enabled),
            bypassed=bool(native.bypassed),
            capture_rate=int(native.capture_rate),
            render_rate=int(native.render_rate),
            capture_frame_samples=int(native.capture_frame_samples),
            render_frame_samples=int(native.render_frame_samples),
            capture_frames=int(native.capture_frames),
            render_frames=int(native.render_frames),
            delay_updates=int(native.delay_updates),
            stream_delay_ms=int(native.stream_delay_ms),
            delay_estimate_ms=(int(native.delay_estimate_ms) if native.delay_estimate_ms >= 0 else None),
            echo_return_loss_db=_optional_float(native.echo_return_loss_db),
            echo_return_loss_enhancement_db=_optional_float(native.echo_return_loss_enhancement_db),
            divergent_filter_fraction=_optional_float(native.divergent_filter_fraction),
            residual_echo_likelihood=_optional_float(native.residual_echo_likelihood),
            residual_echo_likelihood_recent_max=_optional_float(native.residual_echo_likelihood_recent_max),
        )

    def close(self) -> None:
        if self._handle is not None:
            self._native.lib.ps_webrtc_aec_destroy(self._handle)
            self._handle = None


class PCM16FrameFramer:
    """Turn arbitrary mono PCM16 callback payloads into exact 10 ms frames."""

    def __init__(self, sample_rate: int) -> None:
        if sample_rate not in {16000, 24000}:
            raise ValueError("WebRTC framing supports 16000 or 24000 Hz")
        self.frame_samples = sample_rate // 100
        self.frame_bytes = self.frame_samples * 2
        self._pending = bytearray()

    @property
    def pending_samples(self) -> int:
        return len(self._pending) // 2

    def push(self, audio: bytes) -> list[bytes]:
        if len(audio) % 2:
            raise ValueError("PCM16 payload must contain complete samples")
        self._pending.extend(audio)
        frames: list[bytes] = []
        while len(self._pending) >= self.frame_bytes:
            frames.append(bytes(self._pending[: self.frame_bytes]))
            del self._pending[: self.frame_bytes]
        return frames


class _StreamDelayEstimator:
    def __init__(self) -> None:
        self.input_latency_ms = 0.0
        self.output_latency_ms = 0.0
        self.last_output_device_ms = 0.0
        self.last_render_to_analysis_ms: float | None = None
        self.stream_delay_ms = 0.0
        self.device_delay_ms = 0.0
        self.processing_delay_ms = 0.0

    def configure(self, *, input_latency_ms: float, output_latency_ms: float) -> None:
        self.input_latency_ms = max(0.0, input_latency_ms)
        self.output_latency_ms = max(0.0, output_latency_ms)

    @staticmethod
    def _elapsed_ms(later: float, earlier: float) -> float:
        return (later - earlier) * 1000.0

    def render_analyzed(self, timing: AudioStreamTiming, analyzed_monotonic: float) -> None:
        callback_to_analysis = max(0.0, self._elapsed_ms(analyzed_monotonic, timing.callback_monotonic))
        if timing.current_time is not None and timing.output_dac_time is not None:
            callback_to_dac = self._elapsed_ms(timing.output_dac_time, timing.current_time)
        else:
            callback_to_dac = self.output_latency_ms
        self.last_output_device_ms = max(0.0, callback_to_dac)
        self.last_render_to_analysis_ms = callback_to_dac - callback_to_analysis

    def capture_delay(self, timing: AudioStreamTiming, processed_monotonic: float) -> int:
        callback_to_processing = max(0.0, self._elapsed_ms(processed_monotonic, timing.callback_monotonic))
        if timing.current_time is not None and timing.input_adc_time is not None:
            adc_to_callback = self._elapsed_ms(timing.current_time, timing.input_adc_time)
        else:
            adc_to_callback = self.input_latency_ms
        render_to_analysis = (
            self.last_render_to_analysis_ms if self.last_render_to_analysis_ms is not None else self.output_latency_ms
        )
        self.processing_delay_ms = callback_to_processing
        self.device_delay_ms = max(0.0, adc_to_callback) + self.last_output_device_ms
        self.stream_delay_ms = max(0.0, min(500.0, render_to_analysis + adc_to_callback + callback_to_processing))
        return round(self.stream_delay_ms)


@dataclass(frozen=True)
class _AudioEvent:
    kind: Literal["render", "capture", "clear", "stop"]
    audio: bytes
    timing: AudioStreamTiming
    playback_epoch: int = 0


class WebRTCAudioProcessor:
    """Worker-thread framer and delay-aware WebRTC APM scheduler."""

    def __init__(
        self,
        config: AudioBackendConfig,
        *,
        engine: _APMEngine | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._engine = engine or WebRTCAudioProcessingEngine(config.send_rate, config.recv_rate)
        self._monotonic = monotonic
        self._capture_framer = PCM16FrameFramer(config.send_rate)
        self._render_framer = PCM16FrameFramer(config.recv_rate)
        maximum_backlog_ms = max(100, config.max_capture_buffer_ms)
        self._events: Queue[_AudioEvent] = Queue(maxsize=max(32, maximum_backlog_ms * 2 // 10))
        self._processed: Queue[bytes] = Queue(maxsize=max(1, config.max_capture_buffer_ms // 10))
        self._delay = _StreamDelayEstimator()
        self._fatal_error: AudioBackendError | None = None
        self._capture_overflows = 0
        self._render_overflows = 0
        self._running = False
        self._closed = False
        self._worker: threading.Thread | None = None
        self._playback_epoch = 0

    def configure_stream(self, *, input_latency_ms: float, output_latency_ms: float) -> None:
        self._delay.configure(input_latency_ms=input_latency_ms, output_latency_ms=output_latency_ms)

    def start(self) -> None:
        if self._running:
            return
        if self._closed:
            raise AudioBackendStartupError("WebRTC AEC processor has already been closed")
        self._running = True
        self._worker = threading.Thread(target=self._worker_main, name="popshot-webrtc-apm", daemon=True)
        self._worker.start()

    def _put_event(self, event: _AudioEvent) -> None:
        self._raise_if_failed()
        if not self._running:
            raise AudioBackendOverflowError("WebRTC AEC processor is not running")
        try:
            self._events.put_nowait(event)
        except Full as exc:
            if event.kind == "capture":
                self._capture_overflows += 1
            else:
                self._render_overflows += 1
            error = AudioBackendOverflowError("WebRTC AEC processing queue overflowed; audio continuity was lost")
            self._fatal_error = error
            raise error from exc

    def submit_render(self, audio: bytes, timing: AudioStreamTiming, playback_epoch: int) -> None:
        self._put_event(_AudioEvent("render", audio, timing, playback_epoch))

    def submit_capture(self, audio: bytes, timing: AudioStreamTiming) -> None:
        self._put_event(_AudioEvent("capture", audio, timing))

    def playback_cleared(self, playback_epoch: int) -> None:
        self._put_event(
            _AudioEvent("clear", b"", AudioStreamTiming(callback_monotonic=self._monotonic()), playback_epoch)
        )

    def _process_event(self, event: _AudioEvent) -> None:
        if event.kind == "render":
            for frame in self._render_framer.push(event.audio):
                analyzed = self._monotonic()
                self._engine.process_render(frame)
                self._delay.render_analyzed(event.timing, analyzed)
            self._playback_epoch = event.playback_epoch
            return
        if event.kind == "capture":
            for frame in self._capture_framer.push(event.audio):
                delay_ms = self._delay.capture_delay(event.timing, self._monotonic())
                processed = self._engine.process_capture(frame, delay_ms)
                try:
                    self._processed.put_nowait(processed)
                except Full as exc:
                    self._capture_overflows += 1
                    raise AudioBackendOverflowError(
                        "WebRTC AEC processed-capture queue overflowed; captured user audio was lost"
                    ) from exc
            return
        if event.kind == "clear":
            # Render already consumed by PortAudio remains a valid echo
            # reference. The epoch boundary only invalidates unconsumed TTS in
            # SoundDeviceBackend's playback queue.
            self._playback_epoch = event.playback_epoch

    def _worker_main(self) -> None:
        try:
            while True:
                event = self._events.get()
                if event.kind == "stop":
                    break
                self._process_event(event)
        except AudioBackendError as exc:
            self._fatal_error = exc
        except Exception as exc:  # pragma: no cover - defensive native boundary
            self._fatal_error = AudioBackendError(f"WebRTC AEC worker failed: {exc}")
        finally:
            self._running = False

    def _raise_if_failed(self) -> None:
        if self._fatal_error is not None:
            raise self._fatal_error

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        self._raise_if_failed()
        try:
            first = self._processed.get(timeout=timeout)
        except Empty:
            self._raise_if_failed()
            return None
        chunks = [first]
        samples = len(first) // 2
        while samples < self.config.chunk_size:
            try:
                chunk = self._processed.get_nowait()
            except Empty:
                break
            if samples + len(chunk) // 2 > self.config.chunk_size:
                # A 10 ms frame is never split. This can exceed chunk_size only
                # when callers choose a smaller-than-10-ms chunk size.
                self._processed.put_nowait(chunk)
                break
            chunks.append(chunk)
            samples += len(chunk) // 2
        self._raise_if_failed()
        return b"".join(chunks)

    @staticmethod
    def _queued_audio_frames(queue: Queue[_AudioEvent] | Queue[bytes]) -> int:
        with queue.mutex:
            return sum(
                len(item.audio) // 2 if isinstance(item, _AudioEvent) else len(item) // 2 for item in queue.queue
            )

    def diagnostics(self) -> AudioDiagnostics:
        stats = self._engine.statistics()
        return AudioDiagnostics(
            backend="webrtc-audio-processing",
            running=self._running,
            voice_processing_enabled=stats.enabled,
            voice_processing_bypassed=stats.bypassed,
            capture_rate=float(self.config.send_rate),
            playback_rate=float(self.config.recv_rate),
            capture_queued_frames=self._queued_audio_frames(self._processed),
            processing_queued_frames=self._queued_audio_frames(self._events),
            capture_overflows=self._capture_overflows,
            playback_overflows=self._render_overflows,
            playback_epoch=self._playback_epoch,
            stream_delay_ms=float(stats.stream_delay_ms),
            device_delay_ms=self._delay.device_delay_ms,
            processing_delay_ms=self._delay.processing_delay_ms,
            aec_render_frames=stats.render_frames,
            aec_capture_frames=stats.capture_frames,
            aec_delay_updates=stats.delay_updates,
            aec_delay_estimate_ms=stats.delay_estimate_ms,
            aec_echo_return_loss_db=stats.echo_return_loss_db,
            aec_echo_return_loss_enhancement_db=stats.echo_return_loss_enhancement_db,
            aec_divergent_filter_fraction=stats.divergent_filter_fraction,
            aec_residual_echo_likelihood=stats.residual_echo_likelihood,
            aec_residual_echo_likelihood_recent_max=stats.residual_echo_likelihood_recent_max,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._running:
            stop = _AudioEvent("stop", b"", AudioStreamTiming(callback_monotonic=self._monotonic()))
            try:
                self._events.put_nowait(stop)
            except Full:
                # The worker will drain a slot; this is outside the realtime
                # callback and is bounded by the normal audio backlog limit.
                self._events.put(stop, timeout=0.5)
        if self._worker is not None:
            self._worker.join(timeout=1.0)
        self._running = False
        self._engine.close()


class WebRTCAudioProcessingBackend:
    """Linux sounddevice duplex graph with WebRTC APM capture processing."""

    def __init__(
        self,
        config: AudioBackendConfig,
        *,
        library: _NativeLibrary | None = None,
        processor: WebRTCAudioProcessor | None = None,
    ) -> None:
        self.config = config
        self._processor = processor or WebRTCAudioProcessor(
            config,
            engine=WebRTCAudioProcessingEngine(config.send_rate, config.recv_rate, library=library),
        )
        self._audio = SoundDeviceBackend(config, processor=self._processor)

    def start(self) -> None:
        self._audio.start()

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        return self._audio.read_capture(timeout)

    def submit_playback(self, audio: bytes) -> None:
        self._audio.submit_playback(audio)

    def clear_playback(self) -> None:
        self._audio.clear_playback()

    def playback_active(self) -> bool:
        return self._audio.playback_active()

    def diagnostics(self) -> AudioDiagnostics:
        device = self._audio.diagnostics()
        processing = self._processor.diagnostics()
        return replace(
            device,
            backend=processing.backend,
            running=device.running and processing.running,
            voice_processing_enabled=processing.voice_processing_enabled,
            voice_processing_bypassed=processing.voice_processing_bypassed,
            capture_queued_frames=processing.capture_queued_frames,
            processing_queued_frames=processing.processing_queued_frames,
            capture_overflows=device.capture_overflows + processing.capture_overflows,
            playback_overflows=device.playback_overflows + processing.playback_overflows,
            playback_epoch=max(device.playback_epoch, processing.playback_epoch),
            stream_delay_ms=processing.stream_delay_ms,
            device_delay_ms=processing.device_delay_ms,
            processing_delay_ms=processing.processing_delay_ms,
            aec_render_frames=processing.aec_render_frames,
            aec_capture_frames=processing.aec_capture_frames,
            aec_delay_updates=processing.aec_delay_updates,
            aec_delay_estimate_ms=processing.aec_delay_estimate_ms,
            aec_echo_return_loss_db=processing.aec_echo_return_loss_db,
            aec_echo_return_loss_enhancement_db=processing.aec_echo_return_loss_enhancement_db,
            aec_divergent_filter_fraction=processing.aec_divergent_filter_fraction,
            aec_residual_echo_likelihood=processing.aec_residual_echo_likelihood,
            aec_residual_echo_likelihood_recent_max=processing.aec_residual_echo_likelihood_recent_max,
        )

    def close(self) -> None:
        self._audio.close()


def verify_native_library() -> WebRTCAECStatistics:
    library = _NativeLibrary()
    library.self_test()
    engine = WebRTCAudioProcessingEngine(16000, 16000, library=library)
    try:
        engine.process_render(b"\0\0" * 160)
        engine.process_capture(b"\0\0" * 160, 40)
        return engine.statistics()
    finally:
        engine.close()
