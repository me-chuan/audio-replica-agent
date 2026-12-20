import argparse
import hashlib
import json
import math
import os
import re
import sys
import wave
from pathlib import Path

from . import actions, backgrounds, gates
from .profile import normalize
from .tts_adapters import (
    DotsEditUnavailableError,
    DotsTtsUnavailableError,
    VoiceDesignAdapter,
)


def _load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def _resolve_path(value: str | Path, base_dir: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base_dir / path).resolve()


def _file_identity(path: Path) -> tuple[Path, tuple[int, int], str]:
    resolved = path.resolve()
    stat_result = resolved.stat()
    digest = hashlib.sha256()
    with resolved.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return resolved, (stat_result.st_dev, stat_result.st_ino), digest.hexdigest()


def _indexed_item(items: list, index: object, label: str):
    valid = isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(items)
    if not valid:
        raise ValueError(f"{label} index out of range: {index!r}")
    return items[index]


def _background_path(background, config: dict, base_dir: Path) -> Path:
    if isinstance(background, dict):
        value = background.get("path")
    elif isinstance(background, (str, int)) and not isinstance(background, bool):
        backgrounds_config = config.get("backgrounds", [])
        if not isinstance(backgrounds_config, list):
            raise ValueError("config.backgrounds must be a list")
        if isinstance(background, int):
            item = _indexed_item(backgrounds_config, background, "background")
        else:
            item = None
            for candidate in backgrounds_config:
                if isinstance(candidate, dict):
                    candidate_path = candidate.get("path")
                    candidate_id = candidate.get("id")
                    category = candidate.get("category")
                    if background in (candidate_id, category) and candidate_path:
                        item = candidate
                        break
                elif isinstance(candidate, str) and background in (
                    candidate,
                    Path(candidate).stem,
                    Path(candidate).name,
                ):
                    item = candidate
                    break
            if item is None:
                raise ValueError(f"background not found: {background!r}")
        value = item.get("path") if isinstance(item, dict) else item
    else:
        raise ValueError("background must be an index, id, category or object")
    if not isinstance(value, str) or not value:
        raise ValueError(f"background has no path: {background!r}")
    return _resolve_path(value, base_dir)


def _recipe_asset_paths(recipe: dict, ranked_pool: list, config: dict, base_dir: Path) -> list[Path]:
    voices = recipe.get("voices", [])
    if not isinstance(voices, list):
        raise ValueError("recipe.voices must be a list")
    pool = config.get("pool") or []
    paths: list[Path] = []
    for voice_ref in voices:
        if isinstance(voice_ref, dict):
            if voice_ref.get("kind") == "pool_voice" and "pool_ref" in voice_ref:
                pool_ref = voice_ref["pool_ref"]
                source_list = ranked_pool if ranked_pool else pool
                item = _indexed_item(source_list, pool_ref, "voice")
                if isinstance(item, str):
                    item = next(
                        (entry for entry in pool if isinstance(entry, dict) and entry.get("id") == item),
                        None,
                    )
                if not isinstance(item, dict) or not item.get("wav"):
                    raise ValueError("voice reference has no wav path")
                paths.append(_resolve_path(item["wav"], base_dir))
                continue
            if voice_ref.get("kind") == "voice_design" or "instruct" in voice_ref:
                # VoiceDesign synthesizes from a text description; it selects no reference file.
                continue
            wav_value = voice_ref.get("wav")
            if not wav_value:
                raise ValueError(f"voice has no wav path: {voice_ref!r}")
            paths.append(_resolve_path(wav_value, base_dir))
            continue
        if isinstance(voice_ref, str):
            if ranked_pool:
                found = None
                for item in ranked_pool:
                    if isinstance(item, dict) and item.get("id") == voice_ref:
                        found = item
                        break
                    if isinstance(item, str) and item == voice_ref:
                        found = next(
                            (entry for entry in pool if isinstance(entry, dict) and entry.get("id") == voice_ref),
                            None,
                        )
                        break
                if found is None:
                    raise ValueError(f"voice not found: {voice_ref!r}")
                voice = found
            else:
                voice = next(
                    (entry for entry in pool if isinstance(entry, dict) and entry.get("id") == voice_ref),
                    None,
                )
                if voice is None:
                    raise ValueError(f"voice not found: {voice_ref!r}")
        else:
            voice = _indexed_item(ranked_pool if ranked_pool else pool, voice_ref, "voice")
            if isinstance(voice, str):
                voice = next(
                    (entry for entry in pool if isinstance(entry, dict) and entry.get("id") == voice),
                    None,
                )
        wav_value = voice.get("wav") if isinstance(voice, dict) else None
        if not wav_value:
            raise ValueError(f"voice has no wav path: {voice!r}")
        paths.append(_resolve_path(wav_value, base_dir))
    rir_value = recipe.get("rir")
    if rir_value is not None:
        rir_paths = config.get("rir_paths", [])
        if not isinstance(rir_paths, list):
            raise ValueError("config.rir_paths must be a list")
        if isinstance(rir_value, dict):
            value = rir_value.get("path")
            if not isinstance(value, str) or not value:
                raise ValueError("rir object has no path")
            paths.append(_resolve_path(value, base_dir))
        elif isinstance(rir_value, int) and not isinstance(rir_value, bool):
            paths.append(_resolve_path(_indexed_item(rir_paths, rir_value, "rir"), base_dir))
        elif isinstance(rir_value, str):
            matches = [
                path
                for path in rir_paths
                if isinstance(path, str)
                and rir_value in (Path(path).stem, Path(path).name, path, __import__("os").path.basename(path))
            ]
            if not matches:
                raise ValueError(f"rir not found: {rir_value!r}")
            paths.append(_resolve_path(matches[0], base_dir))
        else:
            raise ValueError("invalid rir")
    background_value = recipe.get("background")
    if background_value is not None:
        paths.append(_background_path(background_value, config, base_dir))
    return paths


def _check_external(recipe, ranked_pool, config, base_dir, reference_identity, identity_cache):
    reference_path, reference_stat, reference_digest = reference_identity
    for asset_path in _recipe_asset_paths(recipe, ranked_pool, config, base_dir):
        identity = identity_cache.get(asset_path)
        if identity is None:
            identity = _file_identity(asset_path)
            identity_cache[asset_path] = identity
        asset_path, asset_stat, asset_digest = identity
        if asset_path == reference_path or asset_stat == reference_stat or asset_digest == reference_digest:
            raise ValueError(f"external asset matches reference audio: {asset_path}")


def _wav_duration(path: Path):
    try:
        with wave.open(str(path), "rb") as audio:
            rate = audio.getframerate()
            if rate <= 0:
                return None
            return audio.getnframes() / float(rate)
    except Exception:
        return None


def _safe_adapter_status(status):
    if not isinstance(status, dict):
        return {"available": False, "reason": "status unavailable"}
    reason = status.get("reason") or ""
    if isinstance(reason, str):
        reason = re.sub(r"/[A-Za-z0-9._\-/]+", "<path>", reason)[:300]
    return {
        "available": bool(status.get("available")),
        "reason": reason,
        "probe": status.get("probe") or status.get("mode"),
    }


class GenericActionRuntime:
    def __init__(self, config, ranked_pool, renderer, target_tags):
        self.config = config
        self.ranked_pool = ranked_pool or []
        self.renderer = renderer
        self.target_tags = target_tags
        self.allowed_devices = tuple(
            config.get("device_presets") or actions.DEFAULT_DEVICES
        )
        limits = config.get("limits") or {}
        self.max_speakers = int(limits.get("max_speakers", actions.MAX_SPEAKERS))
        self.max_turns = int(limits.get("max_turns", actions.MAX_TURNS))
        self.voice_design = VoiceDesignAdapter(config.get("voice_design") or {})
        self.edit_adapter = None
        self.edit_required = False

    def _voice_descriptor(self, position):
        source = self.ranked_pool if self.ranked_pool else (self.config.get("pool") or [])
        item = source[position]
        if isinstance(item, str):
            item = next(
                (
                    entry
                    for entry in self.config.get("pool") or []
                    if isinstance(entry, dict) and entry.get("id") == item
                ),
                None,
            )
        if not isinstance(item, dict):
            raise ValueError("ranked voice entry is invalid")
        descriptor = {
            "kind": "pool_voice",
            "pool_ref": position,
            "id": item.get("id"),
            "wav": item.get("wav"),
            "transcript": item.get("transcript") or "",
            "gender": None,
        }
        normalized = normalize(item.get("tags") or {})
        profiles = normalized.get("profiles") if isinstance(normalized, dict) else None
        if isinstance(profiles, list) and profiles and isinstance(profiles[0], dict):
            descriptor["gender"] = profiles[0].get("gender")
        return descriptor

    def resolve_voice(self, operation):
        voice_id = operation.get("voice_id")
        voice_index = operation.get("voice_index")
        source = self.ranked_pool if self.ranked_pool else (self.config.get("pool") or [])
        if voice_id is not None:
            found = None
            for position, item in enumerate(source):
                if isinstance(item, dict) and item.get("id") == voice_id:
                    found = position
                    break
                if isinstance(item, str) and item == voice_id:
                    found = position
                    break
            if found is None:
                raise ValueError(f"unknown voice id: {voice_id!r}")
            return self._voice_descriptor(found)
        if (
            isinstance(voice_index, bool)
            or not isinstance(voice_index, int)
            or voice_index < 0
            or voice_index >= len(source)
        ):
            raise ValueError(f"voice index out of range: {voice_index!r}")
        return self._voice_descriptor(voice_index)

    def resolve_rir(self, value):
        rir_paths = self.config.get("rir_paths") or []
        if not isinstance(rir_paths, list):
            raise ValueError("config.rir_paths must be a list")
        if isinstance(value, bool):
            raise ValueError("invalid rir reference")
        if isinstance(value, int):
            index = value
            if index < 0 or index >= len(rir_paths):
                raise ValueError(f"rir index out of range: {value}")
        elif isinstance(value, str) and value.strip():
            index = None
            for position, path in enumerate(rir_paths):
                if not isinstance(path, str):
                    continue
                if value in (path, Path(path).stem, Path(path).name):
                    index = position
                    break
            if index is None:
                raise ValueError(f"unknown rir id: {value!r}")
        else:
            raise ValueError("invalid rir reference")
        path = rir_paths[index]
        if not isinstance(path, str):
            raise ValueError("configured rir path is invalid")
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(str(resolved))
        return {"id": Path(str(path)).stem, "path": str(resolved), "config_index": index}

    def resolve_background(self, *, category=None, asset=None, low_interference=None):
        entries = self.renderer._background_entries()
        chosen = backgrounds.choose_background(
            entries,
            self.target_tags,
            category=category,
            asset=asset,
            seed_key="cli",
            preferred_singing=self.config.get("low_interference_singing") or [],
            low_interference=low_interference,
        )
        index = chosen.get("config_index")
        if index is None:
            for entry in entries:
                if entry.get("path") == chosen.get("path"):
                    index = entry.get("config_index")
                    break
        result = dict(chosen)
        if index is not None:
            result["config_index"] = index
        return result

    def require_tts_available(self):
        command = self.config.get("tts_command")
        if not isinstance(command, list) or not command:
            raise DotsTtsUnavailableError("dots.tts unavailable: tts_command is not configured")

    def require_edit_available(self):
        command = self.config.get("edit_command")
        if not isinstance(command, list) or not command:
            raise DotsEditUnavailableError(
                "dots.tts.edit unavailable: edit_command is not configured"
            )


def _generic_decision_context(config, ranked_pool, runtime, target_tags):
    target_norm = normalize(target_tags)
    pool = ranked_pool if ranked_pool else (config.get("pool") or [])
    voices = []
    for index, item in enumerate(pool[:64]):
        if isinstance(item, str):
            item = next(
                (
                    entry
                    for entry in config.get("pool") or []
                    if isinstance(entry, dict) and entry.get("id") == item
                ),
                None,
            )
        if not isinstance(item, dict):
            continue
        normalized = normalize(item.get("tags") or {})
        gender = None
        profiles = normalized.get("profiles") if isinstance(normalized, dict) else None
        if isinstance(profiles, list) and profiles and isinstance(profiles[0], dict):
            gender = profiles[0].get("gender")
        voices.append({"index": index, "id": item.get("id"), "gender": gender})
    rirs = []
    for index, path in enumerate(config.get("rir_paths") or []):
        if isinstance(path, str):
            rirs.append({"index": index, "id": Path(path).stem})
    background_entries = []
    for entry in runtime.renderer._background_entries():
        background_entries.append(
            {"id": entry.get("id"), "category": entry.get("category")}
        )
    tts_available = isinstance(config.get("tts_command"), list) and bool(config.get("tts_command"))
    edit_available = isinstance(config.get("edit_command"), list) and bool(config.get("edit_command"))
    return {
        "mode": "cli",
        "actions": [
            "set_audio",
            "reselect_speaker",
            "voice_design",
            "add_speaker",
            "remove_speaker",
            "arrange_turns",
            "edit_audio",
            "select_rir",
            "select_background",
        ],
        "allowed_devices": list(config.get("device_presets") or actions.DEFAULT_DEVICES),
        "device_presets": list(config.get("device_presets") or actions.DEFAULT_DEVICES),
        "voices": voices,
        "rirs": rirs,
        "backgrounds": {
            "configured_assets": background_entries[:64],
            "categories": sorted(
                {item["category"] for item in background_entries if item.get("category")}
            ),
        },
        "background_categories": sorted(backgrounds.BACKGROUND_CATEGORIES),
        "singing_policy": {
            "target_allows_singing": backgrounds.target_allows_singing(target_tags),
            "allowed_categories": sorted(
                backgrounds.allowed_background_categories(target_tags)
            ),
            "prefer_low_interference_singing": True,
        },
        "tts": {"available": tts_available},
        "edit": {"available": edit_available, "backend": "dots.tts.edit"},
        "voice_design": _safe_adapter_status(runtime.voice_design.availability()),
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
        "max_operations": actions.MAX_OPERATIONS,
        "max_speakers": runtime.max_speakers,
        "max_turns": runtime.max_turns,
    }


def _run(args) -> int:
    config_path = Path(args.config).expanduser().resolve()
    request_path = Path(args.request).expanduser().resolve()
    config = _load_json(config_path)
    request = _load_json(request_path)
    if not isinstance(config, dict):
        raise ValueError("config must be a JSON object")
    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")
    output_dir = Path(args.output).expanduser().resolve()
    if output_dir.exists() and (not output_dir.is_dir() or any(output_dir.iterdir())):
        raise ValueError(f"output run directory must be new or empty: {output_dir}")
    if args.max_revisions < 0 or args.max_probes < 0:
        raise ValueError("budgets must be non-negative")
    text = request.get("text")
    mode = request.get("mode")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("request.text must be a non-empty string")
    if mode not in {"instance", "distribution"}:
        raise ValueError("request.mode must be instance or distribution")
    recipe = request.get("recipe")
    if not isinstance(recipe, dict):
        raise ValueError("request.recipe must be an object")
    config_dir = config_path.parent

    def resolve_asset_path(value):
        asset_path = Path(value).expanduser()
        if not asset_path.is_absolute():
            asset_path = config_dir / asset_path
        return asset_path.resolve()

    if isinstance(config.get("pool"), list):
        for entry in config["pool"]:
            if isinstance(entry, dict) and isinstance(entry.get("wav"), str):
                entry["wav"] = str(resolve_asset_path(entry["wav"]))
    if isinstance(config.get("rir_paths"), list):
        config["rir_paths"] = [
            str(resolve_asset_path(source_path)) if isinstance(source_path, str) else source_path
            for source_path in config["rir_paths"]
        ]
    if isinstance(config.get("backgrounds"), list):
        for background_entry in config["backgrounds"]:
            if isinstance(background_entry, dict) and isinstance(background_entry.get("path"), str):
                background_entry["path"] = str(resolve_asset_path(background_entry["path"]))
    if isinstance(config.get("synth_repo"), str):
        config["synth_repo"] = str(resolve_asset_path(config["synth_repo"]))
    voice_design_config = config.get("voice_design")
    if isinstance(voice_design_config, dict):
        for field in ("root", "model", "runtime_python", "script"):
            if isinstance(voice_design_config.get(field), str):
                voice_design_config[field] = str(resolve_asset_path(voice_design_config[field]))
        if isinstance(voice_design_config.get("command"), list) and voice_design_config["command"]:
            first = voice_design_config["command"][0]
            if isinstance(first, str) and (first.startswith(".") or os.path.sep in first):
                voice_design_config["command"][0] = str(resolve_asset_path(first))

    pool = config.get("pool")
    if not isinstance(pool, list):
        raise ValueError("config.pool must be a list")
    output_dir.mkdir(parents=True, exist_ok=True)
    from .backends import DeepSeek, SureTagger
    from .controller import run as run_controller
    from .profile import rank_voices
    from .render import Renderer

    tagger = SureTagger(config, output_dir)
    reference_value = args.reference_audio
    reference_path = Path(reference_value).expanduser().resolve() if reference_value else None
    if reference_path is not None and not reference_path.is_file():
        raise ValueError(f"reference audio not found: {reference_path}")
    target_tags = request.get("target_tags")
    if target_tags is None:
        if reference_path is None:
            raise ValueError("request.target_tags is omitted and --reference-audio was not supplied")
        target_tags = tagger(reference_path)
    if not isinstance(target_tags, dict):
        raise ValueError("target_tags must be a raw SURE tag dict")
    ranked_pool = rank_voices(target_tags, pool)
    external_only = bool(args.external_only or config.get("external_only", False))
    if external_only and reference_path is None:
        raise ValueError("external_only requires --reference-audio")
    has_reference = reference_path is not None
    reference_identity = _file_identity(reference_path) if has_reference else None
    identity_cache: dict[Path, tuple] = {}
    if has_reference:
        _check_external(recipe, ranked_pool, config, config_dir, reference_identity, identity_cache)
    original_duration = request.get("original_duration_sec")
    if original_duration is None and reference_path is not None:
        original_duration = _wav_duration(reference_path)
    if original_duration is not None:
        if (
            isinstance(original_duration, bool)
            or not isinstance(original_duration, (int, float))
            or not math.isfinite(float(original_duration))
            or float(original_duration) <= 0
        ):
            raise ValueError("original_duration_sec must be a positive finite number")
        original_duration = float(original_duration)
    sanitized_request = {
        "text": text,
        "mode": mode,
        "target_tags": target_tags,
        "recipe": recipe,
    }
    if original_duration is not None:
        sanitized_request["original_duration_sec"] = original_duration
    renderer = Renderer(config, ranked_pool, output_dir, target_tags=target_tags)
    runtime = GenericActionRuntime(config, ranked_pool, renderer, target_tags)
    sanitized_request["decision_context"] = _generic_decision_context(
        config, ranked_pool, runtime, target_tags
    )
    dry_cfg = config.get("dry_tagging") or {}
    if isinstance(dry_cfg, dict) and dry_cfg.get("enabled", False):
        groups = dry_cfg.get("groups")
        if isinstance(groups, list) and groups:
            sanitized_request["dry_tag_groups"] = list(groups)
    if "max_consecutive_rejects" in request:
        sanitized_request["max_consecutive_rejects"] = request["max_consecutive_rejects"]

    if has_reference:
        def render_checked(candidate_recipe, candidate_dir):
            _check_external(
                candidate_recipe,
                ranked_pool,
                config,
                config_dir,
                reference_identity,
                identity_cache,
            )
            return renderer.render_with_assets(candidate_recipe, candidate_dir)
    else:
        render_checked = renderer.render_with_assets

    def apply_action(base_recipe, plan, candidate_id):
        result = actions.execute_operations(base_recipe, plan, runtime)
        result["candidate_id"] = candidate_id
        return result

    decider = DeepSeek(config)
    result = run_controller(
        sanitized_request,
        output_dir,
        decider,
        render_checked,
        tagger,
        max_revisions=args.max_revisions,
        max_probes=args.max_probes,
        apply_action=apply_action,
    )
    if not isinstance(result, dict):
        raise ValueError("controller returned a non-object result")
    contents = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    (output_dir / "result.json").write_text(contents, encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 1 if result.get("best_id") is None else 0


def _inspect(args) -> int:
    from .profile import normalize
    tags_path = Path(args.tags).expanduser().resolve()
    if args.index < 0:
        raise ValueError("index must be non-negative")
    with tags_path.open("r", encoding="utf-8") as handle:
        records = [json.loads(line) for line in handle if line.strip()]
    if args.index >= len(records):
        raise ValueError(f"index {args.index} out of range for {len(records)} records")
    raw_tags = records[args.index]
    if not isinstance(raw_tags, dict):
        raise ValueError("selected record must be a JSON object")
    print(json.dumps(normalize(raw_tags), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m audio_replica")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run", help="run the replica controller")
    run_parser.add_argument("--request", required=True)
    run_parser.add_argument("--config", required=True)
    run_parser.add_argument("--output", required=True)
    run_parser.add_argument("--reference-audio", "--reference", dest="reference_audio")
    run_parser.add_argument("--external-only", action="store_true")
    run_parser.add_argument("--max-revisions", type=int, default=5)
    run_parser.add_argument("--max-probes", type=int, default=2)
    run_parser.set_defaults(handler=_run)
    inspect_parser = subparsers.add_parser("inspect", help="inspect normalized SURE tags offline")
    inspect_parser.add_argument("--tags", required=True)
    inspect_parser.add_argument("--index", type=int, default=0)
    inspect_parser.set_defaults(handler=_inspect)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except Exception as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
