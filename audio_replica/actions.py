"""Structured planner action validation and deterministic execution.

The LLM only emits JSON decisions.  Every decision is validated against this
strict schema and then applied by deterministic code in :func:`execute_operations`.
"""

from __future__ import annotations

import copy
import hashlib
import html
import math
import re

from .backgrounds import BACKGROUND_CATEGORIES, BackgroundPolicyError
from .tts_adapters import VoiceDesignUnavailableError

DEFAULT_DEVICES = (
    "clean",
    "meeting-mic",
    "phone",
    "bluetooth-headset",
    "phone-heavy",
    "bluetooth-heavy",
)
RECIPE_RANGES = {
    "snr_db": (-10, 40),
    "snr_offset_db": (-12, 12),
}
LEGACY_CHANGE_FIELDS = frozenset({"device", "snr_db", "snr_offset_db"})
MAX_OPERATIONS = 8
MAX_SPEAKERS = 8
MAX_TURNS = 64
MAX_TURN_TEXT_CHARS = 4000
MAX_INSTRUCTION_CHARS = 4000

OPERATION_TYPES = frozenset(
    {
        "set_audio",
        "reselect_speaker",
        "voice_design",
        "add_speaker",
        "remove_speaker",
        "arrange_turns",
        "orchestrate_turns",
        "edit_audio",
        "clear_edits",
        "select_rir",
        "select_background",
    }
)

_STRUCTURAL_OPERATIONS = frozenset(("reselect_speaker", "voice_design", "add_speaker", "remove_speaker", "arrange_turns"))
_WORDS = re.compile(r"[a-z0-9']+")

_TURN_FIELDS = frozenset(
    {"text", "from_turn", "speaker", "start_sec", "gain_db", "rate", "pause_sec", "edit"}
)


def _is_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float):
        return math.isfinite(value)
    return True


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _ensure_allowed_keys(value, allowed, error="Invalid planner decision"):
    if not isinstance(value, dict):
        raise ValueError(error)
    if not set(value) <= allowed:
        raise ValueError(error)
    return value


_RATE_CONTROL = re.compile(r"[01](?:\.\d{1,2})?")
_PAUSE_CONTROL = re.compile(r"(\d{1,4}):(ins|red):([123])")


def _parse_edit_control(control):
    if not isinstance(control, str):
        raise ValueError("expected a rate, pitch, emotion or pause editor control")
    kind, separator, value = control.strip().partition(":")
    if kind == "rate" and separator and _RATE_CONTROL.fullmatch(value):
        if 0.55 <= float(value) <= 1.95 and float(value) != 1:
            return ("rate", value)
    elif kind == "pitch" and separator and value in {"-9", "-7", "-5", "5", "7", "9"}:
        return ("pitch", value)
    elif kind == "emotion" and separator and 0 < len(value.strip()) <= 200:
        return ("emotion", value)
    elif kind == "pause" and separator:
        matched = _PAUSE_CONTROL.fullmatch(value)
        if matched and int(matched.group(1)) >= 1:
            return (
                "pause",
                (int(matched.group(1)), matched.group(2), matched.group(3)),
            )
    raise ValueError("expected a rate, pitch, emotion or pause editor control")


def validate_edit_control(control):
    """Validate a local dots.tts.edit control string before rendering."""

    try:
        _parse_edit_control(control)
    except ValueError:
        raise ValueError("Invalid planner decision") from None
    return control


def compile_edit_instruction(control, text):
    """Compile a local editor control into a dots.tts.edit instruction."""

    content = html.escape(str(text or ""), quote=False)
    kind, value = _parse_edit_control(control)
    if kind == "rate":
        return f"<rate, factor={value}>{content}</rate>"
    if kind == "pitch":
        return f"<pitch, semitones={value}>{content}</pitch>"
    if kind == "emotion":
        return f'<emo desc="{html.escape(value)}">{content}</emo>'
    position, action, level = value
    words = list(re.finditer(r"\S+", content))
    if not (0 < position < len(words)):
        valid = "1..%d" % (len(words) - 1) if len(words) > 1 else "none"
        raise ValueError(
            "pause control position is outside the turn text (valid word positions: %s)" % valid
        )
    offset = words[position - 1].end()
    return content[:offset] + f'<pause act="{action}" level="{level}"/>' + content[offset:]


def _validate_device(value, allowed_devices):
    if not isinstance(value, str) or value not in allowed_devices:
        raise ValueError("Invalid planner decision")
    return value


def _validate_ranged(field, value):
    if field not in RECIPE_RANGES:
        raise ValueError("Invalid planner decision")
    if not _is_finite_number(value):
        raise ValueError("Invalid planner decision")
    lower, upper = RECIPE_RANGES[field]
    if not (lower <= value <= upper):
        raise ValueError("Invalid planner decision")
    return value


def _validate_voice_ref(op):
    voice_id = op.get("voice_id")
    voice_index = op.get("voice_index")
    voice = op.get("voice")
    count = sum(
        value is not None for value in (voice_id, voice_index, voice)
    )
    if count != 1:
        raise ValueError("Invalid planner decision")
    if voice is not None:
        if isinstance(voice, str):
            voice_id = voice
        elif _is_int(voice) and voice >= 0:
            voice_index = voice
        else:
            raise ValueError("Invalid planner decision")
    if voice_id is not None:
        if not isinstance(voice_id, str) or not voice_id.strip():
            raise ValueError("Invalid planner decision")
        return {"voice_id": voice_id}
    if not _is_int(voice_index) or voice_index < 0:
        raise ValueError("Invalid planner decision")
    return {"voice_index": voice_index}


def _validate_turn(turn, *, require_text=True, voices_len=None, require_speaker=False):
    _ensure_allowed_keys(turn, _TURN_FIELDS)
    normalized = {}
    has_text = False
    if "text" in turn:
        text = turn.get("text")
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > MAX_TURN_TEXT_CHARS
            or "\x00" in text
        ):
            raise ValueError("Invalid planner decision")
        normalized["text"] = text
        has_text = True
    if "from_turn" in turn:
        from_turn = turn.get("from_turn")
        if not _is_int(from_turn) or from_turn < 0:
            raise ValueError("Invalid planner decision")
        normalized["from_turn"] = from_turn
        has_text = True
    if require_text and not has_text:
        raise ValueError("Invalid planner decision")
    if "speaker" in turn:
        speaker = turn.get("speaker")
        if not _is_int(speaker) or speaker < 0:
            raise ValueError("Invalid planner decision")
        if voices_len is not None and speaker >= voices_len:
            raise ValueError("Invalid planner decision")
        normalized["speaker"] = speaker
    elif require_speaker:
        raise ValueError("Invalid planner decision")
    if "start_sec" in turn:
        value = turn.get("start_sec")
        if value is not None:
            if not _is_finite_number(value) or not (0.0 <= float(value) <= 600.0):
                raise ValueError("Invalid planner decision")
            value = float(value)
        normalized["start_sec"] = value
    if "gain_db" in turn:
        value = turn.get("gain_db")
        if not _is_finite_number(value) or not (-60.0 <= float(value) <= 24.0):
            raise ValueError("Invalid planner decision")
        normalized["gain_db"] = float(value)
    if "rate" in turn:
        value = turn.get("rate")
        if not _is_finite_number(value) or not (0.5 <= float(value) <= 2.0):
            raise ValueError("Invalid planner decision")
        normalized["rate"] = float(value)
    if "pause_sec" in turn:
        value = turn.get("pause_sec")
        if not _is_finite_number(value) or not (0.0 <= float(value) <= 600.0):
            raise ValueError("Invalid planner decision")
        normalized["pause_sec"] = float(value)
    if "edit" in turn:
        value = turn.get("edit")
        if value is not None:
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > MAX_INSTRUCTION_CHARS
                or "\x00" in value
            ):
                raise ValueError("Invalid planner decision")
            validate_edit_control(value)
        normalized["edit"] = value
    return normalized


def _validate_edit_audio_fields(op, include_instruction=True):
    normalized = {}
    if include_instruction:
        instruction = op.get("instruction")
        if (
            not isinstance(instruction, str)
            or not instruction.strip()
            or len(instruction) > MAX_INSTRUCTION_CHARS
            or "\x00" in instruction
        ):
            raise ValueError("Invalid planner decision")
        validate_edit_control(instruction)
        normalized["instruction"] = instruction
    elif "instruction" in op:
        raise ValueError("Invalid planner decision")
    if "source" in op:
        source = op.get("source")
        if source not in ("dry", "mix"):
            raise ValueError("Invalid planner decision")
        normalized["source"] = source
    for field in ("source_text", "target_text"):
        if field in op:
            value = op.get(field)
            if (
                not isinstance(value, str)
                or len(value) > 10000
                or "\x00" in value
            ):
                raise ValueError("Invalid planner decision")
            normalized[field] = value
    if "seed" in op:
        value = op.get("seed")
        if not _is_int(value) or not (0 <= value <= 2**32 - 1):
            raise ValueError("Invalid planner decision")
        normalized["seed"] = value
    if "num_steps" in op:
        value = op.get("num_steps")
        if not _is_int(value) or not (1 <= value <= 128):
            raise ValueError("Invalid planner decision")
        normalized["num_steps"] = value
    return normalized


def validate_operation(operation, *, allowed_devices=None):
    """Validate one structured operation and return its normalized copy."""

    allowed_devices = tuple(allowed_devices or DEFAULT_DEVICES)
    if not isinstance(operation, dict):
        raise ValueError("Invalid planner decision")
    raw_type = operation.get("type")
    if raw_type == "orchestrate_turns":
        op_type = "arrange_turns"
    else:
        op_type = raw_type
    if op_type not in OPERATION_TYPES or op_type == "orchestrate_turns":
        raise ValueError("Invalid planner decision")
    if not isinstance(raw_type, str) or raw_type not in OPERATION_TYPES:
        raise ValueError("Invalid planner decision")

    def allowed(*fields):
        return {"type", *fields}

    if op_type == "set_audio":
        _ensure_allowed_keys(operation, allowed("device", "snr_db", "snr_offset_db"))
        normalized = {"type": "set_audio"}
        if not any(key in operation for key in LEGACY_CHANGE_FIELDS):
            raise ValueError("Invalid planner decision")
        if "device" in operation:
            normalized["device"] = _validate_device(operation["device"], allowed_devices)
        for field in ("snr_db", "snr_offset_db"):
            if field in operation:
                normalized[field] = _validate_ranged(field, operation[field])
        return normalized

    if op_type == "reselect_speaker":
        _ensure_allowed_keys(operation, allowed("speaker", "voice_id", "voice_index", "voice"))
        speaker = operation.get("speaker", 0)
        if not _is_int(speaker) or speaker < 0:
            raise ValueError("Invalid planner decision")
        ref = _validate_voice_ref(operation)
        return {"type": "reselect_speaker", "speaker": speaker, **ref}

    if op_type == "voice_design":
        _ensure_allowed_keys(operation, allowed("speaker", "instruct", "language", "seed"))
        speaker = operation.get("speaker", 0)
        if not _is_int(speaker) or speaker < 0:
            raise ValueError("Invalid planner decision")
        instruct = operation.get("instruct")
        if (
            not isinstance(instruct, str)
            or not instruct.strip()
            or len(instruct) > 2000
            or "\x00" in instruct
        ):
            raise ValueError("Invalid planner decision")
        normalized = {"type": "voice_design", "speaker": speaker, "instruct": instruct}
        if "language" in operation:
            language = operation.get("language")
            if not isinstance(language, str) or not language.strip() or len(language) > 64:
                raise ValueError("Invalid planner decision")
            normalized["language"] = language
        if "seed" in operation:
            seed = operation.get("seed")
            if not _is_int(seed) or not (0 <= seed <= 2**32 - 1):
                raise ValueError("Invalid planner decision")
            normalized["seed"] = seed
        return normalized

    if op_type == "add_speaker":
        _ensure_allowed_keys(
            operation,
            allowed("voice_id", "voice_index", "voice", "instruct", "language", "seed", "turns"),
        )
        has_voice_ref = any(
            key in operation for key in ("voice_id", "voice_index", "voice")
        )
        has_design = "instruct" in operation
        if has_voice_ref == has_design:
            raise ValueError("Invalid planner decision")
        normalized = {"type": "add_speaker"}
        if has_voice_ref:
            if "language" in operation or "seed" in operation:
                raise ValueError("Invalid planner decision")
            normalized.update(_validate_voice_ref(operation))
        else:
            instruct = operation.get("instruct")
            if (
                not isinstance(instruct, str)
                or not instruct.strip()
                or len(instruct) > 2000
                or "\x00" in instruct
            ):
                raise ValueError("Invalid planner decision")
            normalized["instruct"] = instruct
            if "language" in operation:
                language = operation.get("language")
                if not isinstance(language, str) or not language.strip() or len(language) > 64:
                    raise ValueError("Invalid planner decision")
                normalized["language"] = language
            if "seed" in operation:
                seed = operation.get("seed")
                if not _is_int(seed) or not (0 <= seed <= 2**32 - 1):
                    raise ValueError("Invalid planner decision")
                normalized["seed"] = seed
        if "turns" in operation:
            turns = operation.get("turns")
            if not isinstance(turns, list) or not turns or len(turns) > 16:
                raise ValueError("Invalid planner decision")
            normalized["turns"] = [
                _validate_turn(turn, require_text=True, voices_len=None)
                for turn in turns
            ]
        return normalized

    if op_type == "remove_speaker":
        _ensure_allowed_keys(operation, allowed("speaker", "reassign_to"))
        speaker = operation.get("speaker")
        if not _is_int(speaker) or speaker < 0:
            raise ValueError("Invalid planner decision")
        normalized = {"type": "remove_speaker", "speaker": speaker}
        if "reassign_to" in operation:
            reassign_to = operation.get("reassign_to")
            if not _is_int(reassign_to) or reassign_to < 0:
                raise ValueError("Invalid planner decision")
            normalized["reassign_to"] = reassign_to
        return normalized

    if op_type == "arrange_turns":
        _ensure_allowed_keys(
            operation,
            allowed("turns", "add_turns", "update_turns", "remove_turns", "split_turns"),
        )
        keys = [
            key
            for key in ("turns", "add_turns", "update_turns", "remove_turns", "split_turns")
            if key in operation
        ]
        if not keys:
            raise ValueError("Invalid planner decision")
        if "turns" in keys and len(keys) > 1:
            raise ValueError("Invalid planner decision")
        normalized = {"type": "arrange_turns"}
        if "turns" in operation:
            turns = operation.get("turns")
            if not isinstance(turns, list) or not turns or len(turns) > MAX_TURNS:
                raise ValueError("Invalid planner decision")
            normalized["turns"] = [
                _validate_turn(turn, require_text=True, voices_len=None)
                for turn in turns
            ]
            return normalized
        if "add_turns" in operation:
            turns = operation.get("add_turns")
            if not isinstance(turns, list) or not turns or len(turns) > 16:
                raise ValueError("Invalid planner decision")
            normalized["add_turns"] = [
                _validate_turn(turn, require_text=True, voices_len=None)
                for turn in turns
            ]
        if "update_turns" in operation:
            updates = operation.get("update_turns")
            if not isinstance(updates, list) or not updates or len(updates) > 16:
                raise ValueError("Invalid planner decision")
            validated_updates = []
            for update in updates:
                if not isinstance(update, dict) or "index" not in update:
                    raise ValueError("Invalid planner decision")
                _ensure_allowed_keys(update, {"index", *_TURN_FIELDS})
                index = update.get("index")
                if not _is_int(index) or index < 0:
                    raise ValueError("Invalid planner decision")
                fields = {key: value for key, value in update.items() if key != "index"}
                if not fields:
                    raise ValueError("Invalid planner decision")
                normalized_turn = _validate_turn(fields, require_text=False, voices_len=None)
                validated_updates.append({"index": index, **normalized_turn})
            normalized["update_turns"] = validated_updates
        if "remove_turns" in operation:
            indices = operation.get("remove_turns")
            if not isinstance(indices, list) or not indices or len(indices) > MAX_TURNS:
                raise ValueError("Invalid planner decision")
            validated_indices = []
            for index in indices:
                if not _is_int(index) or index < 0:
                    raise ValueError("Invalid planner decision")
                validated_indices.append(index)
            if len(set(validated_indices)) != len(validated_indices):
                raise ValueError("Invalid planner decision")
            normalized["remove_turns"] = validated_indices
        if "split_turns" in operation:
            splits = operation.get("split_turns")
            if not isinstance(splits, list) or not splits or len(splits) > 16:
                raise ValueError("Invalid planner decision")
            validated_splits = []
            for split in splits:
                _ensure_allowed_keys(split, {"index", "at_word", "speaker", "pause_sec"})
                index = split.get("index")
                at_word = split.get("at_word")
                if not _is_int(index) or index < 0:
                    raise ValueError("Invalid planner decision")
                if not _is_int(at_word) or at_word < 1:
                    raise ValueError("Invalid planner decision")
                entry = {"index": index, "at_word": at_word}
                if "speaker" in split:
                    speaker = split.get("speaker")
                    if not _is_int(speaker) or speaker < 0:
                        raise ValueError("Invalid planner decision")
                    entry["speaker"] = speaker
                if "pause_sec" in split:
                    pause = split.get("pause_sec")
                    if not _is_finite_number(pause) or not (0.0 <= float(pause) <= 600.0):
                        raise ValueError("Invalid planner decision")
                    entry["pause_sec"] = float(pause)
                validated_splits.append(entry)
            normalized["split_turns"] = validated_splits
        return normalized

    if op_type == "edit_audio":
        _ensure_allowed_keys(
            operation,
            allowed("instruction", "source", "source_text", "target_text", "seed", "num_steps"),
        )
        normalized = {"type": "edit_audio"}
        normalized.update(_validate_edit_audio_fields(operation))
        normalized.setdefault("source", "dry")
        return normalized

    if op_type == "clear_edits":
        _ensure_allowed_keys(operation, allowed())
        return dict(type="clear_edits")

    if op_type == "select_rir":
        _ensure_allowed_keys(operation, allowed("rir"))
        if "rir" not in operation:
            raise ValueError("Invalid planner decision")
        value = operation.get("rir")
        if value is not None:
            if _is_int(value):
                if value < 0:
                    raise ValueError("Invalid planner decision")
            elif isinstance(value, str):
                if not value.strip() or "\x00" in value:
                    raise ValueError("Invalid planner decision")
            else:
                raise ValueError("Invalid planner decision")
        return {"type": "select_rir", "rir": value}

    if op_type == "select_background":
        _ensure_allowed_keys(
            operation,
            allowed("category", "asset", "background", "low_interference"),
        )
        if not any(key in operation for key in ("category", "asset", "background")):
            raise ValueError("Invalid planner decision")
        normalized = {"type": "select_background"}
        if "low_interference" in operation:
            if type(operation.get("low_interference")) is not bool:
                raise ValueError("Invalid planner decision")
            normalized["low_interference"] = operation["low_interference"]
        if "category" in operation:
            category = operation.get("category")
            if not isinstance(category, str) or category not in BACKGROUND_CATEGORIES:
                raise ValueError("Invalid planner decision")
            if category == "speech":
                raise ValueError("Invalid planner decision")
            normalized["category"] = category
        if "asset" in operation and "background" in operation:
            raise ValueError("Invalid planner decision")
        if "background" in operation:
            value = operation.get("background")
            if value is None:
                if "category" in normalized:
                    raise ValueError("Invalid planner decision")
                normalized["background"] = None
                return normalized
            if _is_int(value):
                if value < 0:
                    raise ValueError("Invalid planner decision")
                normalized["asset"] = value
            elif isinstance(value, str) and value.strip() and "\x00" not in value:
                normalized["asset"] = value
            else:
                raise ValueError("Invalid planner decision")
        elif "asset" in operation:
            value = operation.get("asset")
            if value is None:
                if "category" in normalized:
                    raise ValueError("Invalid planner decision")
                normalized["background"] = None
                return normalized
            if _is_int(value):
                if value < 0:
                    raise ValueError("Invalid planner decision")
                normalized["asset"] = value
            elif isinstance(value, str) and value.strip() and "\x00" not in value:
                normalized["asset"] = value
            else:
                raise ValueError("Invalid planner decision")
        return normalized

    raise ValueError("Invalid planner decision")


def normalize_planner_decision(decision, *, allowed_devices=None, allow_probe=False):
    """Validate and normalize a Planner JSON decision."""

    if not isinstance(decision, dict):
        raise ValueError("Invalid planner decision")
    action = decision.get("action")
    if not isinstance(action, str):
        raise ValueError("Invalid planner decision")
    allowed_devices = tuple(allowed_devices or DEFAULT_DEVICES)

    if action == "stop":
        _ensure_allowed_keys(decision, {"action", "changes", "reason"})
        if "changes" in decision and decision.get("changes") != {}:
            raise ValueError("Invalid planner decision")
        if "reason" in decision:
            reason = decision.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Invalid planner decision")
        return copy.deepcopy(decision)

    if action == "probe":
        if not allow_probe:
            raise ValueError("Invalid planner decision")
        _ensure_allowed_keys(decision, {"action", "base_id", "groups", "reason"})
        if "base_id" in decision:
            base_id = decision.get("base_id")
            if not isinstance(base_id, str) or not base_id.strip():
                raise ValueError("Invalid planner decision")
        groups = decision.get("groups")
        if not isinstance(groups, list) or not groups:
            raise ValueError("Invalid planner decision")
        for group in groups:
            if not isinstance(group, str) or not group.strip():
                raise ValueError("Invalid planner decision")
        if "reason" in decision:
            reason = decision.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Invalid planner decision")
        return copy.deepcopy(decision)

    if action == "edit":
        _ensure_allowed_keys(
            decision, {"action", "base_id", "changes", "operations", "actions", "reason"}
        )
        normalized = {"action": "edit"}
        if "base_id" in decision:
            base_id = decision.get("base_id")
            if not isinstance(base_id, str) or not base_id.strip():
                raise ValueError("Invalid planner decision")
            normalized["base_id"] = base_id
        if "reason" in decision:
            reason = decision.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Invalid planner decision")
            normalized["reason"] = reason
        if "changes" in decision and "operations" in decision:
            raise ValueError("Invalid planner decision")
        if "actions" in decision and "operations" in decision:
            raise ValueError("Invalid planner decision")
        changes = decision.get("changes")
        operations = decision.get("operations", decision.get("actions"))
        has_changes = False
        if changes is not None:
            if not isinstance(changes, dict):
                raise ValueError("Invalid planner decision")
            if changes:
                _ensure_allowed_keys(changes, LEGACY_CHANGE_FIELDS)
                validated_changes = {}
                if "device" in changes:
                    validated_changes["device"] = _validate_device(changes["device"], allowed_devices)
                for field in ("snr_db", "snr_offset_db"):
                    if field in changes:
                        validated_changes[field] = _validate_ranged(field, changes[field])
                normalized["changes"] = validated_changes
                has_changes = True
            elif "changes" in decision and "operations" not in decision and operations is None:
                raise ValueError("Invalid planner decision")
        has_operations = False
        if operations is not None:
            if not isinstance(operations, list) or not operations:
                raise ValueError("Invalid planner decision")
            if len(operations) > MAX_OPERATIONS:
                raise ValueError("Invalid planner decision")
            normalized_ops = [
                validate_operation(operation, allowed_devices=allowed_devices)
                for operation in operations
            ]
            normalized["operations"] = normalized_ops
            has_operations = True
        if not has_changes and not has_operations:
            raise ValueError("Invalid planner decision")
        return normalized

    if action in OPERATION_TYPES and action != "orchestrate_turns":
        # Atomic shorthand: {"action": "select_rir", "rir": ...}
        extra_keys = set(decision) - {"action", "base_id", "reason"}
        op_dict = {"type": action}
        op_dict.update({key: decision[key] for key in extra_keys})
        normalized_op = validate_operation(op_dict, allowed_devices=allowed_devices)
        normalized = {"action": "edit", "operations": [normalized_op]}
        if "base_id" in decision:
            base_id = decision.get("base_id")
            if not isinstance(base_id, str) or not base_id.strip():
                raise ValueError("Invalid planner decision")
            normalized["base_id"] = base_id
        if "reason" in decision:
            reason = decision.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Invalid planner decision")
            normalized["reason"] = reason
        return normalized

    if action == "orchestrate_turns":
        extra_keys = set(decision) - {"action", "base_id", "reason"}
        op_dict = {"type": "orchestrate_turns"}
        op_dict.update({key: decision[key] for key in extra_keys})
        normalized_op = validate_operation(op_dict, allowed_devices=allowed_devices)
        normalized = {"action": "edit", "operations": [normalized_op]}
        if "base_id" in decision:
            base_id = decision.get("base_id")
            if not isinstance(base_id, str) or not base_id.strip():
                raise ValueError("Invalid planner decision")
            normalized["base_id"] = base_id
        if "reason" in decision:
            reason = decision.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Invalid planner decision")
            normalized["reason"] = reason
        return normalized

    raise ValueError("Invalid planner decision")


def _validate_decision_for_execution(decision, runtime):
    allowed_devices = getattr(runtime, "allowed_devices", None) if runtime is not None else None
    return normalize_planner_decision(decision, allowed_devices=allowed_devices, allow_probe=False)


def _operation_list(decision):
    operations = []
    if decision.get("changes"):
        operation = {"type": "set_audio"}
        operation.update(copy.deepcopy(decision["changes"]))
        operations.append(operation)
    operations.extend(copy.deepcopy(decision.get("operations") or []))
    return operations


def _require_voice_design(runtime):
    adapter = getattr(runtime, "voice_design", None)
    if adapter is None:
        raise VoiceDesignUnavailableError(
            "VoiceDesign unavailable: no VoiceDesign adapter configured"
        )
    if hasattr(adapter, "require_available"):
        return adapter.require_available()
    if hasattr(adapter, "availability"):
        status = adapter.availability()
        if not status.get("available"):
            raise VoiceDesignUnavailableError(
                f"VoiceDesign unavailable: {status.get('reason', 'unknown')}"
            )
        return status
    return {}


def _require_edit(runtime):
    check = getattr(runtime, "require_edit_available", None)
    if callable(check):
        check()
        return
    adapter = getattr(runtime, "edit_adapter", None)
    if adapter is not None and hasattr(adapter, "require_available"):
        adapter.require_available()
        return
    if adapter is None and getattr(runtime, "edit_required", False):
        raise RuntimeError("dots.tts.edit is not configured")


def _require_tts(runtime):
    check = getattr(runtime, "require_tts_available", None)
    if callable(check):
        check()


def _resolved_copy(value):
    return copy.deepcopy(value) if isinstance(value, (dict, list)) else value


def _apply_speaker_design(op):
    instruct = op.get("instruct")
    descriptor = {
        "kind": "voice_design",
        "instruct": instruct,
        "language": op.get("language", "Auto"),
        "seed": int(op.get("seed", 1234)),
    }
    digest = hashlib.sha256(
        f"{instruct}\0{descriptor['language']}\0{descriptor['seed']}".encode("utf-8")
    ).hexdigest()[:12]
    descriptor["id"] = "voice-design-" + digest
    return descriptor


def execute_operations(recipe, decision, runtime=None):
    """Apply a validated planner edit decision deterministically.

    Returns ``{"recipe": ..., "operations": [records], "action": "edit"}``.
    Each operation record contains the structured operation plus input/output
    asset references resolved by the deterministic executor.
    """

    normalized = _validate_decision_for_execution(decision, runtime)
    if normalized.get("action") != "edit":
        raise ValueError("execute_operations only accepts edit decisions")
    rec = copy.deepcopy(recipe) if isinstance(recipe, dict) else {}
    records = []
    had_voices = "voices" in rec
    had_turns = "turns" in rec
    had_audio_edits = "audio_edits" in rec
    voices = rec.get("voices") if had_voices else []
    if not isinstance(voices, list):
        raise ValueError("recipe.voices must be a list")
    turns = rec.get("turns") if had_turns else []
    if not isinstance(turns, list):
        raise ValueError("recipe.turns must be a list")
    audio_edits = rec.get("audio_edits") if had_audio_edits else []
    if not isinstance(audio_edits, list):
        raise ValueError("recipe.audio_edits must be a list")
    inherited_audio_edits = len(audio_edits)
    voices_changed = False
    turns_changed = False
    audio_edits_changed = False
    max_speakers = int(getattr(runtime, "max_speakers", MAX_SPEAKERS))
    max_turns = int(getattr(runtime, "max_turns", MAX_TURNS))

    operation_list = _operation_list(normalized)
    for op in operation_list:
        op_type = op["type"]
        record = {
            "operation": copy.deepcopy(op),
            "type": op_type,
            "inputs": {},
            "outputs": {},
            "status": "ok",
        }
        if op_type == "set_audio":
            inputs = {}
            outputs = {}
            for field in ("device", "snr_db", "snr_offset_db"):
                if field in op:
                    inputs[field] = rec.get(field)
                    rec[field] = op[field]
                    outputs[field] = rec[field]
            record["inputs"] = inputs
            record["outputs"] = outputs
        elif op_type == "reselect_speaker":
            slot = int(op.get("speaker", 0))
            if slot < 0 or slot >= len(voices):
                raise ValueError(f"speaker index out of range: {slot}")
            _require_tts(runtime)
            resolver = getattr(runtime, "resolve_voice", None)
            if resolver is None:
                raise RuntimeError("external voice catalog is not configured")
            resolved = resolver(op)
            old = _resolved_copy(voices[slot])
            voices[slot] = resolved
            voices_changed = True
            record["inputs"] = {"speaker": slot, "previous_voice": old, "request": {
                key: op[key] for key in ("voice_id", "voice_index") if key in op
            }}
            record["outputs"] = {"speaker": slot, "voice": _resolved_copy(resolved)}
        elif op_type == "voice_design":
            slot = int(op.get("speaker", 0))
            if slot > len(voices):
                raise ValueError(f"speaker index out of range: {slot}")
            status = _require_voice_design(runtime)
            descriptor = _apply_speaker_design(op)
            old = _resolved_copy(voices[slot]) if slot < len(voices) else None
            if slot == len(voices):
                if len(voices) >= max_speakers:
                    raise ValueError("too many speakers")
                voices.append(descriptor)
            else:
                voices[slot] = descriptor
            voices_changed = True
            record["inputs"] = {"speaker": slot, "previous_voice": old}
            record["outputs"] = {
                "speaker": slot,
                "voice": _resolved_copy(descriptor),
                "adapter": copy.deepcopy(status),
            }
        elif op_type == "add_speaker":
            if len(voices) >= max_speakers:
                raise ValueError("too many speakers")
            if "instruct" in op:
                status = _require_voice_design(runtime)
                descriptor = _apply_speaker_design(op)
                adapter_status = status
            else:
                _require_tts(runtime)
                resolver = getattr(runtime, "resolve_voice", None)
                if resolver is None:
                    raise RuntimeError("external voice catalog is not configured")
                descriptor = resolver(op)
                adapter_status = None
            new_slot = len(voices)
            voices.append(descriptor)
            voices_changed = True
            added_turns = []
            for raw_turn in op.get("turns", []):
                turn = dict(raw_turn)
                if "speaker" not in turn:
                    turn["speaker"] = new_slot
                if turn["speaker"] < 0 or turn["speaker"] >= len(voices):
                    raise ValueError("turn speaker index out of range")
                if "text" not in turn and "from_turn" not in turn:
                    raise ValueError("turn text is required")
                if "from_turn" in turn:
                    source_index = turn["from_turn"]
                    if source_index >= len(turns):
                        raise ValueError("from_turn index out of range")
                    turn["text"] = turns[source_index].get("text", "")
                    turn.pop("from_turn", None)
                if len(turns) + len(added_turns) >= max_turns:
                    raise ValueError("too many turns")
                added_turns.append(turn)
            if added_turns:
                turns.extend(copy.deepcopy(added_turns))
                turns_changed = True
            record["inputs"] = {
                "request": {
                    key: op[key]
                    for key in ("voice_id", "voice_index", "instruct", "language", "seed")
                    if key in op
                }
            }
            record["outputs"] = {
                "speaker": new_slot,
                "voice": _resolved_copy(descriptor),
                "added_turns": len(added_turns),
            }
            if adapter_status is not None:
                record["outputs"]["adapter"] = copy.deepcopy(adapter_status)
        elif op_type == "remove_speaker":
            slot = int(op["speaker"])
            if slot < 0 or slot >= len(voices):
                raise ValueError(f"speaker index out of range: {slot}")
            if len(voices) <= 1:
                raise ValueError("cannot remove the last speaker")
            reassign = op.get("reassign_to")
            new_target = None
            if reassign is not None:
                reassign = int(reassign)
                if reassign == slot:
                    raise ValueError(
                        "remove_speaker reassign_to must not reference the removed speaker"
                    )
                if reassign < 0 or reassign >= len(voices):
                    raise ValueError(
                        f"remove_speaker reassign_to out of range: {reassign}"
                    )
                new_target = reassign - 1 if reassign > slot else reassign
            removed_voice = _resolved_copy(voices.pop(slot))
            voices_changed = True
            kept_turns = []
            removed_turns = 0
            reassigned = 0
            remapped = 0
            for turn in turns:
                speaker = turn.get("speaker", 0)
                if speaker == slot:
                    if new_target is None:
                        removed_turns += 1
                        continue
                    turn["speaker"] = new_target
                    reassigned += 1
                elif speaker > slot:
                    turn["speaker"] = speaker - 1
                    remapped += 1
                kept_turns.append(turn)
            turns[:] = kept_turns
            turns_changed = True
            record["inputs"] = {"speaker": slot}
            if reassign is not None:
                record["inputs"]["reassign_to"] = reassign
            record["outputs"] = {
                "removed_voice": removed_voice,
                "removed_turns": removed_turns,
                "reassigned_turns": reassigned,
                "remapped_turns": remapped,
                "remaining_speakers": len(voices),
            }
            if new_target is not None:
                record["outputs"]["reassign_to_scene_index"] = new_target
        elif op_type == "arrange_turns":
            voices_len = len(voices)
            if voices_len <= 0:
                raise ValueError("recipe has no voices for turns")
            if "turns" in op:
                new_turns = []
                for raw_turn in op["turns"]:
                    turn = dict(raw_turn)
                    if "speaker" not in turn:
                        turn["speaker"] = 0
                    if turn["speaker"] >= voices_len:
                        raise ValueError("turn speaker index out of range")
                    if "from_turn" in turn:
                        source_index = turn["from_turn"]
                        if source_index < 0 or source_index >= len(turns):
                            raise ValueError("from_turn index out of range")
                        turn["text"] = turns[source_index].get("text", "")
                        turn.pop("from_turn", None)
                    new_turns.append(turn)
                if not new_turns or len(new_turns) > max_turns:
                    raise ValueError("invalid turn count")
                old_count = len(turns)
                turns[:] = copy.deepcopy(new_turns)
                turns_changed = True
                record["inputs"] = {"turns_before": old_count}
                record["outputs"] = {"turns_after": len(turns)}
            else:
                inputs = {"turns_before": len(turns)}
                if "split_turns" in op:
                    # Split higher indices first so earlier indices stay valid.
                    for split in sorted(op["split_turns"], key=lambda item: item["index"], reverse=True):
                        index = split["index"]
                        if index < 0 or index >= len(turns):
                            raise ValueError("split_turns index out of range")
                        original = turns[index]
                        words = str(original.get("text", "")).split()
                        at_word = split["at_word"]
                        if at_word <= 0 or at_word >= len(words):
                            raise ValueError("split at_word out of range for turn text")
                        second_speaker = split.get("speaker", original.get("speaker", 0))
                        if second_speaker < 0 or second_speaker >= voices_len:
                            raise ValueError("split speaker index out of range")
                        first = copy.deepcopy(original)
                        second = copy.deepcopy(original)
                        first["text"] = " ".join(words[:at_word])
                        second["text"] = " ".join(words[at_word:])
                        second["speaker"] = second_speaker
                        second["start_sec"] = None
                        first.pop("edit", None)
                        second.pop("edit", None)
                        if "pause_sec" in split:
                            first["pause_sec"] = split["pause_sec"]
                        else:
                            first.setdefault("pause_sec", 0.0)
                        if len(turns) + 1 > max_turns:
                            raise ValueError("too many turns")
                        turns[index:index + 1] = [first, second]
                if "remove_turns" in op:
                    for index in sorted(op["remove_turns"], reverse=True):
                        if index < 0 or index >= len(turns):
                            raise ValueError("remove_turns index out of range")
                        turns.pop(index)
                if "update_turns" in op:
                    for update in op["update_turns"]:
                        index = update["index"]
                        if index < 0 or index >= len(turns):
                            raise ValueError("update_turns index out of range")
                        turn = turns[index]
                        fields = {key: value for key, value in update.items() if key != "index"}
                        if "from_turn" in fields:
                            source_index = fields.pop("from_turn")
                            if source_index < 0 or source_index >= len(turns):
                                raise ValueError("from_turn index out of range")
                            turn["text"] = turns[source_index].get("text", "")
                        if "speaker" in fields and (
                            fields["speaker"] < 0 or fields["speaker"] >= voices_len
                        ):
                            raise ValueError("turn speaker index out of range")
                        turn.update(copy.deepcopy(fields))
                if "add_turns" in op:
                    for raw_turn in op["add_turns"]:
                        turn = dict(raw_turn)
                        if "speaker" not in turn:
                            turn["speaker"] = 0
                        if turn["speaker"] < 0 or turn["speaker"] >= voices_len:
                            raise ValueError("turn speaker index out of range")
                        if "from_turn" in turn:
                            source_index = turn["from_turn"]
                            if source_index < 0 or source_index >= len(turns):
                                raise ValueError("from_turn index out of range")
                            turn["text"] = turns[source_index].get("text", "")
                            turn.pop("from_turn", None)
                        if len(turns) >= max_turns:
                            raise ValueError("too many turns")
                        turns.append(turn)
                if not turns:
                    raise ValueError("arrange_turns leaves no dialogue turns")
                turns_changed = True
                record["inputs"] = inputs
                record["outputs"] = {"turns_after": len(turns)}
        elif op_type == "edit_audio":
            _require_edit(runtime)
            expected_text = getattr(runtime, "expected_text", None)
            if isinstance(expected_text, str) and expected_text.strip():
                compile_edit_instruction(op["instruction"], expected_text)
            edit = {
                "instruction": op["instruction"],
                "source": op.get("source", "dry"),
            }
            for field in ("source_text", "target_text", "seed", "num_steps"):
                if field in op:
                    edit[field] = op[field]
            audio_edits.append(edit)
            audio_edits_changed = True
            record["inputs"] = {"edit": copy.deepcopy(edit)}
            record["outputs"] = {"audio_edits_count": len(audio_edits)}
        elif op_type == "clear_edits":
            cleared = copy.deepcopy(audio_edits)
            audio_edits[:] = []
            inherited_audio_edits = 0
            audio_edits_changed = True
            record["inputs"] = dict(previous_audio_edits=cleared)
            record["outputs"] = dict(
                cleared_audio_edits=len(cleared), audio_edits_count=len(audio_edits)
            )
        elif op_type == "select_rir":
            value = op.get("rir")
            old = _resolved_copy(rec.get("rir"))
            if value is None:
                rec["rir"] = None
                resolved = None
            else:
                resolver = getattr(runtime, "resolve_rir", None)
                if resolver is None:
                    raise RuntimeError("RIR catalog is not configured")
                resolved = resolver(value)
                rec["rir"] = _resolved_copy(resolved)
            record["inputs"] = {"previous_rir": old, "request": value}
            record["outputs"] = {"rir": _resolved_copy(resolved)}
        elif op_type == "select_background":
            old = _resolved_copy(rec.get("background"))
            disable = "background" in op and op.get("background") is None
            if "asset" in op and op.get("asset") is None:
                disable = True
            if disable:
                rec["background"] = None
                resolved = None
            else:
                category = op.get("category")
                asset = op.get("asset", op.get("background"))
                resolver = getattr(runtime, "resolve_background", None)
                if resolver is None:
                    raise RuntimeError("background catalog is not configured")
                try:
                    resolved = resolver(
                        category=category,
                        asset=asset,
                        low_interference=op.get("low_interference"),
                    )
                except BackgroundPolicyError:
                    raise
                rec["background"] = _resolved_copy(resolved)
            record["inputs"] = {
                "previous_background": old,
                "request": {
                    key: op[key]
                    for key in ("category", "asset", "background", "low_interference")
                    if key in op
                },
            }
            record["outputs"] = {"background": _resolved_copy(resolved)}
        else:  # pragma: no cover - validated above
            raise ValueError("Invalid planner decision")
        if op_type in _STRUCTURAL_OPERATIONS and inherited_audio_edits:
            cleared = audio_edits[:inherited_audio_edits]
            del audio_edits[:inherited_audio_edits]
            inherited_audio_edits = 0
            audio_edits_changed = True
            record["inputs"]["previous_audio_edits"] = copy.deepcopy(cleared)
            record["outputs"]["cleared_audio_edits"] = len(cleared)
            record["outputs"]["audio_edits_count"] = len(audio_edits)
        records.append(record)

    if had_voices or voices_changed:
        if not voices:
            raise ValueError("recipe must keep at least one speaker")
        if len(voices) > max_speakers:
            raise ValueError("too many speakers")
        rec["voices"] = voices
    if had_turns or turns_changed:
        if not turns:
            raise ValueError("recipe must keep at least one dialogue turn")
        if len(turns) > max_turns:
            raise ValueError("too many turns")
        for turn in turns:
            if not isinstance(turn, dict):
                raise ValueError("turn must be a dict")
            speaker = turn.get("speaker", 0)
            if not _is_int(speaker) or speaker < 0 or (voices and speaker >= len(voices)):
                raise ValueError("turn speaker index out of range")
            text = turn.get("text")
            if not isinstance(text, str):
                raise ValueError("turn text must be a string")
        rec["turns"] = turns
    if had_audio_edits or audio_edits_changed:
        rec["audio_edits"] = audio_edits
    final_turns = rec.get("turns") if isinstance(rec.get("turns"), list) else []
    for turn in final_turns:
        if not isinstance(turn, dict):
            continue
        turn_edit = turn.get("edit")
        if isinstance(turn_edit, str) and turn_edit.strip():
            compile_edit_instruction(turn_edit, turn.get("text") or "")
    if turns_changed and final_turns and isinstance(final_turns[-1], dict):
        last_pause = final_turns[-1].get("pause_sec")
        if (
            _is_finite_number(last_pause)
            and float(last_pause) > 0.0
        ):
            raise ValueError(
                "trailing pause_sec on the final turn is not allowed; use Dots TTS Edit pause controls via turn.edit"
            )
    if rec.get("audio_edits"):
        speakers = {
            turn.get("speaker", 0)
            for turn in final_turns
            if isinstance(turn, dict)
        }
        if len(speakers) > 1:
            raise ValueError(
                "global edit_audio is forbidden for multi-speaker dialogue; use per-turn edit controls"
            )
    expected_text = getattr(runtime, "expected_text", None)
    if isinstance(expected_text, str) and expected_text.strip():
        expected_words = _WORDS.findall(expected_text.lower())
        actual_words = _WORDS.findall(
            " ".join(
                str(turn.get("text", ""))
                for turn in final_turns
                if isinstance(turn, dict)
            ).lower()
        )
        if expected_words and actual_words != expected_words:
            raise ValueError(
                "operations must preserve the original transcript word sequence; use reassign_to instead of dropping turns"
            )
    return {"recipe": rec, "operations": records, "action": "edit"}
