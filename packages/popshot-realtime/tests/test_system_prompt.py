from popshot_realtime.system_prompt import CHAT_SYSTEM_PROMPT


def test_chat_system_prompt_matches_popshot_defaults_without_time_hook() -> None:
    assert CHAT_SYSTEM_PROMPT.startswith("Sei Popshot, un robot simpatico e giocoso installato al Mèdeemexs 2026.")
    assert "`take_photo`" in CHAT_SYSTEM_PROMPT
    assert "Always respond in Italian" in CHAT_SYSTEM_PROMPT
    assert "ORA E DATA:" not in CHAT_SYSTEM_PROMPT
    assert "{{currentDateTime}}" not in CHAT_SYSTEM_PROMPT
