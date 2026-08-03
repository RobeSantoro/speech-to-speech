from __future__ import annotations

import math
from array import array
from dataclasses import dataclass


def _samples(pcm16: bytes) -> array[int]:
    if len(pcm16) % 2:
        raise ValueError("PCM16 data must contain complete samples")
    values = array("h")
    values.frombytes(pcm16)
    return values


def rms_dbfs(pcm16: bytes) -> float:
    values = _samples(pcm16)
    if not values:
        return float("-inf")
    mean_square = sum(float(value) * value for value in values) / len(values)
    if mean_square <= 0:
        return float("-inf")
    return 20 * math.log10(math.sqrt(mean_square) / 32768.0)


def echo_reduction_db(before: bytes, after: bytes) -> float:
    before_db = rms_dbfs(before)
    after_db = rms_dbfs(after)
    if math.isinf(after_db) and after_db < 0:
        return float("inf")
    return before_db - after_db


def normalized_correlation(left: bytes, right: bytes) -> float:
    left_values = _samples(left)
    right_values = _samples(right)
    size = min(len(left_values), len(right_values))
    if size == 0:
        return 0.0
    numerator = sum(float(left_values[index]) * right_values[index] for index in range(size))
    left_energy = sum(float(left_values[index]) ** 2 for index in range(size))
    right_energy = sum(float(right_values[index]) ** 2 for index in range(size))
    denominator = math.sqrt(left_energy * right_energy)
    return numerator / denominator if denominator else 0.0


def alignment_lag_samples(reference: bytes, processed: bytes, *, max_lag_samples: int = 480) -> int:
    """Find the small DSP latency that maximizes near-end correlation.

    WebRTC APM emits capture with a fixed block-processing delay (128 samples
    in the current 16 kHz AEC3 build). Acoustic quality scoring must align that
    algorithmic latency before separating retained near-end speech from echo.
    A decimated central window keeps this dependency-free scorer deterministic
    and inexpensive for long fixtures.
    """

    reference_values = _samples(reference)
    processed_values = _samples(processed)
    maximum = min(max_lag_samples, max(0, len(processed_values) - 1), max(0, len(reference_values) - 1))
    best_lag = 0
    best_correlation = float("-inf")
    for lag in range(-maximum, maximum + 1):
        reference_start = max(0, -lag)
        processed_start = max(0, lag)
        size = min(len(reference_values) - reference_start, len(processed_values) - processed_start)
        if size <= 0:
            continue
        step = max(1, size // 12000)
        numerator = 0.0
        reference_energy = 0.0
        processed_energy = 0.0
        for offset in range(0, size, step):
            left = float(reference_values[reference_start + offset])
            right = float(processed_values[processed_start + offset])
            numerator += left * right
            reference_energy += left * left
            processed_energy += right * right
        denominator = math.sqrt(reference_energy * processed_energy)
        correlation = numerator / denominator if denominator else 0.0
        if correlation > best_correlation:
            best_correlation = correlation
            best_lag = lag
    return best_lag


@dataclass(frozen=True)
class EchoAcceptanceScore:
    echo_reduction_db: float
    near_end_correlation: float | None = None
    near_end_level_loss_db: float | None = None
    alignment_lag_samples: int | None = None

    @property
    def echo_only_passed(self) -> bool:
        return self.echo_reduction_db >= 20.0

    @property
    def double_talk_passed(self) -> bool:
        return (
            self.near_end_correlation is not None
            and self.near_end_correlation >= 0.85
            and self.near_end_level_loss_db is not None
            and self.near_end_level_loss_db <= 6.0
        )


def score_echo_only(captured_echo: bytes, processed: bytes) -> EchoAcceptanceScore:
    return EchoAcceptanceScore(echo_reduction_db=echo_reduction_db(captured_echo, processed))


def score_double_talk(captured_echo: bytes, near_end: bytes, processed: bytes) -> EchoAcceptanceScore:
    echo_values = _samples(captured_echo)
    processed_values = _samples(processed)
    near_end_values = _samples(near_end)
    lag = alignment_lag_samples(near_end, processed)
    near_start = max(0, -lag)
    processed_start = max(0, lag)
    size = min(
        len(echo_values) - near_start,
        len(near_end_values) - near_start,
        len(processed_values) - processed_start,
    )
    aligned_echo = array("h", echo_values[near_start : near_start + size]).tobytes()
    aligned_near_end = array("h", near_end_values[near_start : near_start + size]).tobytes()
    aligned_processed = array("h", processed_values[processed_start : processed_start + size]).tobytes()
    residual = array(
        "h",
        (
            max(
                -32768,
                min(32767, processed_values[processed_start + index] - near_end_values[near_start + index]),
            )
            for index in range(size)
        ),
    ).tobytes()
    near_end_level = rms_dbfs(aligned_near_end)
    processed_level = rms_dbfs(aligned_processed)
    return EchoAcceptanceScore(
        echo_reduction_db=echo_reduction_db(aligned_echo, residual),
        near_end_correlation=normalized_correlation(aligned_near_end, aligned_processed),
        near_end_level_loss_db=max(0.0, near_end_level - processed_level),
        alignment_lag_samples=lag,
    )
