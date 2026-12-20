"""Safe CLI bridge for Dots text-to-speech and speech editing."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

COMMANDS = {"tts": "dots.tts", "edit": "dots.tts.edit"}


class BridgeError(RuntimeError):
    """Raised when a Dots command fails."""


def _ensure_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"field {field!r} must be a non-empty string")
    if "\x00" in value:
        raise ValueError(f"field {field!r} must not contain NUL bytes")
    return value


def _require_string(payload: Mapping[str, Any], field: str) -> str:
    if field not in payload:
        raise ValueError(f"missing required field {field!r}")
    return _ensure_string(payload[field], field)


def _require_input_file(payload: Mapping[str, Any], field: str) -> str:
    value = _require_string(payload, field)
    path = Path(value).expanduser()
    if not path.is_file():
        raise ValueError(f"field {field!r} must reference an existing file")
    return str(path)


def _require_output(payload: Mapping[str, Any]) -> str:
    value = _require_string(payload, "output")
    path = Path(value).expanduser()
    if path.exists() and path.is_dir():
        raise ValueError("field 'output' must reference a file, not a directory")
    return str(path)


def build_command(
    mode: str, model_path: str, payload: Mapping[str, Any]
) -> list[str]:
    command_name = COMMANDS.get(mode)
    if command_name is None:
        raise ValueError(f"unsupported mode: {mode!r}")
    if not isinstance(payload, Mapping):
        raise ValueError("JSON input must be an object")
    model_value = str(Path(_ensure_string(model_path, "MODEL_PATH")).expanduser())
    if mode == "tts":
        text = _require_string(payload, "text")
        prompt_audio = _require_input_file(payload, "prompt_audio")
        prompt_text = _require_string(payload, "prompt_text")
        output = _require_output(payload)
        command = [
            command_name, "--model-name-or-path", model_value, "--text", text,
            "--prompt-audio", prompt_audio, "--prompt-text", prompt_text, "--output", output,
        ]
        if "seed" in payload and payload["seed"] is not None:
            seed = payload["seed"]
            if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
                raise ValueError("field 'seed' must be a nonnegative integer")
            command.extend(["--seed", str(seed)])
        if "num_steps" in payload and payload["num_steps"] is not None:
            steps = payload["num_steps"]
            if isinstance(steps, bool) or not isinstance(steps, int) or not (1 <= steps <= 128):
                raise ValueError("field 'num_steps' must be an integer between 1 and 128")
            command.extend(["--num-steps", str(steps)])
        if "language" in payload and payload["language"] is not None:
            command.extend(["--language", _ensure_string(payload["language"], "language")])
        return command
    source_audio = _require_input_file(payload, "input")
    instruction = _require_string(payload, "instruction")
    output = _require_output(payload)
    command = [
        command_name, "--model-name-or-path", model_value, "--source-audio", source_audio,
        "--instruction", instruction, "--output", output,
    ]
    for field, flag in (("source_text", "--source-text"), ("target_text", "--target-text")):
        if field in payload and payload[field] is not None:
            command.extend([flag, _ensure_string(payload[field], field)])
    if "seed" in payload and payload["seed"] is not None:
        seed = payload["seed"]
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            raise ValueError("field 'seed' must be a nonnegative integer")
        command.extend(["--seed", str(seed)])
    if "num_steps" in payload and payload["num_steps"] is not None:
        steps = payload["num_steps"]
        if isinstance(steps, bool) or not isinstance(steps, int) or not (1 <= steps <= 128):
            raise ValueError("field 'num_steps' must be an integer between 1 and 128")
        command.extend(["--num-steps", str(steps)])
    return command


def _stderr_detail(stderr: Any) -> str:
    if not stderr:
        return ""
    text = stderr.decode(errors="replace") if isinstance(stderr, bytes) else str(stderr)
    text = text.strip()
    return f": {text}" if text else ""


def _execute(command: list[str], runner: Callable[..., Any]) -> None:
    try:
        completed = runner(command, shell=False, check=False, capture_output=True, text=True)
    except FileNotFoundError as error:
        raise BridgeError(f"command not found: {command[0]}") from error
    except subprocess.CalledProcessError as error:
        detail = _stderr_detail(error.stderr)
        raise BridgeError(f"{command[0]} exited with status {error.returncode}{detail}") from error
    except OSError as error:
        raise BridgeError(f"failed to execute {command[0]}: {error}") from error
    if completed.returncode != 0:
        detail = _stderr_detail(completed.stderr)
        raise BridgeError(f"{command[0]} exited with status {completed.returncode}{detail}")


def run(
    mode: str,
    model_path: str,
    payload: Mapping[str, Any],
    *,
    runner: Callable[..., Any] | None = None,
) -> Path:
    if not isinstance(payload, Mapping):
        raise ValueError("JSON input must be an object")
    active_runner = subprocess.run if runner is None else runner
    command = build_command(mode, model_path, payload)
    _execute(command, active_runner)
    return Path(_require_output(payload))


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m audio_replica.dots_bridge",
        description="Run Dots TTS or editing with a JSON request on stdin.",
    )
    parser.add_argument("mode", choices=("tts", "edit"))
    parser.add_argument("model_path", metavar="MODEL_PATH")
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    runner: Callable[..., Any] | None = None,
) -> int:
    arguments = _parse_args(argv)
    stream = sys.stdin if stdin is None else stdin
    active_runner = subprocess.run if runner is None else runner
    try:
        payload = json.load(stream)
        if not isinstance(payload, Mapping):
            raise ValueError("JSON input must be an object")
        run(arguments.mode, arguments.model_path, payload, runner=active_runner)
    except json.JSONDecodeError as error:
        print(f"dots_bridge: invalid JSON: {error}", file=sys.stderr)
        return 2
    except ValueError as error:
        print(f"dots_bridge: {error}", file=sys.stderr)
        return 2
    except BridgeError as error:
        print(f"dots_bridge: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
