from __future__ import annotations

import math
import warnings
from queue import Empty, Full, Queue
from threading import Lock
from typing import Any

from popshot_realtime.audio.base import (
    AudioBackendConfig,
    AudioBackendOverflowError,
    AudioBackendStartupError,
    AudioDiagnostics,
)


class SoundDeviceBackend:
    def __init__(self, config: AudioBackendConfig) -> None:
        self.config = config
        chunk_ms = 1000 * config.chunk_size / config.send_rate
        queue_chunks = max(1, math.ceil(config.max_capture_buffer_ms / chunk_ms))
        self._capture_queue: Queue[bytes] = Queue(maxsize=queue_chunks)
        self._playback = bytearray()
        self._playback_lock = Lock()
        self._max_playback_bytes = config.recv_rate * 2 * config.max_playback_buffer_ms // 1000
        self._capture_overflows = 0
        self._playback_overflows = 0
        self._playback_underruns = 0
        self._playback_high_water_warned = False
        self._fatal_error: AudioBackendOverflowError | None = None
        self._input_stream: Any = None
        self._output_stream: Any = None
        self._input_device_name = ""
        self._output_device_name = ""
        self._input_latency_ms = 0.0
        self._output_latency_ms = 0.0
        self._running = False
        self._closed = False

    def _capture_callback(self, indata: Any, _frames: int, _time_info: Any, status: Any) -> None:
        if getattr(status, "input_overflow", False):
            self._capture_overflows += 1
            self._fatal_error = AudioBackendOverflowError(
                "sounddevice reported an input overflow; captured user audio was lost"
            )
            return
        try:
            self._capture_queue.put_nowait(bytes(indata))
        except Full:
            self._capture_overflows += 1
            self._fatal_error = AudioBackendOverflowError(
                "sounddevice capture queue overflowed; increase --max-capture-buffer-ms or fix the stalled connection"
            )

    def _playback_callback(self, outdata: Any, _frames: int, _time_info: Any, status: Any) -> None:
        if getattr(status, "output_underflow", False):
            self._playback_underruns += 1
        needed = len(outdata)
        with self._playback_lock:
            available = min(needed, len(self._playback))
            if available:
                outdata[:available] = self._playback[:available]
                del self._playback[:available]
            if available < needed:
                outdata[available:] = b"\x00" * (needed - available)
                self._playback_underruns += 1
            if len(self._playback) < self._max_playback_bytes // 2:
                self._playback_high_water_warned = False

    def start(self) -> None:
        if self._running:
            return
        if self._closed:
            raise AudioBackendStartupError("sounddevice backend has already been closed")
        try:
            import sounddevice as sd

            input_info = sd.query_devices(self.config.input_device, "input")
            output_info = sd.query_devices(self.config.output_device, "output")
            self._input_device_name = str(input_info["name"])
            self._output_device_name = str(output_info["name"])
            self._input_latency_ms = float(input_info["default_low_input_latency"]) * 1000
            self._output_latency_ms = float(output_info["default_low_output_latency"]) * 1000
            self._input_stream = sd.RawInputStream(
                samplerate=self.config.send_rate,
                channels=1,
                dtype="int16",
                blocksize=self.config.chunk_size,
                callback=self._capture_callback,
                device=self.config.input_device,
            )
            self._output_stream = sd.RawOutputStream(
                samplerate=self.config.recv_rate,
                channels=1,
                dtype="int16",
                blocksize=self.config.chunk_size,
                callback=self._playback_callback,
                device=self.config.output_device,
            )
            self._input_stream.start()
            self._output_stream.start()
        except Exception as exc:
            self.close()
            raise AudioBackendStartupError(f"could not start sounddevice duplex audio: {exc}") from exc
        self._running = True

    def _raise_if_failed(self) -> None:
        if self._fatal_error is not None:
            raise self._fatal_error

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        self._raise_if_failed()
        try:
            chunk = self._capture_queue.get(timeout=timeout)
        except Empty:
            self._raise_if_failed()
            return None
        self._raise_if_failed()
        return chunk

    def submit_playback(self, audio: bytes) -> None:
        self._raise_if_failed()
        if len(audio) % 2:
            raise ValueError("playback PCM16 payload must contain complete samples")
        with self._playback_lock:
            if len(self._playback) + len(audio) > self._max_playback_bytes:
                self._playback_overflows += 1
                self._fatal_error = AudioBackendOverflowError(
                    "sounddevice playback queue overflowed; increase --max-playback-buffer-ms or shorten responses"
                )
                raise self._fatal_error
            self._playback.extend(audio)
            if len(self._playback) >= self._max_playback_bytes * 4 // 5 and not self._playback_high_water_warned:
                warnings.warn(
                    "sounddevice playback queue exceeded 80%; inspect the Realtime consumer before it overflows",
                    RuntimeWarning,
                    stacklevel=2,
                )
                self._playback_high_water_warned = True

    def clear_playback(self) -> None:
        with self._playback_lock:
            self._playback.clear()
            self._playback_high_water_warned = False

    def playback_active(self) -> bool:
        with self._playback_lock:
            return bool(self._playback)

    def diagnostics(self) -> AudioDiagnostics:
        with self._playback_lock:
            playback_frames = len(self._playback) // 2
        return AudioDiagnostics(
            backend="sounddevice",
            running=self._running,
            capture_rate=float(self.config.send_rate),
            playback_rate=float(self.config.recv_rate),
            native_input_rate=float(self.config.send_rate),
            native_output_rate=float(self.config.recv_rate),
            input_device_name=self._input_device_name,
            output_device_name=self._output_device_name,
            input_latency_ms=self._input_latency_ms,
            output_latency_ms=self._output_latency_ms,
            io_buffer_frames=self.config.chunk_size,
            capture_queued_frames=self._capture_queue.qsize() * self.config.chunk_size,
            playback_queued_frames=playback_frames,
            capture_overflows=self._capture_overflows,
            playback_overflows=self._playback_overflows,
            playback_underruns=self._playback_underruns,
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._running = False
        for stream in (self._input_stream, self._output_stream):
            if stream is None:
                continue
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        self._input_stream = None
        self._output_stream = None


def list_sounddevice_devices() -> str:
    try:
        import sounddevice as sd
    except ImportError as exc:
        raise AudioBackendStartupError("sounddevice is not installed; run make client-sync") from exc
    return f"default={sd.default.device}\n{sd.query_devices()}"
