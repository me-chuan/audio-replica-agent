"""Adapters for local dots.tts, dots.tts.edit and Qwen3-TTS VoiceDesign.

The LLM never touches subprocesses or filesystem paths directly.  A planner
emits structured operations and the deterministic executor calls these
adapters.  VoiceDesign availability is probed explicitly and fails closed with
a clear error when the local model/runtime cannot run.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path


class AdapterUnavailableError(RuntimeError):
    """Base error for unavailable or failed local model adapters."""


class VoiceDesignUnavailableError(AdapterUnavailableError):
    """Raised when Qwen3-TTS VoiceDesign is not available locally."""


class DotsTtsUnavailableError(AdapterUnavailableError):
    """Raised when dots.tts synthesis cannot be executed."""


class DotsEditUnavailableError(AdapterUnavailableError):
    """Raised when dots.tts.edit cannot be executed."""


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _base_env(extra=None):
    env = os.environ.copy()
    env.pop("DEEPSEEK_API_KEY", None)
    env.setdefault("HF_HUB_OFFLINE", "1")
    env.setdefault("TRANSFORMERS_OFFLINE", "1")
    env.setdefault("TOKENIZERS_PARALLELISM", "false")
    if isinstance(extra, dict):
        for key, value in extra.items():
            env[str(key)] = str(value)
    return env


def _tail(text, limit=800):
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    text = (text or "").strip()
    return text[-limit:]


def _expanded_path(value):
    if not isinstance(value, (str, Path)) or not str(value).strip():
        return None
    return Path(value).expanduser()


class VoiceDesignAdapter:
    """Configurable Qwen3-TTS VoiceDesign adapter with strict availability."""

    def __init__(self, config=None):
        self.config = dict(config or {})
        self._availability = None
        self._lock = threading.Lock()

    def _defaults(self):
        config = self.config
        root = _expanded_path(config.get("root"))
        command = config.get("command")
        if command is not None:
            if not isinstance(command, (list, tuple)) or not command:
                raise ValueError("voice_design.command must be a nonempty argv list")
            command = [str(part) for part in command]
        elif root is not None:
            candidate = root / "run.sh"
            command = [str(candidate)] if candidate.is_file() else None
        else:
            command = None
        if config.get("script") and not command:
            command = [str(_expanded_path(config["script"]))]

        model = config.get("model")
        if model is None and root is not None:
            model = str(root / "models" / "Qwen3-TTS-12Hz-1.7B-VoiceDesign")
        elif model is not None:
            model = str(_expanded_path(model))

        runtime_python = config.get("runtime_python")
        if runtime_python is None and root is not None:
            candidate = root / ".venv-k100" / "bin" / "python"
            runtime_python = str(candidate) if candidate.is_file() else None
        elif runtime_python is not None:
            runtime_python = str(_expanded_path(runtime_python))
        return command, model, runtime_python

    def _probe_runtime(self, command, model, runtime_python):
        config = self.config
        if config.get("enabled") is False:
            return False, "voice_design is disabled in configuration", "disabled"
        if not command:
            return False, "no VoiceDesign command/runtime configured", "missing_command"
        executable = Path(command[0])
        if os.path.sep in command[0] or not shutil.which(command[0]):
            if not executable.is_file():
                return False, f"VoiceDesign entrypoint not found: {command[0]}", "missing_command"
            if not os.access(executable, os.X_OK):
                return False, f"VoiceDesign entrypoint is not executable: {command[0]}", "not_executable"
        if model:
            model_dir = Path(model)
            if not model_dir.is_dir():
                return False, f"VoiceDesign model directory not found: {model}", "missing_model"
            config_file = model_dir / "config.json"
            weights = model_dir / "model.safetensors"
            tokenizer_weights = model_dir / "speech_tokenizer" / "model.safetensors"
            if not config_file.is_file():
                return False, f"VoiceDesign model config missing: {config_file}", "missing_model_config"
            if not weights.is_file() and not tokenizer_weights.is_file():
                return False, f"VoiceDesign model weights missing under: {model_dir}", "missing_model_weights"
            try:
                model_config = json.loads(config_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                return False, f"VoiceDesign model config unreadable: {type(error).__name__}", "invalid_model_config"
            if isinstance(model_config, dict) and model_config.get("tts_model_type") not in (None, "voice_design"):
                return False, "configured model is not a VoiceDesign checkpoint", "wrong_model_type"

        probe_command = config.get("probe_command")
        if probe_command is not None:
            if not isinstance(probe_command, (list, tuple)) or not probe_command:
                return False, "voice_design.probe_command must be a nonempty argv list", "invalid_probe"
            command_to_run = [str(part) for part in probe_command]
            probe_mode = "configured_probe"
        elif runtime_python:
            if not Path(runtime_python).is_file():
                return False, f"VoiceDesign runtime python not found: {runtime_python}", "missing_runtime_python"
            command_to_run = [
                runtime_python,
                "-c",
                "import torch, qwen_tts; assert torch.cuda.is_available(), 'CUDA unavailable'",
            ]
            probe_mode = "python_import_cuda"
        else:
            return (
                False,
                "no VoiceDesign runtime probe configured (set runtime_python, probe_command, or enabled:false)",
                "missing_probe",
            )

        try:
            completed = subprocess.run(
                command_to_run,
                capture_output=True,
                text=True,
                timeout=float(config.get("probe_timeout", 45)),
                env=_base_env(config.get("env")),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, f"VoiceDesign probe timed out ({probe_mode})", "probe_timeout"
        except OSError as error:
            return False, f"VoiceDesign probe failed to start: {error}", "probe_os_error"
        if completed.returncode != 0:
            detail = _tail(completed.stderr) or _tail(completed.stdout)
            suffix = f": {detail}" if detail else ""
            return (
                False,
                f"VoiceDesign runtime probe failed ({probe_mode}, exit {completed.returncode}){suffix}",
                "probe_failed",
            )
        return True, "VoiceDesign runtime/model probe succeeded", probe_mode

    def availability(self):
        with self._lock:
            if self._availability is not None:
                return dict(self._availability)
            try:
                command, model, runtime_python = self._defaults()
                available, reason, probe_mode = self._probe_runtime(command, model, runtime_python)
            except Exception as error:  # configuration errors are availability failures
                command, model, runtime_python = None, None, None
                available, reason, probe_mode = False, f"invalid VoiceDesign configuration: {error}", "config_error"
            self._availability = {
                "available": bool(available),
                "reason": reason,
                "probe": probe_mode,
                "command": command[0] if command else None,
                "model": model,
                "runtime_python": runtime_python,
            }
            return dict(self._availability)

    def require_available(self):
        status = self.availability()
        if not status["available"]:
            raise VoiceDesignUnavailableError(f"VoiceDesign unavailable: {status['reason']}")
        return status

    def generate(
        self,
        text,
        instruct,
        *,
        output,
        language=None,
        seed=1234,
        model=None,
    ):
        status = self.require_available()
        if not isinstance(text, str) or not text.strip():
            raise ValueError("VoiceDesign text must be a non-empty string")
        if not isinstance(instruct, str) or not instruct.strip():
            raise ValueError("VoiceDesign instruct must be a non-empty string")
        command, default_model, _runtime_python = self._defaults()
        model_value = str(model) if model else default_model
        output_path = Path(output).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        argv = list(command)
        if model_value and self.config.get("pass_model", True):
            argv.extend(["--model", str(model_value)])
        argv.extend(
            [
                "--text",
                text,
                "--instruct",
                instruct,
                "--language",
                str(language or self.config.get("language", "Auto")),
                "--seed",
                str(int(seed)),
                "--output",
                str(output_path),
            ]
        )
        device = self.config.get("device")
        if device:
            argv.extend(["--device", str(device)])
        dtype = self.config.get("dtype")
        if dtype:
            argv.extend(["--dtype", str(dtype)])
        timeout = float(self.config.get("timeout", 900))
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=_base_env(self.config.get("env")),
                check=False,
                cwd=str(self.config.get("cwd")) if self.config.get("cwd") else None,
            )
        except subprocess.TimeoutExpired as error:
            raise VoiceDesignUnavailableError(
                f"VoiceDesign generation timed out after {timeout} seconds"
            ) from error
        except OSError as error:
            raise VoiceDesignUnavailableError(
                f"VoiceDesign command failed to start: {error}"
            ) from error
        if completed.returncode != 0:
            detail = _tail(completed.stderr) or _tail(completed.stdout)
            suffix = f": {detail}" if detail else ""
            raise VoiceDesignUnavailableError(
                f"VoiceDesign generation failed with exit code {completed.returncode}{suffix}"
            )
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise VoiceDesignUnavailableError("VoiceDesign produced no output WAV")
        return {
            "output": str(output_path),
            "sha256": sha256_file(output_path),
            "text": text,
            "instruct": instruct,
            "language": language or self.config.get("language", "Auto"),
            "seed": int(seed),
            "probe": status["probe"],
        }


class DotsTtsAdapter:
    """Thin local adapter for dots.tts synthesis."""

    def __init__(self, config=None):
        self.config = dict(config or {})
        self._lock = threading.Lock()

    def _python(self):
        value = self.config.get("python") or os.environ.get("DOTS_TTS_PYTHON") or sys.executable
        return str(value)

    def _env(self):
        env = _base_env(self.config.get("env"))
        src = self.config.get("dots_tts_src")
        if src:
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(src) + ((os.pathsep + existing) if existing else "")
        return env

    def availability(self):
        if self.config.get("command"):
            command = self.config["command"]
            if not isinstance(command, (list, tuple)) or not command:
                return {"available": False, "reason": "tts.command must be a nonempty argv list"}
            first = Path(str(command[0]))
            if os.path.sep in str(command[0]) and not first.is_file():
                return {"available": False, "reason": f"tts command not found: {command[0]}"}
            return {"available": True, "reason": "configured tts command", "mode": "command"}
        model = self.config.get("model")
        python = self._python()
        src = self.config.get("dots_tts_src")
        reasons = []
        if not Path(python).is_file() and not shutil.which(python):
            reasons.append(f"python not found: {python}")
        if model and not Path(model).exists():
            reasons.append(f"model not found: {model}")
        if src and not Path(src).is_dir():
            reasons.append(f"dots_tts_src not found: {src}")
        if reasons:
            return {"available": False, "reason": "; ".join(reasons), "mode": "python_module"}
        return {
            "available": True,
            "reason": "configured dots.tts runtime files exist",
            "mode": "python_module",
            "model": model,
        }

    def require_available(self):
        status = self.availability()
        if not status.get("available"):
            raise DotsTtsUnavailableError(f"dots.tts unavailable: {status.get('reason')}")
        return status

    def generate(
        self,
        text,
        *,
        output,
        prompt_audio=None,
        prompt_text=None,
        seed=42,
        num_steps=None,
    ):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("TTS text must be a non-empty string")
        output_path = Path(output).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        timeout = float(self.config.get("timeout", 900))
        command_config = self.config.get("command")
        if command_config:
            if not isinstance(command_config, (list, tuple)) or not command_config:
                raise ValueError("tts.command must be a nonempty argv list")
            payload = {
                "text": text,
                "output": str(output_path),
                "seed": int(seed),
            }
            if prompt_audio is not None:
                payload["prompt_audio"] = str(prompt_audio)
            if prompt_text is not None:
                payload["prompt_text"] = str(prompt_text)
            if num_steps is not None:
                payload["num_steps"] = int(num_steps)
            try:
                with self._lock:
                    completed = subprocess.run(
                        [str(part) for part in command_config],
                        input=json.dumps(payload, ensure_ascii=False),
                        text=True,
                        capture_output=True,
                        timeout=timeout,
                        env=_base_env(self.config.get("env")),
                        check=False,
                    )
            except subprocess.TimeoutExpired as error:
                raise DotsTtsUnavailableError(
                    f"dots.tts command timed out after {timeout} seconds"
                ) from error
            except OSError as error:
                raise DotsTtsUnavailableError(f"dots.tts command failed to start: {error}") from error
            if completed.returncode != 0:
                detail = _tail(completed.stderr) or _tail(completed.stdout)
                suffix = f": {detail}" if detail else ""
                raise DotsTtsUnavailableError(
                    f"dots.tts command failed with exit code {completed.returncode}{suffix}"
                )
            if not output_path.is_file() or output_path.stat().st_size == 0:
                raise DotsTtsUnavailableError("dots.tts command produced no output WAV")
            return {
                "output": str(output_path),
                "sha256": sha256_file(output_path),
                "mode": "command",
                "text": text,
                "prompt_audio": str(prompt_audio) if prompt_audio else None,
                "prompt_text": prompt_text,
                "seed": int(seed),
                "num_steps": num_steps,
            }

        self.require_available()
        model = self.config.get("model")
        if not model:
            raise DotsTtsUnavailableError("dots.tts model is not configured")
        steps = int(num_steps if num_steps is not None else self.config.get("num_steps", 10))
        argv = [
            self._python(),
            "-m",
            "dots_tts.cli",
            "--model-name-or-path",
            str(model),
            "--text",
            text,
            "--output",
            str(output_path),
            "--seed",
            str(int(seed)),
            "--num-steps",
            str(steps),
            "--precision",
            str(self.config.get("precision", "bfloat16")),
        ]
        if prompt_audio is not None:
            argv.extend(["--prompt-audio", str(prompt_audio)])
        if isinstance(prompt_text, str) and prompt_text.strip():
            argv.extend(["--prompt-text", prompt_text])
        if self.config.get("language"):
            argv.extend(["--language", str(self.config["language"])])
        if self.config.get("max_generate_length") is not None:
            argv.extend(["--max-generate-length", str(int(self.config["max_generate_length"]))])
        try:
            with self._lock:
                completed = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=self._env(),
                    check=False,
                )
        except subprocess.TimeoutExpired as error:
            raise DotsTtsUnavailableError(
                f"dots.tts timed out after {timeout} seconds"
            ) from error
        except OSError as error:
            raise DotsTtsUnavailableError(f"dots.tts failed to start: {error}") from error
        if completed.returncode != 0:
            detail = _tail(completed.stderr) or _tail(completed.stdout)
            suffix = f": {detail}" if detail else ""
            raise DotsTtsUnavailableError(
                f"dots.tts failed with exit code {completed.returncode}{suffix}"
            )
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise DotsTtsUnavailableError("dots.tts produced no output WAV")
        return {
            "output": str(output_path),
            "sha256": sha256_file(output_path),
            "mode": "python_module",
            "model": str(model),
            "text": text,
            "prompt_audio": str(prompt_audio) if prompt_audio else None,
            "prompt_text": prompt_text,
            "seed": int(seed),
            "num_steps": steps,
            "argv": argv,
        }


class DotsEditAdapter:
    """Thin local adapter for instruction-based dots.tts.edit calls."""

    def __init__(self, config=None):
        self.config = dict(config or {})
        self._lock = threading.Lock()

    def _python(self):
        value = self.config.get("python") or os.environ.get("DOTS_TTS_PYTHON") or sys.executable
        return str(value)

    def _env(self):
        env = _base_env(self.config.get("env"))
        src = self.config.get("dots_tts_src")
        if src:
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(src) + ((os.pathsep + existing) if existing else "")
        return env

    def availability(self):
        if self.config.get("command"):
            command = self.config["command"]
            if not isinstance(command, (list, tuple)) or not command:
                return {"available": False, "reason": "edit.command must be a nonempty argv list"}
            first = Path(str(command[0]))
            if os.path.sep in str(command[0]) and not first.is_file():
                return {"available": False, "reason": f"edit command not found: {command[0]}"}
            return {"available": True, "reason": "configured edit command", "mode": "command"}
        model = self.config.get("model")
        python = self._python()
        src = self.config.get("dots_tts_src")
        reasons = []
        if not Path(python).is_file() and not shutil.which(python):
            reasons.append(f"python not found: {python}")
        if model and not Path(model).exists():
            reasons.append(f"model not found: {model}")
        if src and not Path(src).is_dir():
            reasons.append(f"dots_tts_src not found: {src}")
        if reasons:
            return {"available": False, "reason": "; ".join(reasons), "mode": "python_module"}
        return {
            "available": True,
            "reason": "configured dots.tts.edit runtime files exist",
            "mode": "python_module",
            "model": model,
        }

    def require_available(self):
        status = self.availability()
        if not status.get("available"):
            raise DotsEditUnavailableError(f"dots.tts.edit unavailable: {status.get('reason')}")
        return status

    def edit(
        self,
        source_audio,
        instruction,
        *,
        output,
        source_text=None,
        target_text=None,
        seed=None,
        num_steps=None,
    ):
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("edit instruction must be a non-empty string")
        source_path = Path(source_audio).expanduser()
        if not source_path.is_file():
            raise FileNotFoundError(str(source_path))
        output_path = Path(output).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        timeout = float(self.config.get("timeout", 900))
        command_config = self.config.get("command")
        if command_config:
            if not isinstance(command_config, (list, tuple)) or not command_config:
                raise ValueError("edit.command must be a nonempty argv list")
            payload = {
                "input": str(source_path),
                "output": str(output_path),
                "instruction": instruction,
            }
            if source_text is not None:
                payload["source_text"] = str(source_text)
            if target_text is not None:
                payload["target_text"] = str(target_text)
            if seed is not None:
                payload["seed"] = int(seed)
            if num_steps is not None:
                payload["num_steps"] = int(num_steps)
            try:
                with self._lock:
                    completed = subprocess.run(
                        [str(part) for part in command_config],
                        input=json.dumps(payload, ensure_ascii=False),
                        text=True,
                        capture_output=True,
                        timeout=timeout,
                        env=_base_env(self.config.get("env")),
                        check=False,
                    )
            except subprocess.TimeoutExpired as error:
                raise DotsEditUnavailableError(
                    f"dots.tts.edit command timed out after {timeout} seconds"
                ) from error
            except OSError as error:
                raise DotsEditUnavailableError(
                    f"dots.tts.edit command failed to start: {error}"
                ) from error
            if completed.returncode != 0:
                detail = _tail(completed.stderr) or _tail(completed.stdout)
                suffix = f": {detail}" if detail else ""
                raise DotsEditUnavailableError(
                    f"dots.tts.edit command failed with exit code {completed.returncode}{suffix}"
                )
            if not output_path.is_file() or output_path.stat().st_size == 0:
                raise DotsEditUnavailableError("dots.tts.edit command produced no output WAV")
            return {
                "output": str(output_path),
                "sha256": sha256_file(output_path),
                "mode": "command",
                "input": str(source_path),
                "instruction": instruction,
            }

        self.require_available()
        model = self.config.get("model")
        if not model:
            raise DotsEditUnavailableError("dots.tts.edit model is not configured")
        steps = int(num_steps if num_steps is not None else self.config.get("num_steps", 10))
        edit_seed = int(seed if seed is not None else self.config.get("seed", 20260414))
        argv = [
            self._python(),
            "-m",
            "dots_tts.edit_cli",
            "--model-name-or-path",
            str(model),
            "--source-audio",
            str(source_path),
            "--instruction",
            instruction,
            "--output",
            str(output_path),
            "--precision",
            str(self.config.get("precision", "bfloat16")),
            "--seed",
            str(edit_seed),
            "--num-steps",
            str(steps),
        ]
        if source_text is not None:
            argv.extend(["--source-text", str(source_text)])
        if target_text is not None:
            argv.extend(["--target-text", str(target_text)])
        if self.config.get("max_generate_length") is not None:
            argv.extend(["--max-generate-length", str(int(self.config["max_generate_length"]))])
        try:
            with self._lock:
                completed = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=self._env(),
                    check=False,
                )
        except subprocess.TimeoutExpired as error:
            raise DotsEditUnavailableError(
                f"dots.tts.edit timed out after {timeout} seconds"
            ) from error
        except OSError as error:
            raise DotsEditUnavailableError(f"dots.tts.edit failed to start: {error}") from error
        if completed.returncode != 0:
            detail = _tail(completed.stderr) or _tail(completed.stdout)
            suffix = f": {detail}" if detail else ""
            raise DotsEditUnavailableError(
                f"dots.tts.edit failed with exit code {completed.returncode}{suffix}"
            )
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise DotsEditUnavailableError("dots.tts.edit produced no output WAV")
        return {
            "output": str(output_path),
            "sha256": sha256_file(output_path),
            "mode": "python_module",
            "model": str(model),
            "input": str(source_path),
            "instruction": instruction,
            "source_text": source_text,
            "target_text": target_text,
            "seed": edit_seed,
            "num_steps": steps,
            "argv": argv,
        }
