from pathlib import Path

from popshot_realtime.config import load_config
from popshot_realtime.runtime import RuntimeArtifacts, runtime_argv
from popshot_realtime.system_prompt import CHAT_SYSTEM_PROMPT


def test_runtime_arguments_select_the_local_stack_without_secrets() -> None:
    config = load_config(environ={"POPSHOT_LLM_API_KEY": "secret-llm", "POPSHOT_TTS_API_KEY": "secret-tts"})
    args = runtime_argv(
        config,
        RuntimeArtifacts(
            parakeet_snapshot=Path("/cache/parakeet-snapshot"),
            parakeet_model_path=Path("/runtime/models/parakeet"),
            silero_repository=Path("/cache/silero-repository"),
        ),
    )
    rendered = " ".join(args)
    system_prompt = args[args.index("--init_chat_prompt") + 1]

    assert "--stt parakeet-tdt" in rendered
    assert "--parakeet_tdt_model_name /runtime/models/parakeet" in rendered
    assert "--llm_backend chat-completions" in rendered
    assert "ministral-3:8b" in rendered
    assert system_prompt == CHAT_SYSTEM_PROMPT
    assert "--tts kokoro" in rendered
    assert "--kokoro_base_url http://127.0.0.1:8880/v1" in rendered
    assert "--ws_host 127.0.0.1" in rendered
    assert "secret-llm" not in rendered
    assert "secret-tts" not in rendered
