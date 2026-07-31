from pathlib import Path

from popshot_realtime.realtime_contract import validate_contract_fixtures, validate_event

ROOT = Path(__file__).resolve().parents[3]


def test_checked_in_contract_fixtures_are_supported() -> None:
    assert validate_contract_fixtures(ROOT) == []


def test_audio_payloads_must_be_strings() -> None:
    errors = validate_event({"type": "input_audio_buffer.append", "audio": 123}, "client")
    assert errors == ["input_audio_buffer.append.audio must be a Base64 string"]


def test_unknown_event_is_rejected() -> None:
    errors = validate_event({"type": "bogus.event"}, "server")
    assert errors == ["unsupported server event type: bogus.event"]
