from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from popshot_realtime.audio import (
    AudioBackendConfig,
    AudioBackendError,
    AudioDiagnostics,
    AudioDuplexBackend,
    create_audio_backend,
    resolve_aec_backend,
)


@dataclass
class ListenAndPlayRealtimeArguments:
    host: str = field(default="127.0.0.1", metadata={"help": "Realtime server host."})
    port: int = field(default=8765, metadata={"help": "Realtime server port."})
    model: str = field(default="local", metadata={"help": "Realtime model name."})
    api_key: str = field(default="test-key", metadata={"help": "OpenAI-compatible API key."})
    base_url: str | None = None
    websocket_base_url: str | None = None
    send_rate: int = 16000
    recv_rate: int = 16000
    chunk_size: int = 1024
    input_device: int | None = None
    output_device: int | None = None
    instructions: str | None = None
    voice: str | None = None
    print_json: bool = False
    block_mic_during_playback: bool = False
    vad_threshold: float = 0.6
    aec_backend: str = "auto"
    aec_doctor: bool = False
    list_audio_devices: bool = False
    max_capture_buffer_ms: int = 2000
    max_playback_buffer_ms: int = 30000
    aec_stats_interval: float = 0.0


def _make_client(args: ListenAndPlayRealtimeArguments) -> Any:
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:
        raise RuntimeError("the realtime client dependencies are missing; run make client-sync") from exc

    base_url = args.base_url or f"http://{args.host}:{args.port}/v1"
    websocket_base_url = args.websocket_base_url or f"ws://{args.host}:{args.port}/v1"
    return AsyncOpenAI(
        api_key=args.api_key,
        base_url=base_url,
        websocket_base_url=websocket_base_url,
    )


def build_session_update(args: ListenAndPlayRealtimeArguments) -> dict[str, Any]:
    if not 0 < args.vad_threshold < 1:
        raise ValueError("vad_threshold must be greater than 0 and less than 1")

    def maybe_pcm_format(rate: int) -> dict[str, Any] | None:
        # The OpenAI realtime Pydantic models only validate audio/pcm at 24 kHz.
        # The local pipeline uses 16 kHz when the format is omitted.
        if rate == 16000:
            return None
        if rate == 24000:
            return {"type": "audio/pcm", "rate": 24000}
        raise ValueError(f"Unsupported rate {rate}. Use 16000 for local PCM or 24000 for declared PCM.")

    input_cfg: dict[str, Any] = {
        "turn_detection": {
            "type": "server_vad",
            "threshold": args.vad_threshold,
            "interrupt_response": True,
        },
    }
    output_cfg: dict[str, Any] = {}
    input_format = maybe_pcm_format(args.send_rate)
    output_format = maybe_pcm_format(args.recv_rate)
    if input_format is not None:
        input_cfg["format"] = input_format
    if output_format is not None:
        output_cfg["format"] = output_format
    if args.voice:
        output_cfg["voice"] = args.voice

    session: dict[str, Any] = {
        "type": "realtime",
        "audio": {"input": input_cfg, "output": output_cfg},
    }
    if args.instructions:
        session["instructions"] = args.instructions
    return {"type": "session.update", "session": session}


def audio_backend_config(args: ListenAndPlayRealtimeArguments) -> AudioBackendConfig:
    return AudioBackendConfig(
        send_rate=args.send_rate,
        recv_rate=args.recv_rate,
        chunk_size=args.chunk_size,
        input_device=args.input_device,
        output_device=args.output_device,
        max_capture_buffer_ms=args.max_capture_buffer_ms,
        max_playback_buffer_ms=args.max_playback_buffer_ms,
    )


def render_audio_ready(diagnostics: AudioDiagnostics) -> str:
    state = "ready" if diagnostics.running else "stopped"
    aec = "on" if diagnostics.voice_processing_enabled and not diagnostics.voice_processing_bypassed else "off"
    input_name = diagnostics.input_device_name or "default input"
    output_name = diagnostics.output_device_name or "default output"
    rate = f"{diagnostics.playback_rate / 1000:g} kHz" if diagnostics.playback_rate else "unknown rate"
    return f"AUDIO: {state} | {diagnostics.backend} | AEC {aec} | {input_name} -> {output_name} | {rate}"


def render_audio_stats(diagnostics: AudioDiagnostics) -> str:
    def queued_seconds(frames: int, rate: float) -> float:
        return frames / rate if rate else 0.0

    capture_s = queued_seconds(diagnostics.capture_queued_frames, diagnostics.capture_rate)
    playback_s = queued_seconds(diagnostics.playback_queued_frames, diagnostics.playback_rate)
    return (
        f"AUDIO_STATS: capture={capture_s:.2f}s playback={playback_s:.2f}s "
        f"processing={diagnostics.processing_queued_frames}f delay={diagnostics.stream_delay_ms:.0f}ms "
        f"overflows={diagnostics.capture_overflows}/{diagnostics.playback_overflows} "
        f"underruns={diagnostics.playback_underruns} restarts={diagnostics.graph_restarts} "
        f"route_changes={diagnostics.route_changes} aec_frames="
        f"{diagnostics.aec_render_frames}/{diagnostics.aec_capture_frames}"
    )


class RealtimeAudioController:
    """Owns playback epochs and the optional post-capture mic gate."""

    def __init__(
        self,
        backend: AudioDuplexBackend,
        *,
        recv_rate: int,
        block_mic_during_playback: bool,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.backend = backend
        self.recv_rate = recv_rate
        self.block_mic_during_playback = block_mic_during_playback
        self._monotonic = monotonic
        self._speaker_active_until = 0.0
        self._accept_playback = False

    def response_created(self) -> None:
        self._accept_playback = True

    def speech_started(self) -> None:
        self._accept_playback = False
        self.clear_playback()

    def response_done(self, *, cancelled: bool) -> None:
        self._accept_playback = False
        if cancelled:
            self.clear_playback()

    def submit_playback(self, audio: bytes) -> bool:
        if not self._accept_playback:
            return False
        self.backend.submit_playback(audio)
        duration = len(audio) / (2 * self.recv_rate)
        now = self._monotonic()
        estimated_audio_end = max(now, self._speaker_active_until - 0.15) + duration
        self._speaker_active_until = estimated_audio_end + 0.15
        return True

    def clear_playback(self) -> None:
        self._speaker_active_until = 0.0
        self.backend.clear_playback()

    def read_capture(self, timeout: float = 0.1) -> bytes | None:
        # Always drain capture so the native VoiceProcessingIO graph remains live
        # and adapted even when the legacy mic-blocking fallback is selected.
        audio = self.backend.read_capture(timeout)
        if audio is None:
            return None
        if self.block_mic_during_playback and (
            self.backend.playback_active() or self._monotonic() < self._speaker_active_until
        ):
            return None
        return audio


async def listen_and_play_realtime(
    args: ListenAndPlayRealtimeArguments,
    *,
    backend: AudioDuplexBackend | None = None,
    client: Any | None = None,
    stop_waiter: Callable[[], Awaitable[None]] | None = None,
) -> None:
    resolved = resolve_aec_backend(args.aec_backend)  # type: ignore[arg-type]
    audio = backend or create_audio_backend(resolved, audio_backend_config(args))
    controller = RealtimeAudioController(
        audio,
        recv_rate=args.recv_rate,
        block_mic_during_playback=args.block_mic_during_playback,
    )
    stop_requested = False
    partial_user_text = ""
    live_user_width = 0
    saw_user_speech = False

    def render_live_user_text(text: str, final: bool = False) -> None:
        nonlocal live_user_width
        line = f"USER: {text}"
        padded = line + (" " * max(0, live_user_width - len(line)))
        if final:
            print(f"\r{padded}", flush=True)
            live_user_width = 0
        else:
            print(f"\r{padded}", end="", flush=True)
            live_user_width = len(line)

    def clear_live_user_text() -> None:
        nonlocal live_user_width
        if live_user_width:
            print("\r" + (" " * live_user_width) + "\r", end="", flush=True)
            live_user_width = 0

    async def send_audio(conn: Any) -> None:
        while not stop_requested:
            chunk = await asyncio.to_thread(controller.read_capture, 0.1)
            if chunk is None:
                continue
            await conn.send(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(chunk).decode("ascii"),
                }
            )

    async def receive_events(conn: Any) -> None:
        nonlocal partial_user_text, saw_user_speech
        while not stop_requested:
            event = await conn.recv()
            if args.print_json:
                try:
                    print(f"EVENT: {event.model_dump_json()}", flush=True)
                except Exception:
                    print(f"EVENT: {event}", flush=True)

            if event.type == "session.created":
                print("Connected.", flush=True)
            elif event.type == "input_audio_buffer.speech_started":
                controller.speech_started()
                partial_user_text = ""
                if saw_user_speech:
                    print("", flush=True)
                saw_user_speech = True
            elif event.type == "input_audio_buffer.speech_stopped":
                pass
            elif event.type == "conversation.item.input_audio_transcription.delta":
                partial_user_text = event.delta.strip()
                if partial_user_text:
                    render_live_user_text(partial_user_text)
            elif event.type == "conversation.item.input_audio_transcription.completed":
                partial_user_text = ""
                render_live_user_text(event.transcript.strip(), final=True)
            elif event.type == "response.created":
                controller.response_created()
                clear_live_user_text()
                print("ASSISTANT: <response started>", flush=True)
            elif event.type == "response.output_audio.delta":
                controller.submit_playback(base64.b64decode(event.delta))
            elif event.type == "response.output_audio.done":
                print("ASSISTANT: <audio done>", flush=True)
            elif event.type == "response.output_audio_transcript.done":
                print(f"ASSISTANT: {event.transcript}", flush=True)
            elif event.type == "response.function_call_arguments.done":
                print(
                    f"TOOL: {event.name} call_id={event.call_id} arguments={event.arguments}",
                    flush=True,
                )
            elif event.type == "response.done":
                cancelled = event.response.status == "cancelled"
                controller.response_done(cancelled=cancelled)
                print(f"ASSISTANT: <response {event.response.status}>", flush=True)
            elif event.type == "error":
                clear_live_user_text()
                print(f"ERROR: {event.error.type}: {event.error.message}", flush=True)
            else:
                clear_live_user_text()
                print(f"EVENT: {event.type}", flush=True)

    async def wait_for_stop() -> None:
        if stop_waiter is not None:
            await stop_waiter()
        else:
            print("Press Enter to stop...", flush=True)
            loop = asyncio.get_running_loop()
            ready = loop.create_future()
            descriptor = sys.stdin.fileno()

            def mark_ready() -> None:
                if not ready.done():
                    ready.set_result(None)

            loop.add_reader(descriptor, mark_ready)
            try:
                await ready
                sys.stdin.readline()
            finally:
                loop.remove_reader(descriptor)

    async def report_diagnostics() -> None:
        while not stop_requested:
            await asyncio.sleep(args.aec_stats_interval)
            print(render_audio_stats(audio.diagnostics()), flush=True)

    try:
        realtime_client = client or _make_client(args)
        audio.start()
        print(render_audio_ready(audio.diagnostics()), flush=True)
        async with realtime_client.realtime.connect(model=args.model) as conn:
            await conn.send(build_session_update(args))
            sender_task = asyncio.create_task(send_audio(conn))
            tasks = {sender_task, asyncio.create_task(receive_events(conn)), asyncio.create_task(wait_for_stop())}
            if args.aec_stats_interval > 0:
                tasks.add(asyncio.create_task(report_diagnostics()))

            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            stop_requested = True
            # Let a pending capture read return naturally before closing the
            # native handle. Cancelling asyncio.to_thread does not stop its
            # worker and could otherwise race destroy against the C call.
            for task in pending - {sender_task}:
                task.cancel()
            await asyncio.gather(*(pending - {sender_task}), return_exceptions=True)
            if sender_task in pending:
                try:
                    await asyncio.wait_for(sender_task, timeout=0.5)
                except asyncio.TimeoutError:
                    sender_task.cancel()
                    await asyncio.gather(sender_task, return_exceptions=True)
            for task in done:
                if not task.cancelled() and (exc := task.exception()) is not None:
                    raise exc
    finally:
        stop_requested = True
        clear_live_user_text()
        audio.close()


def _parser() -> argparse.ArgumentParser:
    defaults = ListenAndPlayRealtimeArguments()
    parser = argparse.ArgumentParser(description="Talk to the local OpenAI-compatible realtime speech pipeline.")
    parser.add_argument("--host", default=defaults.host)
    parser.add_argument("--port", type=int, default=defaults.port)
    parser.add_argument("--model", default=defaults.model)
    parser.add_argument("--api-key", default=defaults.api_key)
    parser.add_argument("--base-url", default=defaults.base_url)
    parser.add_argument("--websocket-base-url", default=defaults.websocket_base_url)
    parser.add_argument("--send-rate", type=int, default=defaults.send_rate)
    parser.add_argument("--recv-rate", type=int, default=defaults.recv_rate)
    parser.add_argument("--chunk-size", type=int, default=defaults.chunk_size)
    parser.add_argument("--input-device", type=int, default=defaults.input_device)
    parser.add_argument("--output-device", type=int, default=defaults.output_device)
    parser.add_argument("--instructions", default=defaults.instructions)
    parser.add_argument(
        "--voice",
        default=defaults.voice,
        help="session.audio.output.voice (Kokoro id like bm_fable, or OpenAI name like marin)",
    )
    parser.add_argument("--print-json", action="store_true", default=defaults.print_json)
    parser.add_argument(
        "--block-mic-during-playback",
        action="store_true",
        default=defaults.block_mic_during_playback,
        help="Withhold captured audio during playback; explicit fallback that prevents barge-in.",
    )
    parser.add_argument(
        "--vad-threshold",
        type=float,
        default=defaults.vad_threshold,
        help="Silero speech-confidence threshold in (0, 1); higher is less sensitive and affects all turns",
    )
    parser.add_argument(
        "--aec-backend",
        choices=("auto", "coreaudio", "webrtc", "none"),
        default=defaults.aec_backend,
        help=(
            "auto uses CoreAudio voice processing on Apple Silicon or WebRTC APM on Linux x86_64; "
            "it never silently downgrades"
        ),
    )
    parser.add_argument("--aec-doctor", action="store_true", help="probe the selected AEC graph without networking")
    parser.add_argument("--list-audio-devices", action="store_true", help="list devices for the selected backend")
    parser.add_argument(
        "--max-capture-buffer-ms", type=int, default=defaults.max_capture_buffer_ms, help="bounded capture queue"
    )
    parser.add_argument(
        "--max-playback-buffer-ms", type=int, default=defaults.max_playback_buffer_ms, help="bounded playback queue"
    )
    parser.add_argument(
        "--aec-stats-interval",
        type=float,
        default=defaults.aec_stats_interval,
        help="print non-audio diagnostics every N seconds; 0 disables",
    )
    return parser


def _arguments(namespace: argparse.Namespace) -> ListenAndPlayRealtimeArguments:
    return ListenAndPlayRealtimeArguments(**vars(namespace))


def run_aec_doctor(args: ListenAndPlayRealtimeArguments) -> int:
    resolved = resolve_aec_backend(args.aec_backend)  # type: ignore[arg-type]
    if resolved not in {"coreaudio", "webrtc"}:
        raise AudioBackendError("AEC doctor requires an AEC backend; select --aec-backend coreaudio or webrtc")
    if resolved == "webrtc":
        from popshot_realtime.audio.webrtc import verify_native_library

        verify_native_library()
    audio = create_audio_backend(resolved, audio_backend_config(args))
    try:
        audio.start()
        probe_frames = args.recv_rate * 3 // 2 if resolved == "coreaudio" else args.recv_rate // 2
        audio.submit_playback(b"\0\0" * probe_frames)
        time.sleep(0.75 if resolved == "coreaudio" else 0.25)
        probe_diagnostics = audio.diagnostics()
        if not probe_diagnostics.running:
            if resolved == "coreaudio":
                raise AudioBackendError("CoreAudio graph stopped during its VoiceProcessingIO startup transition")
            raise AudioBackendError("WebRTC duplex graph stopped during its startup transition")
        if probe_diagnostics.playback_queued_frames >= probe_frames:
            if resolved == "coreaudio":
                raise AudioBackendError("CoreAudio graph started but did not consume the silent playback probe")
            raise AudioBackendError("WebRTC duplex graph started but did not consume the silent playback probe")
        audio.clear_playback()
        time.sleep(0.05)
        # Exercise capture so a fatal route/configuration event is surfaced
        # instead of reporting a graph that cannot deliver audio.
        audio.read_capture(0.05)
        diagnostics = audio.diagnostics()
        if not diagnostics.voice_processing_enabled or diagnostics.voice_processing_bypassed:
            if resolved == "coreaudio":
                raise AudioBackendError("CoreAudio graph started without active voice processing")
            raise AudioBackendError("WebRTC graph started without active voice processing")
        if resolved == "webrtc" and (
            diagnostics.aec_render_frames == 0
            or diagnostics.aec_capture_frames == 0
            or diagnostics.aec_delay_updates == 0
        ):
            raise AudioBackendError("WebRTC APM graph did not process render, capture, and stream-delay frames")
        print(json.dumps(diagnostics.to_dict(), indent=2, sort_keys=True))
    finally:
        audio.close()
    return 0


def list_audio_devices(args: ListenAndPlayRealtimeArguments) -> int:
    resolved = resolve_aec_backend(args.aec_backend)  # type: ignore[arg-type]
    if resolved == "coreaudio":
        from popshot_realtime.audio.coreaudio import coreaudio_device_report

        print(coreaudio_device_report())
    else:
        from popshot_realtime.audio.sounddevice_backend import list_sounddevice_devices

        print(list_sounddevice_devices())
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _arguments(_parser().parse_args(argv))
    try:
        # Validate the audio configuration for diagnostics as well as live use.
        audio_backend_config(args)
        if not 0 < args.vad_threshold < 1:
            raise ValueError("vad_threshold must be greater than 0 and less than 1")
        if args.aec_stats_interval < 0:
            raise ValueError("aec_stats_interval cannot be negative")
        if args.list_audio_devices:
            return list_audio_devices(args)
        if args.aec_doctor:
            return run_aec_doctor(args)
        asyncio.run(listen_and_play_realtime(args))
    except KeyboardInterrupt:
        return 0
    except (AudioBackendError, OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
