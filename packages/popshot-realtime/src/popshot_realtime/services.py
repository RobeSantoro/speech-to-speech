from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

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
            return CheckResult(
                config.tts.provider, False, f"model {config.tts.model!r} not advertised: {sorted(model_ids)}"
            )
        return CheckResult(config.tts.provider, True, f"{config.tts.model} is available")
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return CheckResult(config.tts.provider, False, str(exc))


def check_kokoro_onnx(config: AppConfig, transport: httpx.BaseTransport | None = None) -> CheckResult:
    if config.tts.provider != "kokoro-onnx-http":
        return CheckResult("kokoro-onnx", False, "profile does not select the ONNX service")
    root_url = config.tts.base_url.rstrip("/")
    if root_url.endswith("/v1"):
        root_url = root_url[:-3]
    key = config.tts.api_key.get_secret_value() if config.tts.api_key else None
    try:
        with httpx.Client(timeout=3, transport=transport, headers=_headers(key)) as client:
            response = client.get(f"{root_url}/health")
            response.raise_for_status()
        model = response.json()["model"]
        expected = {
            "id": config.tts.model,
            "repository": config.tts.model_repository,
            "revision": config.tts.model_revision,
            "model_root": str(Path(config.tts.model_root).expanduser().resolve()),
            "graph": config.tts.graph,
            "graph_sha256": config.tts.expected_graph_sha256,
            "execution_provider": config.tts.execution_provider,
            "sample_rate": config.tts.sample_rate,
            "max_context_tokens": config.tts.max_context_tokens,
        }
        mismatches = [
            f"{name}: expected {value!r}, got {model.get(name)!r}"
            for name, value in expected.items()
            if model.get(name) != value
        ]
        if config.tts.voice not in model.get("validated_voices", []):
            mismatches.append(f"voice {config.tts.voice!r} is not advertised as validated")
        active_providers = model.get("active_execution_providers", [])
        expected_active_provider = (
            "CPUExecutionProvider" if config.tts.execution_provider == "cpu" else "CoreMLExecutionProvider"
        )
        if expected_active_provider not in active_providers:
            mismatches.append(f"active provider {expected_active_provider!r} is missing from {active_providers!r}")
        if mismatches:
            return CheckResult("kokoro-onnx", False, "; ".join(mismatches))
        active = ", ".join(active_providers)
        return CheckResult(
            "kokoro-onnx",
            True,
            f"{config.tts.graph} matches {config.tts.expected_graph_sha256}; "
            f"provider {config.tts.execution_provider} ({active})",
        )
    except (httpx.HTTPError, TypeError, ValueError, KeyError) as exc:
        return CheckResult("kokoro-onnx", False, str(exc))


def check_kokoro_image(config: AppConfig) -> CheckResult:
    if config.tts.provider != "kokoro-http":
        return CheckResult("kokoro-image", False, "profile does not select the Docker-backed service")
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


def tts_checks(config: AppConfig) -> list[CheckResult]:
    common = check_kokoro_http(config)
    if config.tts.provider == "kokoro-onnx-http":
        return [common, check_kokoro_onnx(config)]
    return [common, check_kokoro_image(config)]
