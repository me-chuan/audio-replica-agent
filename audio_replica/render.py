import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from . import backgrounds
from .tts_adapters import VoiceDesignAdapter, sha256_file


class Renderer:
    def __init__(self, config, ranked_pool, run_dir, target_tags=None):
        self.config = config or {}
        self.pool = self.config.get("pool") or []
        self.ranked_pool = ranked_pool
        self.run_dir = Path(run_dir)
        self.target_tags = target_tags
        self.cache_dir = self.run_dir / "tts_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        presets = self.config.get("device_presets") or []
        if not presets:
            raise ValueError("device_presets must be configured")
        self.presets = set(str(x) for x in presets)
        self._voice_design_adapter = None

    @staticmethod
    def _idx(value, n, name):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value >= n:
            raise ValueError(f"{name} index out of range")
        return value

    @staticmethod
    def _run(cmd, payload):
        if not isinstance(cmd, list) or not cmd:
            raise ValueError("command must be a nonempty list")
        env = os.environ.copy()
        env.pop("DEEPSEEK_API_KEY", None)
        subprocess.run(
            cmd,
            input=json.dumps(payload).encode("utf-8"),
            check=True,
            env=env,
            timeout=600,
        )

    def _pool_voice(self, idx):
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0:
            raise ValueError("voice index must be nonnegative")
        rp = self.ranked_pool
        if rp:
            if idx >= len(rp):
                raise ValueError("voice index out of range")
            item = rp[idx]
            if isinstance(item, dict):
                return item
            if isinstance(item, str):
                for voice in self.pool:
                    if voice.get("id") == item:
                        return voice
                raise ValueError("ranked voice id not found")
            if isinstance(item, int) and not isinstance(item, bool):
                return self.pool[self._idx(item, len(self.pool), "pool")]
            raise ValueError("unsupported ranked pool entry")
        return self.pool[self._idx(idx, len(self.pool), "pool")]

    def _resolve_voice_ref(self, value):
        if isinstance(value, int) and not isinstance(value, bool):
            return self._pool_voice(value)
        if isinstance(value, str):
            if self.ranked_pool:
                for position, item in enumerate(self.ranked_pool):
                    if isinstance(item, dict) and item.get("id") == value:
                        return item
                    if isinstance(item, str) and item == value:
                        for voice in self.pool:
                            if voice.get("id") == value:
                                return voice
            for voice in self.pool:
                if isinstance(voice, dict) and voice.get("id") == value:
                    return voice
            raise ValueError("voice id not found")
        if isinstance(value, dict):
            kind = value.get("kind")
            if kind == "pool_voice":
                pool_ref = value.get("pool_ref")
                if not isinstance(pool_ref, int) or isinstance(pool_ref, bool) or pool_ref < 0:
                    raise ValueError("pool_voice descriptor requires nonnegative pool_ref")
                return self._pool_voice(pool_ref)
            if kind == "voice_design" or "instruct" in value:
                instruct = value.get("instruct")
                if not isinstance(instruct, str) or not instruct.strip():
                    raise ValueError("voice_design voice requires nonempty instruct")
                return value
            wav = value.get("wav")
            if not isinstance(wav, str) or not wav:
                raise ValueError("voice descriptor requires wav or voice_design instruct")
            return value
        raise ValueError("unsupported voice reference")

    def _voice_design_adapter_instance(self):
        if self._voice_design_adapter is None:
            self._voice_design_adapter = VoiceDesignAdapter(
                self.config.get("voice_design") or {}
            )
        return self._voice_design_adapter

    def _voice_design_turn_audio(self, recipe, turn, voice):
        text = turn.get("text")
        if not isinstance(text, str):
            raise ValueError("turn text must be a string")
        instruction = (
            turn.get("edit")
            or turn.get("edit_instruction")
            or turn.get("instruction")
            or recipe.get("edit_instruction")
            or recipe.get("instruction")
        )
        edit_cmd = self.config.get("edit_command")
        key_payload = {
            "voice_design": voice,
            "voice_design_config": self.config.get("voice_design") or {},
            "text": text,
        }
        if instruction and edit_cmd:
            key_payload["edit"] = edit_cmd
            key_payload["instruction"] = str(instruction)
        digest = hashlib.sha256(
            json.dumps(key_payload, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
        final = self.cache_dir / f"{digest}.wav"
        if final.exists():
            return final
        adapter = self._voice_design_adapter_instance()
        adapter.require_available()
        raw_key = {"voice_design": voice, "voice_design_config": self.config.get("voice_design") or {}, "text": text}
        raw_digest = hashlib.sha256(
            json.dumps(raw_key, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()
        raw = self.cache_dir / f"{raw_digest}.wav"
        if not raw.exists():
            adapter.generate(
                text,
                voice.get("instruct", ""),
                output=raw,
                language=voice.get("language"),
                seed=int(voice.get("seed", 1234)),
            )
        if instruction and edit_cmd:
            self._run(
                edit_cmd,
                {
                    "input": str(raw),
                    "output": str(final),
                    "instruction": str(instruction),
                },
            )
            return final
        return raw

    def _turn_audio(self, recipe, turn, voice):
        if isinstance(voice, dict) and (
            voice.get("kind") == "voice_design" or "instruct" in voice
        ):
            return self._voice_design_turn_audio(recipe, turn, voice)
        text = turn.get("text")
        if not isinstance(text, str):
            raise ValueError("turn text must be a string")
        prompt_audio = voice.get("wav")
        if not prompt_audio:
            raise ValueError("voice wav must be configured")
        prompt_text = voice.get("transcript", "")
        instruction = (
            turn.get("edit")
            or turn.get("edit_instruction")
            or turn.get("instruction")
            or recipe.get("edit_instruction")
            or recipe.get("instruction")
        )
        tts_cmd, edit_cmd = self.config.get("tts_command"), self.config.get("edit_command")
        raw_key = {
            "tts": tts_cmd,
            "text": text,
            "prompt_audio": str(prompt_audio),
            "prompt_text": prompt_text,
        }
        key = dict(raw_key)
        if instruction and edit_cmd:
            key.update(edit=edit_cmd, instruction=str(instruction))
        digest = hashlib.sha256(
            json.dumps(key, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        final = self.cache_dir / f"{digest}.wav"
        if final.exists():
            return final
        payload = {
            "text": text,
            "prompt_audio": str(prompt_audio),
            "prompt_text": prompt_text,
        }
        if instruction and edit_cmd:
            raw_digest = hashlib.sha256(
                json.dumps(raw_key, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            raw = self.cache_dir / f"{raw_digest}.wav"
            if not raw.exists():
                self._run(tts_cmd, {**payload, "output": str(raw)})
            self._run(
                edit_cmd,
                {
                    "input": str(raw),
                    "output": str(final),
                    "instruction": str(instruction),
                },
            )
        else:
            self._run(tts_cmd, {**payload, "output": str(final)})
        return final

    @staticmethod
    def _resample(data, sr, mix_sr, rate):
        import numpy as np

        if len(data) == 0:
            return data
        out_len = max(1, int(round(len(data) * mix_sr / (sr * rate))))
        if out_len == len(data) and sr == mix_sr and rate == 1.0:
            return data.astype(np.float32, copy=False)
        src = np.arange(out_len, dtype=np.float64) * (sr * rate / mix_sr)
        return np.interp(src, np.arange(len(data), dtype=np.float64), data).astype(
            np.float32
        )

    def _mix(self, recipe, voices, mix_path):
        import numpy as np
        import soundfile as sf

        for turn in recipe["turns"]:
            if not isinstance(turn, dict):
                raise ValueError("turn must be a dict")
            self._idx(turn.get("speaker", 0), len(voices), "speaker")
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
        segments, cursor, mix_sr = [], 0, None
        for turn in recipe["turns"]:
            if not isinstance(turn, dict):
                raise ValueError("turn must be a dict")
            spk = self._idx(turn.get("speaker", 0), len(voices), "speaker")
            path = self._turn_audio(recipe, turn, voices[spk])
            data, sr = sf.read(str(path), dtype="float32", always_2d=False)
            if data.ndim > 1:
                data = data.mean(axis=1, dtype=np.float32)
            if mix_sr is None:
                mix_sr = int(sr)
            rate = float(turn.get("rate", 1.0))
            if rate <= 0:
                raise ValueError("rate must be positive")
            seg = self._resample(data, int(sr), mix_sr, rate)
            seg = seg * np.float32(10.0 ** (float(turn.get("gain_db", 0.0)) / 20.0))
            start = turn.get("start_sec")
            if start is None:
                pos = cursor
            else:
                start = float(start)
                if start < 0:
                    raise ValueError("start_sec must be nonnegative")
                pos = int(round(start * mix_sr))
            pause = float(turn.get("pause_sec", 0.0))
            if pause < 0:
                raise ValueError("pause_sec must be nonnegative")
            segments.append((pos, seg))
            cursor = max(cursor, pos + len(seg)) + int(round(pause * mix_sr))
        if mix_sr is None:
            raise ValueError("recipe has no turns")
        total = max(pos + len(seg) for pos, seg in segments)
        mix = np.zeros(total, dtype=np.float32)
        for pos, seg in segments:
            mix[pos : pos + len(seg)] += seg
        sf.write(str(mix_path), mix, mix_sr, subtype="FLOAT")

    def _choice(self, value, key, name):
        if value is None:
            return None
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("invalid " + name)
        items = self.config.get(key) or []
        value = items[self._idx(value, len(items), name)]
        if isinstance(value, str):
            return {"path": value}
        if isinstance(value, dict):
            return dict(value)
        raise ValueError("invalid " + name)

    def _background_entries(self):
        entries = []
        for index, item in enumerate(self.config.get("backgrounds") or []):
            if isinstance(item, str):
                entry = {
                    "id": f"{Path(item).parent.name}/{Path(item).stem}",
                    "path": item,
                    "category": Path(item).parent.name,
                    "config_index": index,
                }
            elif isinstance(item, dict):
                entry = dict(item)
                entry.setdefault("path", item.get("path"))
                entry.setdefault("category", Path(str(item.get("path", ""))).parent.name)
                entry.setdefault(
                    "id", f"{entry['category']}/{Path(str(entry['path'])).stem}"
                )
                entry["config_index"] = index
            else:
                continue
            entries.append(entry)
        return entries

    def _validate_background_entry(self, entry):
        if self.target_tags is None:
            return entry
        category = entry.get("category")
        if category == "speech":
            raise backgrounds.BackgroundPolicyError("speech background is not allowed")
        if category == "singing" and not backgrounds.target_allows_singing(self.target_tags):
            raise backgrounds.BackgroundPolicyError(
                "singing background is not allowed: target labels do not explicitly contain singing"
            )
        if (
            category in backgrounds.BACKGROUND_CATEGORIES
            and category not in backgrounds.allowed_background_categories(self.target_tags)
        ):
            raise backgrounds.BackgroundPolicyError(
                f"background category {category!r} is not allowed for target"
            )
        return entry

    def _background(self, recipe):
        value = recipe.get("background")
        if value is None:
            return None
        entries = self._background_entries()
        if isinstance(value, int) and not isinstance(value, bool):
            selected = self._choice(value, "backgrounds", "background")
            entry = entries[value] if 0 <= value < len(entries) else {"path": selected.get("path"), "category": selected.get("category")}
            return self._validate_background_entry(entry)
        if isinstance(value, str):
            if value == "speech":
                raise backgrounds.BackgroundPolicyError("speech background is not allowed")
            if (
                value == "singing"
                and self.target_tags is not None
                and not backgrounds.target_allows_singing(self.target_tags)
            ):
                raise backgrounds.BackgroundPolicyError(
                    "singing background is not allowed: target labels do not explicitly contain singing"
                )
            matching_id = [entry for entry in entries if entry["id"] == value or value in (Path(str(entry["path"])).stem, Path(str(entry["path"])).name)]
            if matching_id:
                return self._validate_background_entry(matching_id[0])
            matching_category = [entry for entry in entries if entry.get("category") == value]
            if not matching_category:
                raise ValueError("invalid background")
            if self.target_tags is not None:
                chosen = backgrounds.choose_background(
                    entries,
                    self.target_tags,
                    category=value,
                    preferred_singing=self.config.get("low_interference_singing") or [],
                )
                index = chosen.get("config_index")
                for entry in matching_category:
                    if entry.get("path") == chosen.get("path"):
                        return entry
                if index is not None and index < len(entries):
                    return entries[index]
            return self._validate_background_entry(matching_category[0])
        if isinstance(value, dict):
            entry = dict(value)
            if not entry.get("category") and entry.get("path"):
                entry["category"] = Path(str(entry["path"])).parent.name
            return self._validate_background_entry(entry)
        raise ValueError("invalid background")

    def _device(self, recipe):
        presets = self.config.get("device_presets") or []
        device = recipe.get("device", presets[0] if presets else None)
        if not isinstance(device, str) or device not in self.presets:
            raise ValueError("device preset not allowed")
        return device

    def _apply_audio_edits(self, current_path, edits, candidate_dir, stage, records):
        if not edits:
            return current_path
        edit_cmd = self.config.get("edit_command")
        if not isinstance(edit_cmd, list) or not edit_cmd:
            raise ValueError("edit_command must be configured for audio edit instructions")
        candidate_dir = Path(candidate_dir)
        candidate_dir.mkdir(parents=True, exist_ok=True)
        current = Path(current_path)
        for index, edit in enumerate(edits):
            if not isinstance(edit, dict):
                raise ValueError("audio edit must be an object")
            instruction = edit.get("instruction")
            if not isinstance(instruction, str) or not instruction.strip():
                raise ValueError("audio edit instruction must be a nonempty string")
            output = candidate_dir / f"edit_{stage}_{index + 1}.wav"
            payload = {
                "input": str(current),
                "output": str(output),
                "instruction": instruction,
            }
            for field in ("source_text", "target_text"):
                if field in edit and edit[field] is not None:
                    payload[field] = edit[field]
            for field in ("seed", "num_steps"):
                if field in edit and edit[field] is not None:
                    payload[field] = edit[field]
            self._run(edit_cmd, payload)
            records.append(
                {
                    "stage": stage,
                    "input": {"path": str(current), "sha256": sha256_file(current) if current.is_file() else None},
                    "output": {"path": str(output), "sha256": sha256_file(output) if output.is_file() else None},
                    "instruction": instruction,
                    "source": edit.get("source", stage),
                }
            )
            current = output
        return current

    def _render_impl(self, recipe, candidate_dir):
        if not isinstance(recipe, dict):
            raise ValueError("recipe must be a dict")
        raw_voices = recipe.get("voices")
        if not isinstance(raw_voices, list) or not raw_voices:
            raise ValueError("voices must be a nonempty list")
        voices = [self._resolve_voice_ref(i) for i in raw_voices]
        turns = recipe.get("turns")
        if not isinstance(turns, list) or not turns:
            raise ValueError("turns must be a nonempty list")
        device = self._device(recipe)
        candidate_dir = Path(candidate_dir)
        candidate_dir.mkdir(parents=True, exist_ok=True)
        mix_dir = self.run_dir / "mixes"
        mix_dir.mkdir(parents=True, exist_ok=True)
        seed = json.dumps(recipe, sort_keys=True, default=str, separators=(",", ":")) + str(candidate_dir)
        mix_path = mix_dir / (hashlib.sha256(seed.encode()).hexdigest()[:16] + ".wav")
        self._mix(recipe, voices, mix_path)
        edit_records = []
        dry_path = Path(mix_path)
        raw_edits = recipe.get("audio_edits")
        if raw_edits is None:
            raw_edits = []
        if "audio_edit" in recipe and isinstance(recipe["audio_edit"], dict):
            raw_edits = [recipe["audio_edit"], *raw_edits]
        if not isinstance(raw_edits, list):
            raise ValueError("audio_edits must be a list")
        dry_edits = [
            edit for edit in raw_edits
            if isinstance(edit, dict) and edit.get("source", "dry") == "dry"
        ]
        mix_edits = [
            edit for edit in raw_edits
            if isinstance(edit, dict) and edit.get("source", "dry") == "mix"
        ]
        dry_path = self._apply_audio_edits(dry_path, dry_edits, candidate_dir, "dry", edit_records)
        rir_info = self._choice(recipe.get("rir"), "rir_paths", "rir")
        if isinstance(recipe.get("rir"), str):
            rir_value = recipe["rir"]
            matches = [
                path for path in (self.config.get("rir_paths") or [])
                if isinstance(path, str) and rir_value in (Path(path).stem, Path(path).name, path)
            ]
            if not matches:
                raise ValueError("invalid rir")
            rir_info = {"path": matches[0]}
        elif isinstance(recipe.get("rir"), dict):
            rir_info = dict(recipe["rir"])
            if not rir_info.get("path"):
                raise ValueError("invalid rir")
        bg_asset = self._background(recipe)
        snr = recipe.get("snr_db")
        target_spec = {"snr_db": float(snr) if snr is not None else None}
        snr_offset = float(recipe.get("snr_offset_db", 0.0))
        skip_bg = True if bg_asset is None else bool(recipe.get("skip_background", False))
        synth_repo = self.config.get("synth_repo")
        if not synth_repo:
            raise ValueError("synth_repo must be configured")
        if str(synth_repo) not in sys.path:
            sys.path.insert(0, str(synth_repo))
        from tts_asr_agent.synth_chain import run_synth_chain

        result = run_synth_chain(
            "chain",
            str(dry_path),
            candidate_dir,
            target_spec=target_spec,
            rir_info=rir_info,
            bg_asset=bg_asset or {},
            preset_name=device,
            snr_offset_db=snr_offset,
            skip_background=skip_bg,
        )
        try:
            final = Path(result["final"]["final_path"])
        except (KeyError, TypeError) as exc:
            raise ValueError("synth_chain returned invalid result") from exc
        final = self._apply_audio_edits(final, mix_edits, candidate_dir, "mix", edit_records)
        final = Path(final)
        inputs = []
        outputs = []
        for position, voice in enumerate(voices):
            if isinstance(voice, dict):
                if voice.get("wav"):
                    inputs.append({"role": f"voice[{position}]", "path": str(voice["wav"])})
            elif isinstance(voice, int):
                item = self._pool_voice(voice)
                if isinstance(item, dict) and item.get("wav"):
                    inputs.append({"role": f"voice[{position}]", "path": str(item["wav"])})
        if rir_info and rir_info.get("path"):
            inputs.append({"role": "rir", "path": str(rir_info["path"])})
        if bg_asset and bg_asset.get("path"):
            inputs.append({"role": "background", "path": str(bg_asset["path"])})
        for item in inputs:
            if Path(item["path"]).is_file():
                item["sha256"] = sha256_file(item["path"])
        outputs.append({"role": "dry_audio", "path": str(dry_path), "sha256": sha256_file(dry_path)})
        for record in edit_records:
            inputs.append({"role": f"audio_edit_input:{record['stage']}", **record["input"]})
            outputs.append({"role": f"audio_edit_output:{record['stage']}", **record["output"]})
        outputs.append(
            {
                "role": "final",
                "path": str(final),
                "sha256": sha256_file(final) if final.is_file() else None,
            }
        )
        assets = {
            "dry_audio": {"path": str(dry_path), "sha256": sha256_file(dry_path)},
            "rir": rir_info,
            "background": bg_asset,
            "edit_calls": edit_records,
            "inputs": inputs,
            "outputs": outputs,
            "chain": {
                "manifest": str(Path(candidate_dir) / "chain" / "chain_manifest.json"),
                "final": result.get("final"),
                "scene": result.get("scene"),
                "stem": result.get("stem"),
                "preset": result.get("preset"),
            },
            "final": {"path": str(final), "sha256": sha256_file(final) if final.is_file() else None},
        }
        return final, assets

    def render_with_assets(self, recipe, candidate_dir):
        final, assets = self._render_impl(recipe, candidate_dir)
        return {"wav": str(final), "assets": assets}

    def __call__(self, recipe, candidate_dir):
        final, _assets = self._render_impl(recipe, candidate_dir)
        return final
