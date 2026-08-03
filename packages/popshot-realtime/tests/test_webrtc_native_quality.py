from __future__ import annotations

import math
import random
from array import array

import pytest

from popshot_realtime.audio.quality import score_double_talk, score_echo_only
from popshot_realtime.audio.webrtc import WebRTCAudioProcessingEngine, native_library_path

SAMPLE_RATE = 16000
SECONDS = 10

pytestmark = pytest.mark.skipif(
    not native_library_path().is_file(),
    reason="build the pinned native helper with make aec-linux-build",
)


def _pcm(samples: list[float]) -> bytes:
    return array("h", (max(-32768, min(32767, round(sample))) for sample in samples)).tobytes()


def _native_fixture(delay_ms: int) -> tuple[bytes, bytes, bytes]:
    """Broadband far-end, nonlinear multipath echo, and independent near-end."""

    frames = SAMPLE_RATE * SECONDS
    random_source = random.Random(9471)
    filtered_noise = 0.0
    reference: list[float] = []
    for index in range(frames):
        filtered_noise = 0.86 * filtered_noise + 0.14 * random_source.uniform(-1.0, 1.0)
        envelope = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(2 * math.pi * index / (SAMPLE_RATE * 0.71)))
        chirp_hz = 181 + 83 * index / frames
        reference.append(
            11000 * envelope * filtered_noise + 3500 * math.sin(2 * math.pi * chirp_hz * index / SAMPLE_RATE)
        )

    delay = SAMPLE_RATE * delay_ms // 1000
    echo: list[float] = []
    for index in range(frames):
        direct = reference[index - delay] if index >= delay else 0.0
        reflection = reference[index - delay - 137] if index >= delay + 137 else 0.0
        time_varying_gain = 0.55 + 0.10 * math.sin(2 * math.pi * index / (SAMPLE_RATE * 1.7))
        linear_echo = direct * time_varying_gain + reflection * 0.17
        echo.append(math.tanh(linear_echo / 20000.0) * 20000.0)

    near_end: list[float] = []
    near_noise = 0.0
    for index in range(frames):
        near_noise = 0.82 * near_noise + 0.18 * random_source.uniform(-1.0, 1.0)
        active = 1.0 if SAMPLE_RATE * 4 <= index < SAMPLE_RATE * 8 else 0.0
        near_end.append(active * (15000 * near_noise + 5000 * math.sin(2 * math.pi * 307 * index / SAMPLE_RATE)))
    return _pcm(reference), _pcm(echo), _pcm(near_end)


def _mix(left: bytes, right: bytes) -> bytes:
    left_values = array("h")
    right_values = array("h")
    left_values.frombytes(left)
    right_values.frombytes(right)
    return _pcm([left + right for left, right in zip(left_values, right_values, strict=True)])


def _process(reference: bytes, capture: bytes, delay_ms: int) -> tuple[bytes, object]:
    engine = WebRTCAudioProcessingEngine(SAMPLE_RATE, SAMPLE_RATE)
    output: list[bytes] = []
    frame_bytes = SAMPLE_RATE // 100 * 2
    try:
        for offset in range(0, len(reference), frame_bytes):
            engine.process_render(reference[offset : offset + frame_bytes])
            output.append(engine.process_capture(capture[offset : offset + frame_bytes], delay_ms))
        statistics = engine.statistics()
    finally:
        engine.close()
    return b"".join(output), statistics


@pytest.mark.parametrize("delay_ms", [40, 80, 120])
def test_native_aec3_exceeds_twenty_db_on_nonlinear_time_varying_echo(delay_ms: int) -> None:
    reference, captured_echo, _near_end = _native_fixture(delay_ms)
    processed, statistics = _process(reference, captured_echo, delay_ms)
    convergence_bytes = SAMPLE_RATE * 3 * 2
    score = score_echo_only(captured_echo[convergence_bytes:], processed[convergence_bytes:])
    assert score.echo_only_passed
    assert score.echo_reduction_db >= 20.0
    assert statistics.capture_frames == SECONDS * 100
    assert statistics.render_frames == SECONDS * 100
    assert statistics.delay_updates == SECONDS * 100


def test_native_aec3_retains_near_end_during_double_talk() -> None:
    delay_ms = 80
    reference, captured_echo, near_end = _native_fixture(delay_ms)
    processed, _statistics = _process(reference, _mix(captured_echo, near_end), delay_ms)
    convergence_bytes = SAMPLE_RATE * 3 * 2
    score = score_double_talk(
        captured_echo[convergence_bytes:],
        near_end[convergence_bytes:],
        processed[convergence_bytes:],
    )
    assert score.double_talk_passed
    assert score.near_end_correlation is not None and score.near_end_correlation >= 0.85
    assert score.near_end_level_loss_db is not None and score.near_end_level_loss_db <= 6.0
    assert score.alignment_lag_samples == 128


@pytest.mark.parametrize(
    ("capture_rate", "render_rate"),
    [(24000, 24000), (16000, 24000), (24000, 16000)],
)
def test_native_bridge_accepts_existing_24_khz_mode(capture_rate: int, render_rate: int) -> None:
    engine = WebRTCAudioProcessingEngine(capture_rate, render_rate)
    try:
        render_frame = b"\0\0" * (render_rate // 100)
        capture_frame = b"\0\0" * (capture_rate // 100)
        engine.process_render(render_frame)
        assert len(engine.process_capture(capture_frame, 80)) == len(capture_frame)
        statistics = engine.statistics()
        assert statistics.capture_frame_samples == capture_rate // 100
        assert statistics.render_frame_samples == render_rate // 100
    finally:
        engine.close()
