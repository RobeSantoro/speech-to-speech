from __future__ import annotations

import platform
from dataclasses import asdict, dataclass
from typing import Literal, Protocol, runtime_checkable

AECBackendName = Literal["auto", "coreaudio", "webrtc", "none"]
ResolvedBackendName = Literal["coreaudio", "webrtc", "none"]


class AudioBackendError(RuntimeError):
    """Base class for local duplex-audio failures."""


class AudioBackendStartupError(AudioBackendError):
    """The selected backend could not start."""


class AudioBackendTopologyError(AudioBackendError):
    """The selected devices cannot form the requested duplex route."""


class AudioBackendPermissionError(AudioBackendError):
    """Microphone access is denied."""


class AudioBackendOverflowError(AudioBackendError):
    """A bounded audio queue overflowed and audio continuity was lost."""


class AudioBackendRouteChangedError(AudioBackendError):
    """The active CoreAudio route changed and the graph must be restarted."""


@dataclass(frozen=True)
class AudioStreamTiming:
    """PortAudio timing for the first sample in one callback buffer.

    PortAudio's ADC, DAC, and current-time values use the same clock. The
    monotonic timestamp lets a worker account for time spent between the
    realtime callback and WebRTC APM processing without assuming that the
    PortAudio clock has the same epoch as ``time.monotonic()``.
    """

    callback_monotonic: float
    input_adc_time: float | None = None
    output_dac_time: float | None = None
    current_time: float | None = None


@dataclass(frozen=True)
class AudioBackendConfig:
    send_rate: int = 16000
    recv_rate: int = 16000
    chunk_size: int = 1024
    input_device: int | None = None
    output_device: int | None = None
    max_capture_buffer_ms: int = 2000
    max_playback_buffer_ms: int = 30000

    def __post_init__(self) -> None:
        if self.send_rate not in {16000, 24000}:
            raise ValueError("send_rate must be 16000 or 24000 Hz")
        if self.recv_rate not in {16000, 24000}:
            raise ValueError("recv_rate must be 16000 or 24000 Hz")
        if self.chunk_size <= 0:
            raise ValueError("chunk_size must be positive")
        if self.max_capture_buffer_ms < 100:
            raise ValueError("max_capture_buffer_ms must be at least 100")
        if self.max_playback_buffer_ms < 100:
            raise ValueError("max_playback_buffer_ms must be at least 100")


@dataclass(frozen=True)
class AudioDiagnostics:
    backend: str
    running: bool
    voice_processing_enabled: bool = False
    voice_processing_bypassed: bool = False
    agc_enabled: bool = False
    input_device_name: str = ""
    input_device_uid: str = ""
    input_device_index: int = -1
    output_device_name: str = ""
    output_device_uid: str = ""
    output_device_index: int = -1
    capture_rate: float = 0.0
    playback_rate: float = 0.0
    native_input_rate: float = 0.0
    native_output_rate: float = 0.0
    input_latency_ms: float = 0.0
    output_latency_ms: float = 0.0
    io_buffer_frames: int = 0
    capture_queued_frames: int = 0
    playback_queued_frames: int = 0
    processing_queued_frames: int = 0
    capture_overflows: int = 0
    playback_overflows: int = 0
    playback_underruns: int = 0
    graph_restarts: int = 0
    route_changes: int = 0
    playback_epoch: int = 0
    stream_delay_ms: float = 0.0
    device_delay_ms: float = 0.0
    processing_delay_ms: float = 0.0
    aec_render_frames: int = 0
    aec_capture_frames: int = 0
    aec_delay_updates: int = 0
    aec_delay_estimate_ms: int | None = None
    aec_echo_return_loss_db: float | None = None
    aec_echo_return_loss_enhancement_db: float | None = None
    aec_divergent_filter_fraction: float | None = None
    aec_residual_echo_likelihood: float | None = None
    aec_residual_echo_likelihood_recent_max: float | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@runtime_checkable
class AudioDuplexBackend(Protocol):
    def start(self) -> None: ...

    def read_capture(self, timeout: float = 0.1) -> bytes | None: ...

    def submit_playback(self, audio: bytes) -> None: ...

    def clear_playback(self) -> None: ...

    def playback_active(self) -> bool: ...

    def diagnostics(self) -> AudioDiagnostics: ...

    def close(self) -> None: ...


@runtime_checkable
class SoundDeviceDuplexProcessor(Protocol):
    """Non-blocking callback boundary for a sounddevice duplex processor."""

    def start(self) -> None: ...

    def configure_stream(self, *, input_latency_ms: float, output_latency_ms: float) -> None: ...

    def submit_render(self, audio: bytes, timing: AudioStreamTiming, playback_epoch: int) -> None: ...

    def submit_capture(self, audio: bytes, timing: AudioStreamTiming) -> None: ...

    def read_capture(self, timeout: float = 0.1) -> bytes | None: ...

    def playback_cleared(self, playback_epoch: int) -> None: ...

    def diagnostics(self) -> AudioDiagnostics: ...

    def close(self) -> None: ...


def resolve_aec_backend(
    requested: AECBackendName,
    *,
    system: str | None = None,
    machine: str | None = None,
) -> ResolvedBackendName:
    system_name = system or platform.system()
    machine_name = machine or platform.machine()
    if requested == "none":
        return "none"
    if requested == "coreaudio":
        if system_name != "Darwin" or machine_name != "arm64":
            raise AudioBackendStartupError(
                "CoreAudio AEC requires macOS on Apple Silicon. "
                "Fallback: --aec-backend none --block-mic-during-playback"
            )
        mac_version = platform.mac_ver()[0]
        if mac_version and int(mac_version.split(".", maxsplit=1)[0]) < 14:
            raise AudioBackendStartupError(
                "CoreAudio AEC requires macOS 14 or newer. Fallback: --aec-backend none --block-mic-during-playback"
            )
        return "coreaudio"
    if requested == "webrtc":
        if system_name != "Linux" or machine_name not in {"x86_64", "amd64"}:
            raise AudioBackendStartupError(
                "WebRTC AEC requires Linux x86_64. Explicit fallback: --aec-backend none --block-mic-during-playback"
            )
        return "webrtc"
    if system_name == "Darwin" and machine_name == "arm64":
        mac_version = platform.mac_ver()[0]
        if mac_version and int(mac_version.split(".", maxsplit=1)[0]) < 14:
            raise AudioBackendStartupError(
                "CoreAudio AEC requires macOS 14 or newer. Fallback: --aec-backend none --block-mic-during-playback"
            )
        return "coreaudio"
    if system_name == "Linux" and machine_name in {"x86_64", "amd64"}:
        return "webrtc"
    raise AudioBackendStartupError(
        f"No automatic AEC backend supports {system_name} {machine_name}. "
        "Select the non-AEC fallback explicitly with --aec-backend none"
    )


def create_audio_backend(name: ResolvedBackendName, config: AudioBackendConfig) -> AudioDuplexBackend:
    if name == "coreaudio":
        if config.input_device is not None or config.output_device is not None:
            raise AudioBackendTopologyError(
                "CoreAudio AEC v1 uses the current macOS default input/output pair; "
                "select defaults in System Settings, or use --aec-backend none for explicit sounddevice indices"
            )
        from popshot_realtime.audio.coreaudio import CoreAudioVoiceProcessingBackend

        return CoreAudioVoiceProcessingBackend(config)

    if name == "webrtc":
        from popshot_realtime.audio.webrtc import WebRTCAudioProcessingBackend

        return WebRTCAudioProcessingBackend(config)

    from popshot_realtime.audio.sounddevice_backend import SoundDeviceBackend

    return SoundDeviceBackend(config)
