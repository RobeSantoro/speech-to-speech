from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass

import httpx

from popshot_realtime.config import AppConfig


@dataclass(frozen=True)
class CheckResult:
    component: str
    ok: bool
    detail: str


def _headers(api_key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def check_ollama(config: AppConfig, transport: httpx.BaseTransport | None = None) -> CheckResult:
    native_root = config.llm.base_url.rstrip("/")
    if native_root.endswith("/v1"):
        native_root = native_root[:-3]
    key = config.llm.api_key.get_secret_value() if config.llm.api_key else None
    try:
        with httpx.Client(timeout=3, transport=transport, headers=_headers(key)) as client:
            response = client.get(f"{native_root}/api/tags")
            response.raise_for_status()
        match = next((item for item in response.json().get("models", []) if item.get("name") == config.llm.model), None)
        if match is None:
            return CheckResult("ollama", False, f"model {config.llm.model!r} is not installed")
        actual = match.get("digest", "")
        actual = actual if actual.startswith("sha256:") else f"sha256:{actual}"
        if actual != config.llm.expected_digest:
            return CheckResult("ollama", False, f"digest drift: expected {config.llm.expected_digest}, got {actual}")
        return CheckResult("ollama", True, f"{config.llm.model} matches {actual}")
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return CheckResult("ollama", False, str(exc))


def check_kokoro_http(config: AppConfig, transport: httpx.BaseTransport | None = None) -> CheckResult:
    key = config.tts.api_key.get_secret_value() if config.tts.api_key else None
    try:
        with httpx.Client(timeout=3, transport=transport, headers=_headers(key)) as client:
            response = client.get(f"{config.tts.base_url.rstrip('/')}/models")
            response.raise_for_status()
        model_ids = {item.get("id") for item in response.json().get("data", [])}
        if config.tts.model not in model_ids:
            return CheckResult("kokoro-http", False, f"model {config.tts.model!r} not advertised: {sorted(model_ids)}")
        return CheckResult("kokoro-http", True, f"{config.tts.model} is available")
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return CheckResult("kokoro-http", False, str(exc))


def check_kokoro_image(config: AppConfig) -> CheckResult:
    if shutil.which("docker") is None:
        return CheckResult("kokoro-image", False, "docker CLI is not installed")
    completed = subprocess.run(
        ["docker", "inspect", config.tts.container_name, "--format", "{{json .Image}}"],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if completed.returncode != 0:
        return CheckResult("kokoro-image", False, completed.stderr.strip() or "docker inspect failed")
    actual = json.loads(completed.stdout)
    if actual != config.tts.expected_image_id:
        return CheckResult("kokoro-image", False, f"image drift: expected {config.tts.expected_image_id}, got {actual}")
    opt_out = subprocess.run(
        [
            "docker",
            "inspect",
            config.tts.container_name,
            "--format",
            '{{range .Config.Env}}{{if eq . "KOKORO_DISABLE_USAGE_COUNTS=1"}}disabled{{end}}{{end}}',
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if opt_out.returncode != 0 or opt_out.stdout.strip() != "disabled":
        return CheckResult("kokoro-image", False, "KOKORO_DISABLE_USAGE_COUNTS=1 is not set")
    return CheckResult(
        "kokoro-image", True, f"container {config.tts.container_name} matches {actual}; usage counts disabled"
    )
