from __future__ import annotations

import math
from array import array

from popshot_realtime.audio.quality import score_double_talk, score_echo_only

SAMPLE_RATE = 16000


def _pcm(samples: list[float]) -> bytes:
    return array("h", (max(-32768, min(32767, round(sample))) for sample in samples)).tobytes()


def _synthetic_fixture(delay_ms: int) -> tuple[bytes, bytes, bytes]:
    frames = SAMPLE_RATE * 2
    reference = [
        (7000 * math.sin(2 * math.pi * 233 * index / SAMPLE_RATE))
        + (3500 * math.sin(2 * math.pi * 419 * index / SAMPLE_RATE))
        for index in range(frames)
    ]
    delay = SAMPLE_RATE * delay_ms // 1000
    echo: list[float] = []
    for index in range(frames):
        direct = reference[index - delay] if index >= delay else 0.0
        reflection = reference[index - delay - 113] if index >= delay + 113 else 0.0
        varying_gain = 0.48 + 0.08 * math.sin(2 * math.pi * index / SAMPLE_RATE)
        nonlinear = math.tanh((direct * varying_gain + reflection * 0.18) / 18000.0) * 18000.0
        echo.append(nonlinear)
    near_end = [
        (6500 * math.sin(2 * math.pi * 307 * index / SAMPLE_RATE))
        * (1.0 if SAMPLE_RATE // 2 <= index < SAMPLE_RATE * 3 // 2 else 0.0)
        for index in range(frames)
    ]
    return _pcm(reference), _pcm(echo), _pcm(near_end)


def _mix(left: bytes, right: bytes, *, left_gain: float = 1.0, right_gain: float = 1.0) -> bytes:
    left_values = array("h")
    right_values = array("h")
    left_values.frombytes(left)
    right_values.frombytes(right)
    return _pcm(
        [
            left_values[index] * left_gain + right_values[index] * right_gain
            for index in range(min(len(left_values), len(right_values)))
        ]
    )


def test_synthetic_delayed_nonlinear_echo_passes_at_twenty_db_reduction() -> None:
    for delay_ms in (40, 80, 120):
        _reference, captured_echo, _near_end = _synthetic_fixture(delay_ms)
        residual = _mix(captured_echo, captured_echo, left_gain=0.04, right_gain=0.0)
        score = score_echo_only(captured_echo, residual)
        assert score.echo_only_passed
        assert score.echo_reduction_db >= 27.0


def test_synthetic_double_talk_retains_near_end_while_rejecting_echo() -> None:
    _reference, captured_echo, near_end = _synthetic_fixture(80)
    processed = _mix(near_end, captured_echo, right_gain=0.03)
    score = score_double_talk(captured_echo, near_end, processed)
    assert score.double_talk_passed
    assert score.near_end_correlation is not None and score.near_end_correlation >= 0.99


def test_acceptance_scorer_rejects_unsuppressed_echo() -> None:
    _reference, captured_echo, _near_end = _synthetic_fixture(80)
    score = score_echo_only(captured_echo, captured_echo)
    assert not score.echo_only_passed
