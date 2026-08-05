from __future__ import annotations

import hashlib
import re
import shutil
import stat
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from popshot_realtime.config import AppConfig, repository_root

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def _stt_model_key(config: AppConfig) -> str:
    return "parakeet_mlx" if config.stt.backend == "mlx" else "parakeet_nvidia"


def _kokoro_service_key(config: AppConfig) -> str:
    return "kokoro" if config.platform == "macos-arm64" else "kokoro_linux_cuda"


def load_model_lock(root: Path | None = None) -> dict[str, Any]:
    path = (root or repository_root()) / "models" / "models.lock.toml"
    with path.open("rb") as stream:
        return tomllib.load(stream)


def load_upstream_lock(root: Path | None = None) -> dict[str, Any]:
    path = (root or repository_root()) / "UPSTREAM.lock.toml"
    with path.open("rb") as stream:
        return tomllib.load(stream)


def validate_model_lock(
    lock: dict[str, Any],
    config: AppConfig | None = None,
    upstream_lock: dict[str, Any] | None = None,
) -> list[str]:
    errors: list[str] = []
    upstream = lock.get("upstream", {})
    if not _SHA40.fullmatch(upstream.get("commit", "")):
        errors.append("upstream.commit must be a full 40-character Git SHA")
    if not _SHA40.fullmatch(upstream.get("tag_object", "")):
        errors.append("upstream.tag_object must be a full 40-character Git SHA")

    models = lock.get("models", {})
    for name in ("silero_vad", "parakeet_mlx", "parakeet_nvidia", "kokoro_onnx"):
        revision = models.get(name, {}).get("revision", "")
        if not _SHA40.fullmatch(revision):
            errors.append(f"models.{name}.revision must be a full 40-character revision")

    nltk_data = lock.get("runtime_data", {}).get("nltk", {})
    for name in ("punkt_tab", "averaged_perceptron_tagger_eng"):
        package = nltk_data.get(name, {})
        if not _SHA256_HEX.fullmatch(package.get("archive_sha256", "")):
            errors.append(f"runtime_data.nltk.{name}.archive_sha256 must be a sha256 digest")
        if not str(package.get("url", "")).startswith("https://"):
            errors.append(f"runtime_data.nltk.{name}.url must use HTTPS")

    services = lock.get("services", {})
    for name, field in (
        ("ollama_ministral", "digest"),
        ("kokoro", "image_id"),
        ("kokoro_linux_cuda", "image_id"),
    ):
        value = services.get(name, {}).get(field, "")
        if not _SHA256.fullmatch(value):
            errors.append(f"services.{name}.{field} must be a sha256 digest")
    for name in ("kokoro", "kokoro_linux_cuda"):
        if not _SHA40.fullmatch(services.get(name, {}).get("source_revision", "")):
            errors.append(f"services.{name}.source_revision must be a full 40-character Git SHA")
    german_model_revision = services.get("kokoro_linux_cuda", {}).get("german_model_revision", "")
    if not _SHA40.fullmatch(german_model_revision):
        errors.append("services.kokoro_linux_cuda.german_model_revision must be a full 40-character revision")

    kokoro_onnx = models.get("kokoro_onnx", {})
    for graph, digest in kokoro_onnx.get("graphs", {}).items():
        if not _SHA256_HEX.fullmatch(digest):
            errors.append(f"models.kokoro_onnx.graphs.{graph} must be a sha256 digest")
    for asset, digest in kokoro_onnx.get("assets", {}).items():
        if not _SHA256_HEX.fullmatch(digest):
            errors.append(f"models.kokoro_onnx.assets.{asset} must be a sha256 digest")

    if upstream_lock is not None:
        authoritative = upstream_lock.get("upstream", {})
        for field in ("name", "repository", "release_tag", "tag_object", "commit"):
            if upstream.get(field) != authoritative.get(field):
                errors.append(f"models lock upstream.{field} differs from UPSTREAM.lock.toml")

    if config is not None:
        if config.vad.revision != models.get("silero_vad", {}).get("revision"):
            errors.append("config VAD revision differs from models.lock.toml")
        if config.stt.revision != models.get(_stt_model_key(config), {}).get("revision"):
            errors.append("config STT revision differs from models.lock.toml")
        if config.llm.expected_digest != services.get("ollama_ministral", {}).get("digest"):
            errors.append("config Ollama digest differs from models.lock.toml")
        if config.tts.provider == "kokoro-http":
            if config.tts.expected_image_id != services.get(_kokoro_service_key(config), {}).get("image_id"):
                errors.append("config Kokoro image ID differs from models.lock.toml")
        else:
            if config.tts.model_repository != kokoro_onnx.get("repository"):
                errors.append("config Kokoro ONNX repository differs from models.lock.toml")
            if config.tts.model_revision != kokoro_onnx.get("revision"):
                errors.append("config Kokoro ONNX revision differs from models.lock.toml")
            graph_digest = kokoro_onnx.get("graphs", {}).get(config.tts.graph)
            if config.tts.expected_graph_sha256 != graph_digest:
                errors.append("config Kokoro ONNX graph digest differs from models.lock.toml")
    return errors


def model_plan(config: AppConfig, lock: dict[str, Any]) -> list[str]:
    plan = [
        f"Silero VAD: {config.vad.repository}@{config.vad.revision} -> {Path(config.cache.torch_home).expanduser()}",
        f"Parakeet {config.stt.backend}: {config.stt.repository}@{config.stt.revision} -> {Path(config.cache.huggingface_home).expanduser()}",
        f"NLTK data: punkt_tab + averaged_perceptron_tagger_eng -> {Path(config.cache.nltk_data).expanduser()}",
        f"Ollama: {config.llm.model} ({config.llm.expected_digest}) -> managed by Ollama",
    ]
    if config.tts.provider == "kokoro-http":
        kokoro = lock["services"][_kokoro_service_key(config)]
        plan.append(f"Kokoro: {kokoro['image']} ({config.tts.expected_image_id}) -> managed by Docker")
    else:
        plan.append(
            f"Kokoro ONNX: {config.tts.model_repository}@{config.tts.model_revision} "
            f"{config.tts.graph} ({config.tts.expected_graph_sha256}) -> "
            f"{Path(config.tts.model_root).expanduser()} (externally managed; never fetched at startup)"
        )
    return plan


def fetch_model(component: str, config: AppConfig) -> Path:
    if config.cache.offline:
        raise RuntimeError("model fetch is disabled while POPSHOT_OFFLINE is true")
    if component == "parakeet":
        from huggingface_hub import snapshot_download

        allow_patterns = None
        if config.stt.backend == "nano-parakeet":
            allow_patterns = [f"{config.stt.repository.rsplit('/', 1)[-1]}.nemo"]
        path = snapshot_download(
            repo_id=config.stt.repository,
            revision=config.stt.revision,
            cache_dir=str(Path(config.cache.huggingface_home).expanduser()),
            allow_patterns=allow_patterns,
        )
        return Path(path)
    if component == "silero":
        import torch

        torch.hub.set_dir(str(Path(config.cache.torch_home).expanduser() / "hub"))
        torch.hub.load(
            f"snakers4/silero-vad:{config.vad.revision}",
            "silero_vad",
            trust_repo=True,
            skip_validation=True,
        )
        return Path(torch.hub.get_dir())
    if component == "nltk":
        target = Path(config.cache.nltk_data).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        nltk_lock = load_model_lock()["runtime_data"]["nltk"]
        for package in nltk_lock.values():
            _install_pinned_nltk_package(target, package)
        return target
    raise ValueError(f"unsupported component: {component}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _install_pinned_nltk_package(target: Path, package: dict[str, Any]) -> None:
    category = str(package["category"])
    name = str(package["package"])
    expected = str(package["archive_sha256"])
    category_dir = target / category
    archive = category_dir / f"{name}.zip"
    destination = category_dir / name
    category_dir.mkdir(parents=True, exist_ok=True)

    if archive.is_file() and destination.is_dir() and _sha256(archive) == expected:
        return

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=category_dir, suffix=".part", delete=False) as stream:
            temporary_path = Path(stream.name)
            digest = hashlib.sha256()
            with httpx.stream("GET", str(package["url"]), follow_redirects=True, timeout=120.0) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    digest.update(chunk)
                    stream.write(chunk)
        actual = digest.hexdigest()
        if actual != expected:
            raise RuntimeError(f"NLTK package {name} checksum mismatch: expected {expected}, received {actual}")

        with zipfile.ZipFile(temporary_path) as bundle:
            for member in bundle.infolist():
                path = PurePosixPath(member.filename)
                mode = member.external_attr >> 16
                if path.is_absolute() or ".." in path.parts or stat.S_ISLNK(mode):
                    raise RuntimeError(f"NLTK package {name} contains an unsafe archive entry")
            with tempfile.TemporaryDirectory(dir=category_dir) as staging_name:
                staging = Path(staging_name)
                bundle.extractall(staging)
                extracted = staging / name
                if not extracted.is_dir():
                    raise RuntimeError(f"NLTK package {name} does not contain its expected root directory")
                if destination.exists():
                    shutil.rmtree(destination)
                shutil.move(str(extracted), destination)
        temporary_path.replace(archive)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
