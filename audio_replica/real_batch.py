import argparse
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import wave
from html import escape
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

legacy = Path(__file__).resolve().parents[2] / "tts-asr-data-agent"
if str(legacy) not in sys.path:
    sys.path.insert(0, str(legacy))
from tts_asr_agent import synth_chain, tag_targets

from . import actions, backgrounds, controller, gates, live_decisions, live_tags, replica_config
from .profile import normalize
from .tts_adapters import DotsEditAdapter, DotsTtsAdapter, VoiceDesignAdapter, sha256_file


def _validate_review_name(name):
    if not isinstance(name, str) or not name or name in (".", ".."):
        raise ValueError("review name must be a single path component")
    path = Path(name)
    if path.is_absolute() or len(path.parts) != 1 or path.name != name:
        raise ValueError("review name must be a single path component")


def _result_has_eval_error(result):
    for candidate in result["candidates"]:
        for issue in candidate["issues"]:
            if issue.startswith("eval_error"):
                return True
    return False


def _has_decision_failure(trace, result):
    for entry in trace:
        if entry.get("error") and entry["error"] != "decision_retry":
            return True
    for candidate in result["candidates"]:
        reason = candidate["review"]["reason"]
        if reason.startswith("decide_error"):
            return True
    return False


def _validate_page_markers(web_dir):
    index_path = Path(web_dir) / "index.html"
    if index_path.is_symlink():
        raise ValueError("web index must not be a symlink")
    content = index_path.read_text(encoding="utf-8")
    start_marker = "<!-- REPLICA:START -->"
    end_marker = "<!-- REPLICA:END -->"
    starts = content.count(start_marker)
    ends = content.count(end_marker)
    if starts != ends or starts > 1:
        raise ValueError("web page has malformed replica markers")
    if starts and content.index(start_marker) > content.index(end_marker):
        raise ValueError("web page replica markers are out of order")


def _wav_duration(path):
    try:
        with wave.open(str(path), "rb") as audio:
            rate = audio.getframerate()
            if rate <= 0:
                return None
            return audio.getnframes() / float(rate)
    except Exception:
        return None


def _positive_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _redact_paths(text, limit=300):
    if not isinstance(text, str):
        return text
    redacted = re.sub(r"/[A-Za-z0-9._\-/]+", "<path>", text)
    return redacted[:limit]


def _safe_adapter_status(status):
    if not isinstance(status, dict):
        return {"available": False, "reason": "status unavailable"}
    return {
        "available": bool(status.get("available")),
        "reason": _redact_paths(status.get("reason")),
        "probe": status.get("probe") or status.get("mode"),
    }


def _voice_key(voice):
    if isinstance(voice, dict):
        if voice.get("kind") == "voice_design" or "instruct" in voice:
            return (
                "voice_design",
                voice.get("instruct"),
                voice.get("language", "Auto"),
                int(voice.get("seed", 1234)),
            )
        return ("external", voice.get("id"), str(voice.get("wav")), voice.get("transcript"))
    return ("raw", json.dumps(voice, sort_keys=True, default=str))


def _turn_key(turn):
    return (
        turn.get("text"),
        int(turn.get("speaker", 0)),
        turn.get("start_sec"),
        float(turn.get("gain_db", 0.0)),
        float(turn.get("rate", 1.0)),
        float(turn.get("pause_sec", 0.0)),
        turn.get("edit") or turn.get("edit_instruction") or turn.get("instruction"),
    )


def _dry_generation_key(recipe):
    voices = recipe.get("voices") if isinstance(recipe.get("voices"), list) else []
    turns = recipe.get("turns") if isinstance(recipe.get("turns"), list) else []
    return {
        "voices": [_voice_key(voice) for voice in voices],
        "turns": [
            _turn_key(turn) for turn in turns if isinstance(turn, dict)
        ],
    }


def _edit_instruction(control, text):
    return actions.compile_edit_instruction(control, text)


def _resample(data, sr, mix_sr, rate):
    import numpy as np

    if len(data) == 0:
        return data
    if sr == mix_sr and rate == 1.0:
        return data.astype("float32", copy=False)
    command = ["sox", "-t", "f32", "-r", str(sr), "-c", "1", "-", "-t", "f32", "-r", str(mix_sr), "-"]
    if rate != 1.0:
        command.extend(["tempo", "-s", str(rate)])
    audio = subprocess.run(command, input=data.astype("float32").tobytes(), stdout=subprocess.PIPE, check=True, timeout=60)
    return np.frombuffer(audio.stdout, dtype="float32")


def _mix_turns(turn_audio_paths, turns, output_path):
    import numpy as np
    import soundfile as sf

    segments = []
    cursor = 0
    mix_sr = None
    for turn, audio_path in zip(turns, turn_audio_paths):
        if not isinstance(turn, dict):
            raise ValueError("turn must be a dict")
        rate = float(turn.get("rate", 1.0))
        if not (0.5 <= rate <= 2.0):
            raise ValueError("rate must be between 0.5 and 2.0")
        start = turn.get("start_sec")
        if start is not None:
            start = float(start)
            if not (0.0 <= start <= 600.0):
                raise ValueError("start_sec must be between 0 and 600")
        pause = float(turn.get("pause_sec", 0.0))
        if not (0.0 <= pause <= 600.0):
            raise ValueError("pause_sec must be between 0 and 600")
        gain = float(turn.get("gain_db", 0.0))
        if not (-60.0 <= gain <= 24.0):
            raise ValueError("gain_db must be between -60 and 24")
        data, sr = sf.read(str(audio_path), dtype="float32", always_2d=False)
        if data.ndim > 1:
            data = data.mean(axis=1, dtype="float32")
        if mix_sr is None:
            mix_sr = int(sr)
        seg = _resample(data, int(sr), mix_sr, rate)
        seg = seg * np.float32(10.0 ** (gain / 20.0))
        if start is None:
            pos = cursor
        else:
            pos = int(round(float(start) * mix_sr))
        segments.append((pos, seg))
        cursor = max(cursor, pos + len(seg)) + int(round(pause * mix_sr))
    if mix_sr is None or not segments:
        raise ValueError("recipe has no turns")
    total = cursor
    mix = np.zeros(total, dtype=np.float32)
    for pos, seg in segments:
        mix[pos:pos + len(seg)] += seg
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(output_path), mix, mix_sr, subtype="FLOAT")
    return output_path


def _asset_path_and_sha(path):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return {"path": str(path), "sha256": sha256_file(path)}


class RealActionRuntime:
    def __init__(
        self,
        *,
        target_tags,
        voice_catalog,
        rir_catalog,
        background_catalog,
        voice_design_adapter,
        tts_adapter,
        edit_adapter,
        case_id,
        allowed_devices,
        max_speakers,
        max_turns,
        expected_text=None,
    ):
        self.target_tags = target_tags
        self.voice_catalog = voice_catalog
        self.rir_catalog = rir_catalog
        self.background_catalog = background_catalog
        self.voice_design = voice_design_adapter
        self.tts_adapter = tts_adapter
        self.edit_adapter = edit_adapter
        self.case_id = case_id
        self.allowed_devices = tuple(allowed_devices)
        self.max_speakers = int(max_speakers)
        self.max_turns = int(max_turns)
        self.expected_text = expected_text

    def resolve_voice(self, operation):
        return self.voice_catalog.resolve(operation)

    def resolve_rir(self, value):
        return self.rir_catalog.resolve(value)

    def resolve_background(self, *, category=None, asset=None, low_interference=None):
        return self.background_catalog.select(
            self.target_tags,
            category=category,
            asset=asset,
            low_interference=low_interference,
            seed_key=self.case_id,
        )

    def require_tts_available(self):
        self.tts_adapter.require_available()

    def require_edit_available(self):
        self.edit_adapter.require_available()


class CandidateAssetRenderer:
    """Deterministic dry/room/mix renderer with full input/output asset records."""

    def __init__(
        self,
        *,
        config,
        row,
        case,
        target_tags,
        original_hashes,
        tts_adapter,
        edit_adapter,
        voice_design_adapter,
        voice_catalog,
        rir_catalog,
        background_catalog,
        initial_recipe,
        cache_root,
        cache_lock,
        dry_precheck=None,
    ):
        self.config = config
        self.row = row
        self.case = case
        self.target_tags = target_tags
        self.target_norm = normalize(target_tags)
        self.dry_precheck = dry_precheck
        self.original_hashes = original_hashes
        self.tts_adapter = tts_adapter
        self.edit_adapter = edit_adapter
        self.voice_design_adapter = voice_design_adapter
        self.voice_catalog = voice_catalog
        self.rir_catalog = rir_catalog
        self.background_catalog = background_catalog
        self.initial_recipe = initial_recipe
        self.cache_root = Path(cache_root)
        self.cache_lock = cache_lock
        self.initial_dry_key = _dry_generation_key(initial_recipe)
        self.device_presets = set(config.get("device_presets") or [])

    def _check_not_original(self, path):
        path_obj = Path(path).expanduser().resolve()
        if not path_obj.is_file():
            raise FileNotFoundError(str(path_obj))
        if sha256_file(path_obj) in self.original_hashes:
            raise ValueError(f"Asset path matches original hashes: {path_obj}")
        return path_obj

    def _cached_tts(self, voice, turn, turn_index, seed):
        cache_dir = self.cache_root / "tts"
        cache_dir.mkdir(parents=True, exist_ok=True)
        descriptor = copy.deepcopy(voice)
        text = turn.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("turn text must be a non-empty string")
        cache_key = {
            "adapter": self.config.get("tts") or {},
            "voice": descriptor,
            "text": text,
            "seed": int(seed),
        }
        if descriptor.get("kind") == "voice_design" or "instruct" in descriptor:
            cache_key["voice_design"] = self.config.get("voice_design") or {}
        digest = hashlib.sha256(
            json.dumps(cache_key, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
        output = cache_dir / f"{digest}.wav"
        call = {
            "turn_index": turn_index,
            "voice": {
                "id": descriptor.get("id"),
                "kind": descriptor.get("kind", "external_voice"),
                "wav": descriptor.get("wav"),
            },
            "text": text,
            "seed": int(seed),
            "output": {"path": str(output)},
            "cached": False,
        }
        if output.is_file() and output.stat().st_size > 0:
            call["cached"] = True
            if "voice_design" in cache_key:
                call.update(kind="voice_design", voice=descriptor, seed=descriptor.get("seed", seed))
            call["output"] = _asset_path_and_sha(output)
            return output, call
        if descriptor.get("kind") == "voice_design" or "instruct" in descriptor:
            with self.cache_lock:
                if not output.is_file() or output.stat().st_size == 0:
                    output.unlink(missing_ok=True)
                    self.voice_design_adapter.generate(
                        text,
                        descriptor.get("instruct", ""),
                        output=output,
                        language=descriptor.get("language"),
                        seed=int(descriptor.get("seed", seed)),
                    )
            call["kind"] = "voice_design"
            call["seed"] = descriptor.get("seed", seed)
            call["instruct"] = descriptor.get("instruct")
            call["language"] = descriptor.get("language", "Auto")
            call["output"] = _asset_path_and_sha(output)
            call.pop("wav", None)
            call.pop("voice", None)
            call["voice"] = {
                "id": descriptor.get("id"),
                "kind": "voice_design",
                "instruct": descriptor.get("instruct"),
                "language": descriptor.get("language", "Auto"),
                "seed": int(descriptor.get("seed", seed)),
            }
            return output, call
        prompt_audio = descriptor.get("wav")
        if not prompt_audio:
            raise ValueError("voice wav must be configured")
        prompt_path = self._check_not_original(prompt_audio)
        cache_key["prompt_audio_sha256"] = sha256_file(prompt_path)
        digest = hashlib.sha256(
            json.dumps(cache_key, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
        output = cache_dir / f"{digest}.wav"
        if output.is_file() and output.stat().st_size > 0:
            call["cached"] = True
            call["output"] = _asset_path_and_sha(output)
            call["input_voice"] = _asset_path_and_sha(prompt_path)
            return output, call
        with self.cache_lock:
            if not output.is_file() or output.stat().st_size == 0:
                output.unlink(missing_ok=True)
                self.tts_adapter.generate(
                    text,
                    prompt_audio=prompt_path,
                    prompt_text=descriptor.get("transcript") or "",
                    output=output,
                    seed=int(seed),
                    num_steps=self.config.get("tts", {}).get("num_steps"),
                )
        call["output"] = _asset_path_and_sha(output)
        call["input_voice"] = _asset_path_and_sha(prompt_path)
        call["prompt_text"] = descriptor.get("transcript") or ""
        return output, call

    def _cached_edit(self, source_path, instruction, *, stage, metadata=None):
        cache_dir = self.cache_root / "edit"
        cache_dir.mkdir(parents=True, exist_ok=True)
        source = Path(source_path)
        source_sha = sha256_file(source)
        edit_meta = copy.deepcopy(metadata or {})
        key = {
            "adapter": self.config.get("edit") or {},
            "source_sha256": source_sha,
            "instruction": instruction,
            "stage": stage,
            "metadata": {
                key: edit_meta[key]
                for key in ("source_text", "target_text", "seed", "num_steps")
                if key in edit_meta
            },
        }
        digest = hashlib.sha256(
            json.dumps(key, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
        output = cache_dir / f"{digest}.wav"
        record = {
            "stage": stage,
            "input": _asset_path_and_sha(source),
            "instruction": instruction,
            "cached": False,
        }
        for field in ("source_text", "target_text", "seed", "num_steps"):
            if field in edit_meta:
                record[field] = edit_meta[field]
        if output.is_file() and output.stat().st_size > 0:
            record["cached"] = True
            record["output"] = _asset_path_and_sha(output)
            return output, record
        with self.cache_lock:
            if not output.is_file() or output.stat().st_size == 0:
                output.unlink(missing_ok=True)
                self.edit_adapter.edit(
                    source,
                    instruction,
                    output=output,
                    source_text=edit_meta.get("source_text"),
                    target_text=edit_meta.get("target_text"),
                    seed=edit_meta.get("seed"),
                    num_steps=edit_meta.get("num_steps"),
                )
        record["output"] = _asset_path_and_sha(output)
        return output, record

    def _apply_recipe_edits(self, current_path, recipe, stage, edit_calls, candidate_dir):
        edits = recipe.get("audio_edits") or []
        if not isinstance(edits, list):
            raise ValueError("audio_edits must be a list")
        current = Path(current_path)
        for index, edit in enumerate(edits):
            if not isinstance(edit, dict):
                raise ValueError("audio edit must be an object")
            source = edit.get("source", "dry")
            if source != stage:
                continue
            instruction = edit.get("instruction")
            if not isinstance(instruction, str) or not instruction.strip():
                raise ValueError("audio edit instruction must be a non-empty string")
            text = self.row["text"]
            if any(edit.get(field, text) != text for field in ("source_text", "target_text")):
                raise ValueError("editor must preserve transcript")
            record_meta = {key: edit[key] for key in ("seed", "num_steps") if key in edit}
            record_meta.update(source_text=text, target_text=text)
            current, record = self._cached_edit(
                current, _edit_instruction(instruction, text), stage=stage, metadata=record_meta
            )
            if stage == "mix":
                output = Path(candidate_dir) / f"mix_edit_{index + 1}.wav"
                shutil.copyfile(current, output)
                current = output
                record["output"] = _asset_path_and_sha(output)
            edit_calls.append(record)
        return current

    def _validate_recipe(self, recipe):
        if not isinstance(recipe, dict):
            raise ValueError("recipe must be a dict")
        voices = recipe.get("voices")
        turns = recipe.get("turns")
        if not isinstance(voices, list) or not voices:
            raise ValueError("voices must be a nonempty list")
        if not isinstance(turns, list) or not turns:
            raise ValueError("turns must be a nonempty list")
        if controller._words(" ".join(turn.get("text", "") for turn in turns)) != controller._words(self.row["text"]):
            raise ValueError("turns must preserve the original word sequence")
        if len({turn.get("speaker", 0) for turn in turns}) > 1 and recipe.get("audio_edits"):
            raise ValueError("use turn-level edits for dialogue to preserve speaker identities")
        device = recipe.get("device")
        if not isinstance(device, str) or device not in self.device_presets:
            raise ValueError(f"device preset not allowed: {device!r}")
        for turn in turns:
            if not isinstance(turn, dict):
                raise ValueError("turn must be a dict")
            speaker = turn.get("speaker", 0)
            if (
                isinstance(speaker, bool)
                or not isinstance(speaker, int)
                or speaker < 0
                or speaker >= len(voices)
            ):
                raise ValueError("turn speaker index out of range")
            if not isinstance(turn.get("text"), str) or not turn.get("text").strip():
                raise ValueError("turn text must be a non-empty string")
        rir_entry = recipe.get("rir")
        if rir_entry is not None:
            if not isinstance(rir_entry, dict) or not rir_entry.get("path"):
                raise ValueError("invalid rir entry")
            self._check_not_original(rir_entry["path"])
        background = recipe.get("background")
        if background is not None:
            if not isinstance(background, dict) or not background.get("path"):
                raise ValueError("invalid background entry")
            self._check_not_original(background["path"])
            self.background_catalog.validate_policy(background, self.target_tags)

    def _voice_assets(self, recipe):
        result = []
        for position, voice in enumerate(recipe.get("voices") or []):
            descriptor = copy.deepcopy(voice) if isinstance(voice, dict) else voice
            if isinstance(descriptor, dict):
                entry = {
                    "slot": position,
                    "id": descriptor.get("id"),
                    "kind": descriptor.get("kind", "external_voice"),
                }
                if descriptor.get("wav"):
                    path = self._check_not_original(descriptor["wav"])
                    entry["wav"] = {"path": str(path), "sha256": sha256_file(path)}
                if descriptor.get("instruct"):
                    entry["instruct"] = descriptor.get("instruct")
                    entry["language"] = descriptor.get("language", "Auto")
                    entry["seed"] = descriptor.get("seed", 1234)
                result.append(entry)
        return result

    def render(self, recipe, folder):
        folder_path = Path(folder)
        folder_path.mkdir(parents=True, exist_ok=True)
        self._validate_recipe(recipe)
        voices_assets = self._voice_assets(recipe)
        rir_entry = recipe.get("rir")
        rir_asset = None
        if rir_entry is not None:
            path = self._check_not_original(rir_entry["path"])
            rir_asset = dict(rir_entry)
            rir_asset["path"] = str(path)
            rir_asset["sha256"] = sha256_file(path)
        background = recipe.get("background")
        bg_asset = None
        if background is not None:
            path = self._check_not_original(background["path"])
            bg_asset = copy.deepcopy(background)
            bg_asset["path"] = str(path)
            bg_asset["sha256"] = sha256_file(path)

        if folder_path.name == "baseline":
            baseline_audio = _asset_path_and_sha(self.row["audio"])
            clean_audio = _asset_path_and_sha(self.row["clean_audio"])
            inputs = [{"role": "clean_audio", **clean_audio}]
            if rir_asset:
                inputs.append({"role": "rir", "path": rir_asset["path"], "sha256": rir_asset["sha256"]})
            if bg_asset:
                inputs.append({"role": "background", "path": bg_asset["path"], "sha256": bg_asset["sha256"]})
            for item in voices_assets:
                if isinstance(item.get("wav"), dict):
                    inputs.append({"role": f"voice[{item['slot']}]", **item["wav"]})
            assets = {
                "candidate_dir": str(folder_path),
                "reused_baseline": True,
                "dry_audio": {**clean_audio, "source": "baseline_clean_reused"},
                "voices": voices_assets,
                "rir": rir_asset,
                "background": bg_asset,
                "tts_calls": [],
                "voice_design_calls": [],
                "edit_calls": [],
                "chain": {"final": baseline_audio},
                "inputs": inputs,
                "outputs": [{"role": "final", **baseline_audio}],
                "final": baseline_audio,
            }
            return {"wav": str(self.row["audio"]), "assets": assets}

        tts_calls = []
        voice_design_calls = []
        edit_calls = []
        dry_reused = False
        if _dry_generation_key(recipe) == self.initial_dry_key and Path(self.row["clean_audio"]).is_file():
            dry_path = Path(self.row["clean_audio"]).expanduser().resolve()
            self._check_not_original(dry_path)
            dry_reused = True
            dry_source = "baseline_clean_reused"
        else:
            turn_audio_paths = []
            seed_base = int(self.config.get("tts", {}).get("seed", self.row["seed"]))
            for turn_index, turn in enumerate(recipe["turns"]):
                speaker = int(turn.get("speaker", 0))
                voice = recipe["voices"][speaker]
                if not isinstance(voice, dict):
                    raise ValueError("recipe voice descriptor must be an object")
                seed = seed_base + speaker * 1000
                raw_path, call = self._cached_tts(voice, turn, turn_index, seed)
                if call.get("kind") == "voice_design":
                    voice_design_calls.append(call)
                else:
                    tts_calls.append(call)
                turn_instruction = (
                    turn.get("edit")
                    or turn.get("edit_instruction")
                    or turn.get("instruction")
                )
                if turn_instruction:
                    raw_path, edit_record = self._cached_edit(
                        raw_path,
                        _edit_instruction(str(turn_instruction), turn["text"]),
                        stage=f"turn_{turn_index}",
                        metadata={"source_text": turn["text"], "target_text": turn["text"]},
                    )
                    edit_calls.append(edit_record)
                turn_audio_paths.append(raw_path)
            dry_mix_path = folder_path / "dry.wav"
            dry_path = _mix_turns(turn_audio_paths, recipe["turns"], dry_mix_path)
            dry_check = self._check_not_original(dry_path)
            dry_path = dry_check
            dry_source = "tts_synthesis"
        dry_path = self._apply_recipe_edits(
            dry_path, recipe, "dry", edit_calls, folder_path
        )
        timing = None
        if recipe.get("fit_duration_sec"):
            import soundfile as sf

            tail = max(0, sf.info(rir_asset["path"]).duration - 1 / 16000) if rir_asset else 0
            target = float(recipe["fit_duration_sec"]) - tail
            if target <= 0:
                raise ValueError("room tail exceeds duration budget")
            duration = sf.info(str(dry_path)).duration
            tempo = min(1.22, max(0.82, duration / target))
            timing = {"input_sec": duration, "target_dry_sec": target, "rir_tail_sec": tail, "tempo": tempo}
            dry_path = _mix_turns([dry_path], [{"rate": tempo}], folder_path / "timed.wav")
            dry_source = "pitch_preserving_tempo"
            dry_reused = False
        dry_asset = _asset_path_and_sha(dry_path)
        dry_asset["source"] = dry_source
        if timing:
            dry_asset["timing"] = timing
        dry_asset["reused_from_baseline"] = dry_reused

        if self.dry_precheck is not None:
            dry_raw = self.dry_precheck(dry_path)
            try:
                dry_norm = normalize(dry_raw)
            except Exception:
                dry_norm = dry_raw if isinstance(dry_raw, dict) else {}
            if not isinstance(dry_norm, dict):
                dry_norm = {}
            precheck = gates.dry_speaker_precheck(self.target_norm, dry_norm)
            if precheck.get("enforced") and not precheck.get("passed"):
                precheck = {
                    **precheck,
                    "passed": False,
                    "tags": dry_norm,
                }
                inputs = []
                outputs = []
                for item in voices_assets:
                    if isinstance(item.get("wav"), dict):
                        inputs.append({"role": f"voice[{item['slot']}]", **item["wav"]})
                if rir_asset:
                    inputs.append(
                        {"role": "rir", "path": rir_asset["path"], "sha256": rir_asset["sha256"]}
                    )
                if bg_asset:
                    inputs.append(
                        {
                            "role": "background",
                            "path": bg_asset["path"],
                            "sha256": bg_asset["sha256"],
                        }
                    )
                for call in tts_calls:
                    if isinstance(call.get("input_voice"), dict):
                        inputs.append(
                            {"role": f"tts_turn_{call['turn_index']}_prompt", **call["input_voice"]}
                        )
                    if isinstance(call.get("output"), dict):
                        outputs.append(
                            {"role": f"tts_turn_{call['turn_index']}", **call["output"]}
                        )
                for call in voice_design_calls:
                    if isinstance(call.get("output"), dict):
                        outputs.append(
                            {
                                "role": f"voice_design_turn_{call['turn_index']}",
                                **call["output"],
                            }
                        )
                for record in edit_calls:
                    inputs.append(
                        {"role": f"edit_input:{record['stage']}", **record["input"]}
                    )
                    if isinstance(record.get("output"), dict):
                        outputs.append(
                            {"role": f"edit_output:{record['stage']}", **record["output"]}
                        )
                outputs.append({"role": "dry_audio", **dry_asset})
                assets = {
                    "candidate_dir": str(folder_path),
                    "reused_baseline": False,
                    "dry_audio": dry_asset,
                    "voices": voices_assets,
                    "rir": rir_asset,
                    "background": bg_asset,
                    "tts_calls": tts_calls,
                    "voice_design_calls": voice_design_calls,
                    "edit_calls": edit_calls,
                    "chain": {
                        "skipped": "dry_speaker_precheck",
                        "failures": list(precheck.get("failures") or []),
                    },
                    "inputs": inputs,
                    "outputs": outputs,
                    "final": None,
                }
                return {"wav": "", "assets": assets, "precheck": precheck}

        device = recipe["device"]
        row_target_snr = self.row.get("noise", {}).get("target_snr_db")
        if row_target_snr is None:
            row_target_snr = (self.case.get("target_spec", {}).get("must_match") or {}).get("snr_db")
        if row_target_snr is None:
            row_target_snr = (self.case.get("target_spec", {}).get("audio_quality") or {}).get("snr_db")
        if row_target_snr is None:
            raise ValueError("baseline target SNR is missing")
        row_target_snr = float(row_target_snr)
        if isinstance(self.case.get("target_spec"), dict):
            target_spec = copy.deepcopy(self.case["target_spec"])
        else:
            target_spec = {
                "must_match": {"snr_db": row_target_snr},
                "soft_acoustic": copy.deepcopy(self.case.get("target") or {}),
            }
        offset = (
            float(recipe.get("snr_offset_db", 0.0))
            + float(recipe.get("snr_db", row_target_snr))
            - row_target_snr
        )
        chain_result = synth_chain.run_synth_chain(
            "chain",
            str(dry_path),
            str(folder_path),
            target_spec=target_spec,
            rir_info=rir_entry or {},
            bg_asset=bg_asset or {},
            preset_name=device,
            snr_offset_db=offset,
            seed=int(self.row["seed"]),
            skip_background=bg_asset is None,
        )
        final_path = Path(chain_result["final"]["final_path"])
        final_path = self._apply_recipe_edits(
            final_path, recipe, "mix", edit_calls, folder_path
        )
        final_asset = _asset_path_and_sha(final_path)

        inputs = []
        outputs = []
        for item in voices_assets:
            if isinstance(item.get("wav"), dict):
                inputs.append({"role": f"voice[{item['slot']}]", **item["wav"]})
        if rir_asset:
            inputs.append({"role": "rir", "path": rir_asset["path"], "sha256": rir_asset["sha256"]})
        if bg_asset:
            inputs.append({"role": "background", "path": bg_asset["path"], "sha256": bg_asset["sha256"]})
        for call in tts_calls:
            if isinstance(call.get("input_voice"), dict):
                inputs.append({"role": f"tts_turn_{call['turn_index']}_prompt", **call["input_voice"]})
            if isinstance(call.get("output"), dict):
                outputs.append({"role": f"tts_turn_{call['turn_index']}", **call["output"]})
        for call in voice_design_calls:
            if isinstance(call.get("output"), dict):
                outputs.append({"role": f"voice_design_turn_{call['turn_index']}", **call["output"]})
        for record in edit_calls:
            inputs.append({"role": f"edit_input:{record['stage']}", **record["input"]})
            if isinstance(record.get("output"), dict):
                outputs.append({"role": f"edit_output:{record['stage']}", **record["output"]})
        outputs.append({"role": "dry_audio", **dry_asset})
        outputs.append({"role": "final", **final_asset})

        chain_assets = {
            "manifest": str(folder_path / "chain" / "chain_manifest.json"),
            "stem": chain_result.get("stem"),
            "scene": chain_result.get("scene"),
            "preset": chain_result.get("preset"),
            "final": chain_result.get("final"),
        }
        assets = {
            "candidate_dir": str(folder_path),
            "reused_baseline": False,
            "dry_audio": dry_asset,
            "voices": voices_assets,
            "rir": rir_asset,
            "background": bg_asset,
            "tts_calls": tts_calls,
            "voice_design_calls": voice_design_calls,
            "edit_calls": edit_calls,
            "chain": chain_assets,
            "inputs": inputs,
            "outputs": outputs,
            "final": final_asset,
        }
        return {"wav": str(final_path), "assets": assets}


def _voice_for_case(config, cases):
    catalog = replica_config.VoiceCatalog(config.get("external_voices") or [])
    for case in cases.values():
        voice = case.get("voice")
        if isinstance(voice, dict) and voice.get("wav") and voice.get("speaker_id"):
            catalog.add_case_voice(voice)
    return catalog


def _rir_catalog(config, cases):
    catalog = replica_config.RirCatalog(config.get("rirs") or [])
    for case in cases.values():
        if isinstance(case.get("rir"), dict):
            catalog.add_case_rir(case["rir"])
    return catalog


def _background_catalog(config, cases):
    explicit_entries = list(config.get("backgrounds") or [])
    for case in cases.values():
        asset = case.get("bg_asset")
        if isinstance(asset, dict) and isinstance(asset.get("path"), str):
            if not any(
                isinstance(item, dict) and item.get("path") == asset["path"]
                for item in explicit_entries
            ):
                explicit_entries.append(asset)
    return replica_config.BackgroundCatalog(
        explicit_entries,
        root=config.get("backgrounds_root"),
        preferred_singing=config.get("low_interference_singing") or [],
        categories=config.get("background_categories"),
    )


def _initial_recipe(row, case, voice_catalog, rir_catalog, background_catalog):
    speaker_id = case["voice"]["speaker_id"]
    voice = voice_catalog.resolve({"voice_id": speaker_id})
    turn = {
        "text": row["text"],
        "speaker": 0,
        "start_sec": None,
        "gain_db": 0.0,
        "rate": 1.0,
        "pause_sec": 0.0,
    }
    rir_entry = rir_catalog.add_case_rir(case["rir"]) if isinstance(case.get("rir"), dict) else None
    bg_entry = background_catalog.add_case_background(row.get("bg_asset") or case.get("bg_asset"))
    noise = row.get("noise") if isinstance(row.get("noise"), dict) else {}
    target_snr = noise.get("target_snr_db")
    if target_snr is None:
        target_snr = (case.get("target_spec", {}).get("must_match") or {}).get("snr_db", 0.0)
    return {
        "voices": [voice],
        "turns": [turn],
        "rir": copy.deepcopy(rir_entry) if rir_entry is not None else None,
        "background": copy.deepcopy(bg_entry) if bg_entry is not None else None,
        "snr_db": float(target_snr),
        "snr_offset_db": float(row.get("snr_offset_db", 0.0)),
        "device": row.get("preset") or "clean",
        "audio_edits": [],
    }


def _decision_context(config, catalog_data, target_tags):
    target_norm = normalize(target_tags)
    voice_design_status = _safe_adapter_status(catalog_data["voice_design"].availability())
    edit_status = _safe_adapter_status(catalog_data["edit"].availability())
    tts_status = _safe_adapter_status(catalog_data["tts"].availability())
    allows_singing = backgrounds.target_allows_singing(target_tags)
    return {
        "mode": "real_batch_v2",
        "actions": [
            "set_audio",
            "reselect_speaker",
            "voice_design",
            "add_speaker",
            "remove_speaker",
            "arrange_turns",
            "edit_audio",
            "clear_edits",
            "select_rir",
            "select_background",
        ],
        "allowed_devices": list(config.get("device_presets") or []),
        "device_presets": list(config.get("device_presets") or []),
        "voices": catalog_data["voices"].summary(),
        "rirs": catalog_data["rirs"].summary(),
        "backgrounds": catalog_data["backgrounds"].summary(),
        "background_categories": list(catalog_data["backgrounds"].categories),
        "singing_policy": {
            "target_allows_singing": allows_singing,
            "allowed_categories": sorted(backgrounds.allowed_background_categories(target_tags)),
            "prefer_low_interference_singing": True,
            "note": "singing background allowed only when target explicitly contains singing; otherwise pure music/ambient only",
        },
        "voice_design": voice_design_status,
        "edit": {**edit_status, "backend": "dots.tts.edit"},
        "tts": tts_status,
        "target_speaker": gates.speaker_requirement(target_norm),
        "hard_gates": {
            "speaker_count_exact": True,
            "per_speaker_gender_composition_exact": True,
            "missing_labels_fail": True,
            "duration_ratio_bounds": [
                gates.DURATION_RATIO_LOWER,
                gates.DURATION_RATIO_UPPER,
            ],
            "duration_ratio_objective": "closer to 1 is better",
        },
        "soft_gates": {
            "pause": {
                "hard_gate": False,
                "source": "silence_segments",
                "metrics": [
                    "leading_silence_sec",
                    "trailing_silence_sec",
                    "internal_silence_sec",
                    "max_internal_pause_sec",
                ],
                "tolerances_sec": {
                    "leading_silence_sec": gates.PAUSE_EDGE_TOLERANCE_SEC,
                    "trailing_silence_sec": gates.PAUSE_EDGE_TOLERANCE_SEC,
                    "internal_silence_sec": gates.PAUSE_INTERNAL_TOTAL_TOLERANCE_SEC,
                    "max_internal_pause_sec": gates.PAUSE_INTERNAL_MAX_TOLERANCE_SEC,
                },
                "note": "non-hard pause diagnostic; modify pauses with Dots TTS Edit pause controls instead of trailing pause_sec",
            }
        },
        "limits": config.get("limits") or {},
        "max_operations": actions.MAX_OPERATIONS,
        "max_speakers": (config.get("limits") or {}).get("max_speakers", actions.MAX_SPEAKERS),
        "max_turns": (config.get("limits") or {}).get("max_turns", actions.MAX_TURNS),
    }


def main():
    from .prepare_live import read_cases, check_assets, sha256

    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    parser.add_argument("--raw-tags-jsonl", type=Path, required=True)
    parser.add_argument("--max-revisions", type=int, default=None)
    parser.add_argument("--review-name", default="review")
    parser.add_argument("--skip-publish", action="store_true")
    parser.add_argument("--voice-trials", type=Path)
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    _validate_review_name(args.review_name)
    run_dir = Path(args.run).resolve()
    config = replica_config.load_replica_config(run_dir, args.config)
    max_revisions = args.max_revisions
    if max_revisions is None:
        max_revisions = int(config.get("max_revisions", 5))
    if max_revisions < 0:
        raise ValueError("max-revisions must be nonnegative")
    review_dir = run_dir / args.review_name
    cases = read_cases(run_dir / "cases.json")
    trials = {}
    if args.voice_trials:
        trials = json.loads(args.voice_trials.read_text(encoding="utf-8"))
        if set(trials) != set(cases) or max_revisions < 2:
            raise ValueError("provide two voice trials per case and a budget of at least two")
        for case_id, pair in trials.items():
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("expected external and designed voice plans")
            for index, plan in enumerate(pair):
                pair[index] = actions.normalize_planner_decision(plan, allowed_devices=config["device_presets"])
                if pair[index]["action"] != "edit" or pair[index].get("base_id") != "baseline":
                    raise ValueError("voice trials must edit the same baseline")
                designed = any("instruct" in op for op in pair[index].get("operations", []))
                if designed != bool(index):
                    raise ValueError("expected external then designed voice")
    original_hashes = check_assets(cases)
    generated_rows = [
        json.loads(line)
        for line in (run_dir / "fresh" / "generated.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    case_ids = [row["case_id"] for row in generated_rows]
    if len(set(case_ids)) != len(case_ids):
        raise ValueError("duplicate generated case_id")
    if set(case_ids) != set(cases):
        raise ValueError("case_id set mismatch")
    for row in generated_rows:
        case = cases[row["case_id"]]
        if case["source"]["sample_id"] != row["source"]:
            raise ValueError("source sample_id mismatch")
        if case["voice"]["speaker_id"] != row["voice"]:
            raise ValueError("voice speaker_id mismatch")
        for asset_path in (row["audio"], row["clean_audio"], row["rir"]["path"], row["bg_asset"]["path"]):
            if sha256(asset_path) in original_hashes:
                raise ValueError(f"Asset path matches original hashes: {asset_path}")
    tag_rows = [
        json.loads(line)
        for line in (run_dir / "sure_baseline_tags.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    manifest_rows = [
        json.loads(line)
        for line in (run_dir / "sure_baseline_manifest.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rows_by_audio = {Path(row["audio"]).resolve(): row for row in generated_rows}
    if len(rows_by_audio) != len(generated_rows):
        raise ValueError("duplicate generated audio")
    tags_by_case = {}
    seen_manifest_audio = set()
    for tag_entry, manifest_row in zip(tag_rows, manifest_rows, strict=True):
        sample = manifest_row["sample"]
        manifest_audio = Path(sample["audio"]["path"]).resolve()
        if manifest_audio in seen_manifest_audio:
            raise ValueError("duplicate manifest entry")
        seen_manifest_audio.add(manifest_audio)
        matched_row = rows_by_audio.get(manifest_audio)
        if matched_row is None:
            raise ValueError("manifest audio mismatch")
        if sample["sample_id"] != matched_row["case_id"]:
            raise ValueError(f"Sample ID mismatch: {sample['sample_id']} != {matched_row['case_id']}")
        if abs(float(tag_entry["basic_acoustic"]["duration_sec"]) - float(matched_row["duration_sec"])) > 0.1:
            raise ValueError("duration mismatch")
        if sha256(manifest_audio) != matched_row["audio_sha256"]:
            raise ValueError("audio_sha256 mismatch")
        tags_by_case[matched_row["case_id"]] = tag_entry
    if set(tags_by_case) != set(case_ids):
        raise ValueError("baseline tag case_id set mismatch")
    source_ids = [row["source"] for row in generated_rows]
    raw_sure_records = tag_targets.load_raw_tags_for_sample_ids(args.raw_tags_jsonl, source_ids)
    if not isinstance(raw_sure_records, dict):
        raise ValueError("raw SURE records must be keyed by source")
    target_tags_by_source = {}
    for source_id in source_ids:
        record = raw_sure_records.get(source_id)
        if not isinstance(record, dict):
            raise ValueError(f"missing raw target dict for source {source_id}")
        target_tags = record.get("tags")
        if not isinstance(target_tags, dict):
            raise ValueError(f"missing raw SURE tags for source {source_id}")
        target_tags_by_source[source_id] = target_tags
    if max_revisions > 0 and not args.skip_publish:
        from .sync_web import DEMO_SOURCES

        if {case_id: case["source"]["sample_id"] for case_id, case in cases.items()} == DEMO_SOURCES:
            _validate_page_markers(legacy / "outputs/demo_similar_audio/web")
    review_dir.mkdir(parents=False, exist_ok=False)

    # Snapshot the explicit resolved configuration for reproducibility.
    (review_dir / "replica_config.resolved.json").write_text(
        json.dumps(replica_config.snapshot_config(config), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    voice_catalog = _voice_for_case(config, cases)
    rir_catalog = _rir_catalog(config, cases)
    background_catalog = _background_catalog(config, cases)
    tts_adapter = DotsTtsAdapter(config.get("tts") or {})
    edit_adapter = DotsEditAdapter(config.get("edit") or {})
    voice_design_adapter = VoiceDesignAdapter(config.get("voice_design") or {})
    catalog_data = {
        "voices": voice_catalog,
        "rirs": rir_catalog,
        "backgrounds": background_catalog,
        "tts": tts_adapter,
        "edit": edit_adapter,
        "voice_design": voice_design_adapter,
    }
    shared = live_tags.BatchedSure(legacy, review_dir / "sure-revision", len(generated_rows))
    cache_root = review_dir / "v2_cache"
    cache_lock = threading.Lock()
    dry_cfg = config.get("dry_tagging") or {}
    dry_groups = dry_cfg.get("groups") if dry_cfg.get("enabled", True) else None
    if dry_groups is not None and not isinstance(dry_groups, list):
        dry_groups = None
    limits = config.get("limits") or {}

    def work(row):
        output_dir = review_dir / row["case_id"]
        decider_config = {
            "device_presets": config.get("device_presets"),
            **(config.get("claude") or {}),
        }
        decider = live_decisions.ClaudeDeepSeek(decider_config)
        try:
            output_dir.mkdir(parents=False, exist_ok=False)
            case = cases[row["case_id"]]
            target_spec = case["target_spec"]
            target_tags = target_tags_by_source[row["source"]]
            target_norm = normalize(target_tags)
            initial_recipe = _initial_recipe(
                row, case, voice_catalog, rir_catalog, background_catalog
            )
            original_duration = _positive_number(case.get("source", {}).get("duration_sec"))
            if original_duration is None:
                original_duration = _positive_number(_wav_duration(case["source"]["audio"]))
            if original_duration is None:
                original_duration = _positive_number(target_norm.get("duration_sec"))
            decision_context = _decision_context(config, catalog_data, target_tags)
            runtime = RealActionRuntime(
                target_tags=target_tags,
                voice_catalog=voice_catalog,
                rir_catalog=rir_catalog,
                background_catalog=background_catalog,
                voice_design_adapter=voice_design_adapter,
                tts_adapter=tts_adapter,
                edit_adapter=edit_adapter,
                case_id=row["case_id"],
                allowed_devices=config.get("device_presets") or actions.DEFAULT_DEVICES,
                max_speakers=int(
                    limits.get("max_speakers", actions.MAX_SPEAKERS)
                ),
                max_turns=int(limits.get("max_turns", actions.MAX_TURNS)),
                expected_text=row["text"],
            )
            precheck_groups = list(dry_groups) if dry_groups else ["speaker"]

            def dry_precheck(path):
                return shared.tagger(path, groups=precheck_groups)

            renderer = CandidateAssetRenderer(
                config=config,
                row=row,
                case=case,
                target_tags=target_tags,
                original_hashes=original_hashes,
                tts_adapter=tts_adapter,
                edit_adapter=edit_adapter,
                voice_design_adapter=voice_design_adapter,
                voice_catalog=voice_catalog,
                rir_catalog=rir_catalog,
                background_catalog=background_catalog,
                initial_recipe=initial_recipe,
                cache_root=cache_root,
                cache_lock=cache_lock,
                dry_precheck=dry_precheck,
            )
            request = {
                "text": row["text"],
                "mode": "instance",
                "target_tags": target_tags,
                "recipe": initial_recipe,
                "original_duration_sec": original_duration,
                "decision_context": decision_context,
                "voice_trials": trials.get(row["case_id"], []),
                "max_consecutive_rejects": config.get("max_consecutive_rejects"),
            }
            if dry_groups:
                request["dry_tag_groups"] = list(dry_groups)
            baseline_audio = Path(row["audio"]).resolve()
            baseline_tags = tags_by_case[row["case_id"]]

            def render(recipe, folder):
                return renderer.render(recipe, folder)

            def tag(path, groups=None):
                if Path(path).resolve() == baseline_audio and groups is None:
                    return baseline_tags
                return shared.tagger(path, groups=groups)

            def apply_action(base_recipe, plan, candidate_id):
                result = actions.execute_operations(base_recipe, plan, runtime)
                if trials and candidate_id in ("rev_1", "rev_2"):
                    result["recipe"]["fit_duration_sec"] = original_duration
                    decider.trace.append({"role": "voice_trial", "model": "controlled_comparison", "decision": plan})
                result["candidate_id"] = candidate_id
                return result

            result = controller.run(
                request,
                output_dir,
                decider,
                render,
                tag,
                max_revisions=max_revisions,
                max_probes=int(config.get("max_probes", 0)),
                apply_action=apply_action,
            )
            if _result_has_eval_error(result):
                raise RuntimeError("result contains eval_error")
            if _has_decision_failure(decider.trace, result):
                raise RuntimeError("decision failure")
            if not (output_dir / "best.wav").exists() and not (output_dir / "preview.wav").exists():
                raise RuntimeError("missing selected best.wav or preview.wav")
            return row["case_id"]
        finally:
            try:
                if output_dir.is_dir():
                    (output_dir / "trace.json").write_text(
                        json.dumps(decider.trace, ensure_ascii=False, indent=2, default=str),
                        encoding="utf-8",
                    )
            finally:
                shared.finish()

    with ThreadPoolExecutor(max_workers=len(generated_rows)) as executor:
        completed = list(executor.map(work, generated_rows))
    print(f"completed {len(completed)} cases in {review_dir}")
    from .sync_web import DEMO_SOURCES, publish

    if (
        max_revisions > 0
        and not args.skip_publish
        and {case_id: case["source"]["sample_id"] for case_id, case in cases.items()} == DEMO_SOURCES
    ):
        publish(run_dir, legacy / "outputs/demo_similar_audio/web", args.review_name)


if __name__ == "__main__":
    main()
