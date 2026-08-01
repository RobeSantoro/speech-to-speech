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


@dataclass(frozen=True)
class EchoAcceptanceScore:
    echo_reduction_db: float
    near_end_correlation: float | None = None
    near_end_level_loss_db: float | None = None

    @property
    def echo_only_passed(self) -> bool:
        return self.echo_reduction_db >= 20.0

    @property
    def double_talk_passed(self) -> bool:
        return (
            self.echo_only_passed
            and self.near_end_correlation is not None
            and self.near_end_correlation >= 0.85
            and self.near_end_level_loss_db is not None
            and self.near_end_level_loss_db <= 6.0
        )


def score_echo_only(captured_echo: bytes, processed: bytes) -> EchoAcceptanceScore:
    return EchoAcceptanceScore(echo_reduction_db=echo_reduction_db(captured_echo, processed))


def score_double_talk(captured_echo: bytes, near_end: bytes, processed: bytes) -> EchoAcceptanceScore:
    processed_values = _samples(processed)
    near_end_values = _samples(near_end)
    size = min(len(processed_values), len(near_end_values))
    residual = array(
        "h",
        (max(-32768, min(32767, processed_values[index] - near_end_values[index])) for index in range(size)),
    ).tobytes()
    near_end_level = rms_dbfs(near_end)
    processed_level = rms_dbfs(processed)
    return EchoAcceptanceScore(
        echo_reduction_db=echo_reduction_db(captured_echo, residual),
        near_end_correlation=normalized_correlation(near_end, processed),
        near_end_level_loss_db=max(0.0, near_end_level - processed_level),
    )
