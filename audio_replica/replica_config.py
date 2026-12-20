"""Explicit V2 configuration and deterministic asset catalogs.

Old runs that only contain ``cases.json``/``fresh/generated.jsonl`` still work:
when no ``replica_config.json`` or ``--config`` is given, the effective
configuration is derived explicitly from the sibling checkouts and snapshotted
into the review directory.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path

from . import backgrounds
from .actions import DEFAULT_DEVICES, MAX_SPEAKERS, MAX_TURNS
from .profile import normalize

DEFAULT_BACKGROUND_CATEGORIES = (
    "animal",
    "channel_environment",
    "formless",
    "mechanical",
    "music",
    "nature",
    "singing",
)


def _repo_root():
    return Path(__file__).resolve().parents[1]


def sibling_paths():
    base = _repo_root().parent
    return {
        "repo": _repo_root(),
        "legacy": base / "tts-asr-data-agent",
        "dots": base / "dots-tts",
        "qwen": base / "qwen3-tts",
        "assets": base / "assets",
    }


def _deep_merge(base, override):
    if not isinstance(base, dict) or not isinstance(override, dict):
        return copy.deepcopy(override)
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _load_refs_manifest(path):
    path = Path(path)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    refs = data.get("refs") if isinstance(data, dict) else data
    if not isinstance(refs, list):
        return []
    entries = []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        speaker_id = ref.get("speaker_id") or ref.get("id")
        wav = ref.get("wav")
        if not isinstance(speaker_id, str) or not speaker_id or not isinstance(wav, str):
            continue
        entry = dict(ref)
        entry["id"] = speaker_id
        entry["wav"] = wav
        entry.setdefault("transcript", ref.get("transcript") or "")
        if "tags" not in entry and ref.get("gender"):
            entry["tags"] = {
                "speaker": {
                    "profiles": [
                        {
                            "speaker_id": speaker_id,
                            "gender": ref.get("gender"),
                        }
                    ]
                }
            }
        entries.append(entry)
    return entries


def derive_default_config():
    paths = sibling_paths()
    refs_path = paths["legacy"] / "outputs" / "round1_refs" / "refs.json"
    background_root = paths["legacy"] / "outputs" / "_shared_scaper_assets" / "background"
    dots_python = paths["dots"] / ".venv-k100" / "bin" / "python"
    if not dots_python.is_file():
        dots_python = Path(sys.executable)
    qwen_python = paths["qwen"] / ".venv-k100" / "bin" / "python"
    voice_design_command = [str(paths["qwen"] / "run.sh")] if (paths["qwen"] / "run.sh").is_file() else None
    return {
        "schema_version": "audio-replica-v2/v1",
        "device_presets": list(DEFAULT_DEVICES),
        "external_voices": _load_refs_manifest(refs_path),
        "voice_manifest": str(refs_path) if refs_path.is_file() else None,
        "rirs": [],
        "backgrounds": [],
        "backgrounds_root": str(background_root) if background_root.is_dir() else None,
        "low_interference_singing": [],
        "background_categories": list(DEFAULT_BACKGROUND_CATEGORIES),
        "tts": {
            "model": str(paths["dots"] / "models" / "dots.tts-base"),
            "dots_tts_src": str(paths["dots"] / "src"),
            "python": str(dots_python),
            "precision": "bfloat16",
            "num_steps": 10,
        },
        "edit": {
            "model": str(paths["dots"] / "models" / "dots.tts.edit"),
            "dots_tts_src": str(paths["dots"] / "src"),
            "python": str(dots_python),
            "precision": "bfloat16",
            "num_steps": 10,
        },
        "voice_design": {
            "enabled": True,
            "root": str(paths["qwen"]),
            "model": str(paths["qwen"] / "models" / "Qwen3-TTS-12Hz-1.7B-VoiceDesign"),
            "command": voice_design_command,
            "runtime_python": str(qwen_python) if qwen_python.is_file() else None,
            "language": "Auto",
        },
        "dry_tagging": {"enabled": True, "groups": ["speaker"]},
        "limits": {
            "max_operations": 8,
            "max_speakers": MAX_SPEAKERS,
            "max_turns": MAX_TURNS,
        },
        "max_revisions": 5,
        "max_probes": 0,
        "max_consecutive_rejects": None,
        "claude": {},
    }


def _resolve_path(value, base_dir):
    if not isinstance(value, str) or not value.strip():
        return value
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(base_dir) / path
    return str(path.resolve())


def _resolve_argv(value, base_dir):
    if not isinstance(value, list) or not value:
        return value
    argv = list(value)
    first = argv[0]
    if isinstance(first, str) and (first.startswith(".") or os.path.sep in first):
        argv[0] = _resolve_path(first, base_dir)
    return argv


def resolve_config_paths(config, base_dir):
    base_dir = Path(base_dir).resolve()
    resolved = copy.deepcopy(config)
    manifest = resolved.get("voice_manifest")
    if isinstance(manifest, str) and manifest.strip():
        manifest_value = _resolve_path(manifest, base_dir)
        resolved["voice_manifest"] = manifest_value
        if not resolved.get("external_voices"):
            resolved["external_voices"] = _load_refs_manifest(manifest_value)
    voices = resolved.get("external_voices")
    if isinstance(voices, list):
        normalized_voices = []
        for entry in voices:
            if not isinstance(entry, dict):
                raise ValueError("external_voices entries must be objects")
            item = dict(entry)
            if not item.get("id") and isinstance(item.get("speaker_id"), str):
                item["id"] = item["speaker_id"]
            if isinstance(item.get("wav"), str):
                item["wav"] = _resolve_path(item["wav"], base_dir)
            normalized_voices.append(item)
        resolved["external_voices"] = normalized_voices
    if isinstance(resolved.get("backgrounds_root"), str):
        resolved["backgrounds_root"] = _resolve_path(resolved["backgrounds_root"], base_dir)
    for key in ("rirs", "backgrounds"):
        value = resolved.get(key)
        if not isinstance(value, list):
            continue
        entries = []
        for entry in value:
            if isinstance(entry, str):
                entries.append(_resolve_path(entry, base_dir))
            elif isinstance(entry, dict):
                item = dict(entry)
                if isinstance(item.get("path"), str):
                    item["path"] = _resolve_path(item["path"], base_dir)
                entries.append(item)
            else:
                raise ValueError(f"{key} entries must be paths or objects")
        resolved[key] = entries
    for section in ("tts", "edit"):
        block = resolved.get(section)
        if not isinstance(block, dict):
            continue
        for field in ("model", "dots_tts_src", "python", "script"):
            if isinstance(block.get(field), str):
                block[field] = _resolve_path(block[field], base_dir)
        if isinstance(block.get("command"), list):
            block["command"] = _resolve_argv(block["command"], base_dir)
    design = resolved.get("voice_design")
    if isinstance(design, dict):
        for field in ("root", "model", "runtime_python", "script"):
            if isinstance(design.get(field), str):
                design[field] = _resolve_path(design[field], base_dir)
        if isinstance(design.get("command"), list):
            design["command"] = _resolve_argv(design["command"], base_dir)
        if isinstance(design.get("cwd"), str):
            design["cwd"] = _resolve_path(design["cwd"], base_dir)
    return resolved


def validate_config(config):
    if not isinstance(config, dict):
        raise ValueError("configuration must be a JSON object")
    presets = config.get("device_presets")
    if not isinstance(presets, list) or not presets or not all(
        isinstance(item, str) and item.strip() for item in presets
    ):
        raise ValueError("device_presets must be a nonempty list of strings")
    if len(set(presets)) != len(presets):
        raise ValueError("device_presets must be unique")
    if not isinstance(config.get("external_voices", []), list):
        raise ValueError("external_voices must be a list")
    if not isinstance(config.get("rirs", []), list):
        raise ValueError("rirs must be a list")
    if not isinstance(config.get("backgrounds", []), list):
        raise ValueError("backgrounds must be a list")
    if not isinstance(config.get("low_interference_singing", []), list):
        raise ValueError("low_interference_singing must be a list")
    for section in ("tts", "edit", "voice_design", "dry_tagging", "limits"):
        if section in config and not isinstance(config[section], dict):
            raise ValueError(f"{section} must be an object")
    dry = config.get("dry_tagging", {})
    if "groups" in dry and not isinstance(dry["groups"], list):
        raise ValueError("dry_tagging.groups must be a list")
    max_revisions = config.get("max_revisions")
    if max_revisions is not None and (
        isinstance(max_revisions, bool) or not isinstance(max_revisions, int) or max_revisions < 0
    ):
        raise ValueError("max_revisions must be a nonnegative integer")
    return config


def load_replica_config(run_dir, config_path=None):
    run_dir = Path(run_dir).resolve()
    if config_path is not None:
        source_path = Path(config_path).expanduser().resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"config not found: {source_path}")
        base_dir = source_path.parent
        raw = json.loads(source_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("configuration must be a JSON object")
        merged = _deep_merge(derive_default_config(), raw)
        config = resolve_config_paths(merged, base_dir)
        config["config_source"] = str(source_path)
    elif (run_dir / "replica_config.json").is_file():
        source_path = run_dir / "replica_config.json"
        raw = json.loads(source_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("configuration must be a JSON object")
        merged = _deep_merge(derive_default_config(), raw)
        # Snapshot paths are already resolved; resolve relative leftovers against run dir.
        config = resolve_config_paths(merged, run_dir)
        config["config_source"] = str(source_path)
    else:
        config = derive_default_config()
        config["config_source"] = "derived_default"
    validate_config(config)
    return config


def snapshot_config(config):
    clean = copy.deepcopy(config)
    clean.pop("config_source", None)
    return clean


class VoiceCatalog:
    """Deterministic external speaker catalog."""

    def __init__(self, entries=None):
        self.entries = []
        self._by_id = {}
        for entry in entries or []:
            self.add(entry)

    def add(self, entry):
        if not isinstance(entry, dict):
            raise ValueError("voice entry must be an object")
        identifier = entry.get("id") or entry.get("speaker_id")
        wav = entry.get("wav")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("voice entry requires a nonempty id")
        if not isinstance(wav, str) or not wav.strip():
            raise ValueError(f"voice {identifier!r} requires a wav path")
        existing = self._by_id.get(identifier)
        if existing is not None:
            if Path(existing["wav"]).expanduser().resolve() == Path(wav).expanduser().resolve():
                for key, value in entry.items():
                    if key not in existing or existing.get(key) in (None, ""):
                        existing[key] = value
                return existing
            raise ValueError(f"duplicate voice id with different wav: {identifier!r}")
        tags = copy.deepcopy(entry.get("tags")) if isinstance(entry.get("tags"), dict) else {}
        gender = entry.get("gender")
        if not gender and tags:
            normalized = normalize(tags)
            profiles = normalized.get("profiles") if isinstance(normalized, dict) else None
            if isinstance(profiles, list) and profiles and isinstance(profiles[0], dict):
                gender = profiles[0].get("gender")
        if not tags and isinstance(gender, str) and gender:
            tags = {
                "speaker": {
                    "profiles": [
                        {
                            "speaker_id": identifier,
                            "gender": gender,
                        }
                    ]
                }
            }
        item = {
            "id": identifier,
            "wav": str(Path(wav).expanduser()),
            "transcript": str(entry.get("transcript") or ""),
            "gender": gender,
            "dialect": entry.get("dialect"),
            "tags": tags,
        }
        for key, value in entry.items():
            if key not in item:
                item[key] = copy.deepcopy(value)
        self.entries.append(item)
        self._by_id[identifier] = item
        return item

    def add_case_voice(self, case_voice):
        if not isinstance(case_voice, dict):
            raise ValueError("case voice must be an object")
        entry = copy.deepcopy(case_voice)
        identifier = entry.get("speaker_id") or entry.get("id")
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("case voice requires speaker_id")
        entry["id"] = identifier
        tags = entry.get("tags")
        if not isinstance(tags, dict) and entry.get("gender"):
            entry["tags"] = {
                "speaker": {
                    "profiles": [
                        {
                            "speaker_id": identifier,
                            "gender": entry.get("gender"),
                        }
                    ]
                }
            }
        return self.add(entry)

    def resolve(self, operation):
        voice_id = operation.get("voice_id")
        voice_index = operation.get("voice_index")
        if voice_id is not None:
            entry = self._by_id.get(voice_id)
            if entry is None:
                raise ValueError(f"unknown external voice id: {voice_id!r}")
        elif voice_index is not None:
            if (
                isinstance(voice_index, bool)
                or not isinstance(voice_index, int)
                or voice_index < 0
                or voice_index >= len(self.entries)
            ):
                raise ValueError(f"voice index out of range: {voice_index!r}")
            entry = self.entries[voice_index]
        else:
            raise ValueError("voice reference is required")
        wav = Path(entry["wav"])
        if not wav.is_file():
            raise FileNotFoundError(f"voice wav not found: {wav}")
        return copy.deepcopy(entry)

    def summary(self, limit=64):
        result = []
        for entry in self.entries[:limit]:
            summary = {
                "id": entry.get("id"),
                "gender": entry.get("gender"),
            }
            if entry.get("dialect"):
                summary["dialect"] = entry.get("dialect")
            normalized = normalize(entry.get("tags") or {})
            profiles = normalized.get("profiles") if isinstance(normalized, dict) else None
            if isinstance(profiles, list) and profiles and isinstance(profiles[0], dict):
                if profiles[0].get("pitch") is not None:
                    summary["pitch"] = profiles[0].get("pitch")
                if profiles[0].get("speech_rate_band") is not None:
                    summary["speech_rate_band"] = profiles[0].get("speech_rate_band")
            result.append(summary)
        return result


class RirCatalog:
    def __init__(self, entries=None):
        self.entries = []
        self._by_path = {}
        for entry in entries or []:
            self.add(entry)

    def add(self, entry):
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict):
            raise ValueError("rir entry must be a path or object")
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("rir entry requires a path")
        resolved_path = str(Path(path).expanduser().resolve())
        existing = self._by_path.get(resolved_path)
        if existing is not None:
            for key, value in entry.items():
                if key not in existing or existing.get(key) in (None, ""):
                    existing[key] = copy.deepcopy(value)
            return existing
        identifier = entry.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            identifier = Path(resolved_path).stem
        base_id = identifier
        suffix = 2
        existing_ids = {item["id"] for item in self.entries}
        while identifier in existing_ids:
            identifier = f"{base_id}#{suffix}"
            suffix += 1
        item = copy.deepcopy(entry)
        item["id"] = identifier
        item["path"] = resolved_path
        for key in ("rt60_sec", "c50_db", "samples", "sample_rate"):
            if key in item:
                item[key] = item[key]
        self.entries.append(item)
        self._by_path[resolved_path] = item
        return item

    def add_case_rir(self, case_rir):
        if not isinstance(case_rir, dict):
            return None
        if not isinstance(case_rir.get("path"), str):
            return None
        return self.add(case_rir)

    def resolve(self, value):
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("invalid rir reference")
        if isinstance(value, int):
            if value < 0 or value >= len(self.entries):
                raise ValueError(f"rir index out of range: {value}")
            entry = self.entries[value]
        elif isinstance(value, str) and value.strip():
            entry = None
            for item in self.entries:
                path = Path(item["path"])
                if value in (item.get("id"), path.name, path.stem, item["path"]):
                    entry = item
                    break
            if entry is None:
                raise ValueError(f"unknown rir id: {value!r}")
        else:
            raise ValueError("invalid rir reference")
        path = Path(entry["path"])
        if not path.is_file():
            raise FileNotFoundError(f"rir not found: {path}")
        return copy.deepcopy(entry)

    def summary(self, limit=100):
        result = []
        for entry in self.entries[:limit]:
            item = {"id": entry.get("id")}
            if entry.get("samples") and entry.get("sample_rate"):
                item["tail_sec"] = max(0, entry["samples"] - 1) / entry["sample_rate"]
            if entry.get("rt60_sec") is not None:
                item["rt60_sec"] = entry.get("rt60_sec")
            if entry.get("c50_db") is not None:
                item["c50_db"] = entry.get("c50_db")
            result.append(item)
        return result


class BackgroundCatalog:
    def __init__(self, entries=None, root=None, preferred_singing=(), categories=None):
        self.preferred_singing = [str(item) for item in preferred_singing or ()]
        self.categories = list(categories or DEFAULT_BACKGROUND_CATEGORIES)
        self.entries = backgrounds.normalize_background_entries(entries or [])
        self._explicit_ids = [entry["id"] for entry in self.entries]
        if root:
            existing_paths = {
                str(Path(entry["path"]).resolve()) for entry in self.entries if entry.get("path")
            }
            for entry in backgrounds.background_from_dir(root, self.categories):
                resolved = str(Path(entry["path"]).resolve())
                if resolved in existing_paths:
                    continue
                self.entries.append(entry)
                existing_paths.add(resolved)

    def add_case_background(self, bg_asset):
        if not isinstance(bg_asset, dict) or not isinstance(bg_asset.get("path"), str):
            return None
        resolved = str(Path(bg_asset["path"]).expanduser().resolve())
        for entry in self.entries:
            if Path(entry["path"]).resolve() == Path(resolved):
                for key in ("category", "interference", "interference_score", "low_interference"):
                    if key in bg_asset and key not in entry:
                        entry[key] = bg_asset[key]
                return entry
        item = copy.deepcopy(bg_asset)
        item["path"] = resolved
        if not item.get("category"):
            item["category"] = Path(resolved).parent.name
        item.setdefault("id", f"{item['category']}/{Path(resolved).stem}")
        self.entries.append(item)
        self._explicit_ids.append(item["id"])
        return item

    def normalize(self, entries):
        self.entries = backgrounds.normalize_background_entries(entries or [])

    def select(self, target_tags, *, category=None, asset=None, low_interference=None, seed_key=""):
        chosen = backgrounds.choose_background(
            self.entries,
            target_tags,
            category=category,
            asset=asset,
            seed_key=seed_key,
            preferred_singing=self.preferred_singing,
            low_interference=low_interference,
        )
        path = Path(chosen["path"])
        if not path.is_file():
            raise FileNotFoundError(f"background asset not found: {path}")
        return chosen

    def validate_policy(self, entry, target_tags):
        if entry is None:
            return None
        category = entry.get("category")
        if not category:
            category = Path(str(entry.get("path", ""))).parent.name
        if category == "speech":
            raise backgrounds.BackgroundPolicyError("speech background is not allowed")
        if category == "singing" and not backgrounds.target_allows_singing(target_tags):
            raise backgrounds.BackgroundPolicyError(
                "singing background is not allowed: target labels do not explicitly contain singing"
            )
        if category not in backgrounds.allowed_background_categories(target_tags):
            raise backgrounds.BackgroundPolicyError(
                f"background category {category!r} is not allowed for target"
            )
        if not entry.get("path") or not Path(entry["path"]).is_file():
            raise FileNotFoundError(f"background asset not found: {entry.get('path')}")
        return entry

    def summary(self, explicit_limit=32):
        counts = {}
        for entry in self.entries:
            category = entry.get("category")
            counts[category] = counts.get(category, 0) + 1
        low_ids = []
        for entry in self.entries:
            if backgrounds.is_low_interference(entry, self.preferred_singing):
                identifier = entry["id"]
                if len(low_ids) < 32:
                    low_ids.append(identifier)
        explicit = []
        for identifier in self._explicit_ids[:explicit_limit]:
            entry = next((item for item in self.entries if item["id"] == identifier), None)
            if entry is not None:
                explicit.append(
                    {
                        "id": entry["id"],
                        "category": entry.get("category"),
                        "low_interference": backgrounds.is_low_interference(
                            entry, self.preferred_singing
                        ),
                    }
                )
        return {
            "categories": counts,
            "configured_assets": explicit,
            "low_interference_singing": low_ids,
            "preferred_singing": list(self.preferred_singing),
        }
