from pathlib import Path

import pytest

from popshot_realtime.config import load_config
from popshot_realtime.provenance import load_model_lock, load_upstream_lock, validate_model_lock

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("profile", ["macos-local", "linux-local"])
def test_model_lock_uses_immutable_identifiers_and_matches_profile(profile: str) -> None:
    config = load_config(profile, environ={}, root=ROOT)
    lock = load_model_lock(ROOT)
    upstream_lock = load_upstream_lock(ROOT)

    assert validate_model_lock(lock, config, upstream_lock) == []
    assert lock["runtime_data"]["nltk"]["punkt_tab"]["archive_sha256"] == (
        "e57f64187974277726a3417ca6f181ec5403676c717672eef6a748a7b20e0106"
    )


def test_upstream_silero_patch_matches_inventory() -> None:
    lock = load_model_lock(ROOT)
    source = (ROOT / "src/speech_to_speech/VAD/vad_handler.py").read_text()

    assert f"snakers4/silero-vad:{lock['models']['silero_vad']['revision']}" in source
