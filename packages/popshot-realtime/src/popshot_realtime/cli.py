from __future__ import annotations

import argparse
import asyncio
import shlex
import subprocess
import sys
from pathlib import Path

from popshot_realtime.config import load_config, redacted_json, repository_root
from popshot_realtime.provenance import (
    fetch_model,
    load_model_lock,
    load_upstream_lock,
    model_plan,
    validate_model_lock,
)
from popshot_realtime.realtime_contract import validate_contract_fixtures
from popshot_realtime.runtime import resolve_runtime_artifacts, runtime_argv, serve
from popshot_realtime.services import check_kokoro_http, check_kokoro_image, check_ollama
from popshot_realtime.smoke import run_realtime_smoke


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="popshot-realtime")
    parser.add_argument(
        "--profile", default=None, help="configuration profile (default: POPSHOT_PROFILE or macos-local)"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("config", help="print the merged, redacted configuration")
    subparsers.add_parser("doctor", help="verify local Ollama, Kokoro HTTP, and Kokoro container identity")
    subparsers.add_parser("models-plan", help="show immutable model/service inputs without downloading")
    fetch = subparsers.add_parser("models-fetch", help="explicitly fetch one pinned model into its cache")
    fetch.add_argument("component", choices=("silero", "parakeet", "nltk"))
    subparsers.add_parser("contract-check", help="validate checked-in OpenAI Realtime event fixtures")
    subparsers.add_parser("foundation-check", help="validate configuration, provenance, contracts, and upstream HEAD")
    subparsers.add_parser("runtime-args", help="show the resolved upstream arguments; requires cached models")
    subparsers.add_parser("serve", help="start the pinned macOS realtime pipeline; never downloads models")
    smoke = subparsers.add_parser("smoke", help="exercise a running server through VAD, STT, LLM, and TTS")
    smoke.add_argument("--prompt", default="Hello, introduce yourself briefly.")
    smoke.add_argument("--timeout", type=float, default=180)
    smoke.add_argument("--output", type=Path, default=None, help="optional raw 24 kHz PCM16 output path")
    return parser


def _print_errors(errors: list[str]) -> int:
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    return 1 if errors else 0


def _upstream_head_error(expected: str) -> list[str]:
    completed = subprocess.run(
        ["git", "merge-base", "--is-ancestor", expected, "HEAD"],
        cwd=repository_root(),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode == 0:
        return []
    return [f"pinned upstream commit {expected} is not an ancestor of Git HEAD"]


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = load_config(args.profile)
        lock = load_model_lock()
        upstream_lock = load_upstream_lock()
    except (OSError, ValueError) as exc:
        return _print_errors([str(exc)])

    if args.command == "config":
        print(redacted_json(config))
        return 0
    if args.command == "doctor":
        results = [check_ollama(config), check_kokoro_http(config), check_kokoro_image(config)]
        for result in results:
            print(f"{'OK' if result.ok else 'FAIL'} {result.component}: {result.detail}")
        return 0 if all(result.ok for result in results) else 1
    if args.command == "models-plan":
        print("\n".join(model_plan(config, lock)))
        return _print_errors(validate_model_lock(lock, config, upstream_lock))
    if args.command == "models-fetch":
        try:
            print(fetch_model(args.component, config))
        except (OSError, RuntimeError, ValueError) as exc:
            return _print_errors([str(exc)])
        return 0
    if args.command == "contract-check":
        return _print_errors(validate_contract_fixtures())
    if args.command == "foundation-check":
        errors = validate_model_lock(lock, config, upstream_lock)
        errors.extend(validate_contract_fixtures())
        errors.extend(_upstream_head_error(lock["upstream"]["commit"]))
        if not errors:
            print("Foundation configuration, provenance, contract fixtures, and upstream baseline are consistent.")
        return _print_errors(errors)
    if args.command == "runtime-args":
        try:
            artifacts = resolve_runtime_artifacts(config)
        except RuntimeError as exc:
            return _print_errors([str(exc)])
        print(shlex.join(["speech-to-speech", *runtime_argv(config, artifacts)]))
        return 0
    if args.command == "serve":
        try:
            serve(config)
        except RuntimeError as exc:
            return _print_errors([str(exc)])
        return 0
    if args.command == "smoke":
        try:
            smoke_result = asyncio.run(
                run_realtime_smoke(
                    config,
                    prompt=args.prompt,
                    timeout_s=args.timeout,
                    output_path=args.output,
                )
            )
        except (OSError, RuntimeError, TimeoutError) as exc:
            return _print_errors([str(exc)])
        print(f"USER: {smoke_result.transcript}")
        print(f"ASSISTANT: {smoke_result.assistant_transcript or '<audio returned without transcript>'}")
        print(f"AUDIO: {len(smoke_result.output_audio)} bytes; EVENTS: {len(smoke_result.event_types)}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
