import json
import math
import subprocess

from . import actions
from .backends import ROLE_PROMPTS, _parse_json_object
from .profile import normalize

ALLOWED_METRICS = (
    "snr_db",
    "dnsmos_sig",
    "rt60_sec",
    "c50_db",
    "gender",
    "speaker_genders",
    "pitch",
    "speaker_count",
    "overlap_ratio",
    "music_present",
    "duration_sec",
    "nonspeech_ratio",
    "speech_rate_wpm",
    "speech_rate_band",
    "speaker_volume",
    "silence_ratio",
    "leading_silence_sec",
    "trailing_silence_sec",
    "internal_silence_sec",
    "max_internal_pause_sec",
    "internal_pause_count",
)
ALLOWED_DEVICES = actions.DEFAULT_DEVICES
RECIPE_RANGES = actions.RECIPE_RANGES

_UNSAFE_KEYS = frozenset(
    {"path", "wav", "audio", "transcript", "text", "keys", "file", "file_path", "source_text", "target_text"}
)


def _is_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float):
        return math.isfinite(value)
    return True


def _safe_snapshot(value, depth=0):
    if depth > 6:
        return None
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if str(key).lower() in _UNSAFE_KEYS:
                continue
            result[key] = _safe_snapshot(item, depth + 1)
        return result
    if isinstance(value, list):
        return [_safe_snapshot(item, depth + 1) for item in value[:128]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _decision_error(message, reason):
    error = ValueError(message)
    error.safe_reason = reason
    return error


def _safe_failure_reason(error):
    reason = getattr(error, "safe_reason", None)
    if isinstance(reason, str) and reason:
        return reason
    return "decision_invalid"


def _record_decision_retry(trace, role, reason):
    trace.append(
        dict(
            role=role if isinstance(role, str) else "unknown",
            model="deepseek-flash",
            error="decision_retry",
            attempt=1,
            reason=reason,
        )
    )


def metrics(tags):
    if not isinstance(tags, dict):
        return {}
    allowed_values = {
        "gender": {"male", "female", "unknown"},
        "pitch": {"low", "mid", "medium", "normal", "high", "variable", "unknown"},
        "speaker_volume": {"low", "normal", "loud", "variable", "unknown"},
        "speech_rate_band": {"slow", "normal", "medium", "fast", "variable", "unknown"},
    }
    result = {}
    for key in ALLOWED_METRICS:
        if key == "speaker_genders":
            continue
        if key not in tags:
            continue
        value = tags[key]
        if key in allowed_values:
            if isinstance(value, str) and value in allowed_values[key]:
                result[key] = value
        elif key == "music_present":
            if isinstance(value, bool):
                result[key] = value
        elif _is_finite_number(value):
            result[key] = value
    profiles = tags.get("profiles")
    if isinstance(profiles, list):
        genders = []
        for profile in profiles:
            if isinstance(profile, dict):
                gender = profile.get("gender")
                genders.append(gender if isinstance(gender, str) else None)
            else:
                genders.append(None)
        result["speaker_genders"] = genders
    elif "speaker_genders" in tags and isinstance(tags.get("speaker_genders"), list):
        result["speaker_genders"] = [
            item if isinstance(item, str) else None
            for item in tags["speaker_genders"][:16]
        ]
    return result


def bounded_recipe(recipe, allowed_devices=None):
    if not isinstance(recipe, dict):
        return {}
    allowed_devices = tuple(allowed_devices or ALLOWED_DEVICES)
    bounded = {}
    device = recipe.get("device")
    if device in allowed_devices:
        bounded["device"] = device
    for field, (lower, upper) in RECIPE_RANGES.items():
        value = recipe.get(field)
        if _is_finite_number(value) and lower <= value <= upper:
            bounded[field] = value
    if "voices" in recipe and isinstance(recipe.get("voices"), list):
        voices = []
        for voice in recipe["voices"][: actions.MAX_SPEAKERS]:
            if isinstance(voice, dict):
                item = {}
                for key in ("id", "kind", "gender", "dialect", "instruct", "language", "seed"):
                    if key in voice and isinstance(voice[key], (str, int, float, bool)):
                        item[key] = voice[key]
                voices.append(item)
            elif isinstance(voice, int) and not isinstance(voice, bool):
                voices.append({"index": voice})
            elif isinstance(voice, str):
                voices.append({"id": voice})
            else:
                voices.append({})
        bounded["voices"] = voices
    if "turns" in recipe and isinstance(recipe.get("turns"), list):
        turns = []
        for turn in recipe["turns"][: actions.MAX_TURNS]:
            if not isinstance(turn, dict):
                continue
            item = {}
            for key in ("speaker", "start_sec", "gain_db", "rate", "pause_sec"):
                if key in turn and (
                    turn[key] is None or _is_finite_number(turn[key])
                ):
                    item[key] = turn[key]
            text = turn.get("text")
            if isinstance(text, str):
                item["word_count"] = len(text.split())
            turn_edit = turn.get("edit") or turn.get("edit_instruction")
            item["has_edit"] = bool(turn_edit)
            if isinstance(turn_edit, str) and turn_edit.strip():
                item["edit"] = turn_edit
            turns.append(item)
        bounded["turns"] = turns
    if "rir" in recipe:
        rir = recipe.get("rir")
        if rir is None:
            bounded["rir"] = None
        elif isinstance(rir, dict):
            item = {}
            for key in ("id", "rt60_sec", "c50_db"):
                if key in rir and (
                    rir[key] is None or isinstance(rir[key], (str, int, float))
                ):
                    item[key] = rir[key]
            bounded["rir"] = item
        elif isinstance(rir, (int, str)) and not isinstance(rir, bool):
            bounded["rir"] = rir
    if "background" in recipe:
        background = recipe.get("background")
        if background is None:
            bounded["background"] = None
        elif isinstance(background, dict):
            item = {}
            for key in ("id", "category", "low_interference", "interference", "interference_score"):
                if key in background:
                    item[key] = background[key]
            bounded["background"] = item
        elif isinstance(background, (int, str)) and not isinstance(background, bool):
            bounded["background"] = background
    if "audio_edits" in recipe and isinstance(recipe.get("audio_edits"), list):
        bounded["audio_edits"] = [
            {
                "instruction": edit.get("instruction"),
                "source": edit.get("source", "dry"),
                "has_source_text": "source_text" in edit,
                "has_target_text": "target_text" in edit,
            }
            for edit in recipe["audio_edits"][: actions.MAX_OPERATIONS]
            if isinstance(edit, dict) and isinstance(edit.get("instruction"), str)
        ]
    if "audio_edit" in recipe and isinstance(recipe.get("audio_edit"), dict):
        edits = [recipe["audio_edit"]]
        bounded["audio_edits"] = [
            {
                "instruction": edit.get("instruction"),
                "source": edit.get("source", "dry"),
                "has_source_text": "source_text" in edit,
                "has_target_text": "target_text" in edit,
            }
            for edit in edits
            if isinstance(edit.get("instruction"), str)
        ]
    return bounded


def _record_decision_failure(trace, role, error):
    trace.append(
        {
            "role": role if isinstance(role, str) else "unknown",
            "model": "deepseek-flash",
            "error": "decision_failed",
            "error_type": type(error).__name__,
            "reason": _safe_failure_reason(error),
        }
    )


def _validate_revision(decision):
    if set(decision) != {"accept", "stop", "reason"}:
        raise ValueError("Invalid revision decision")
    if type(decision.get("accept")) is not bool or type(decision.get("stop")) is not bool:
        raise ValueError("Invalid revision decision")
    reason = decision.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Invalid revision decision")


def _validate_reasoner(decision):
    if set(decision) != {"diagnosis"}:
        raise ValueError("Invalid diagnosis")
    diagnosis = decision.get("diagnosis")
    if not isinstance(diagnosis, str) or not diagnosis.strip():
        raise ValueError("Invalid diagnosis")


def _valid_planner_value(field, value, allowed_devices=None):
    if field == "device":
        return isinstance(value, str) and value in tuple(allowed_devices or ALLOWED_DEVICES)
    if field not in RECIPE_RANGES:
        return False
    if not _is_finite_number(value):
        return False
    lower, upper = RECIPE_RANGES[field]
    return lower <= value <= upper


def _validate_planner(decision, allowed_devices=None):
    try:
        normalized = actions.normalize_planner_decision(
            decision, allowed_devices=allowed_devices or ALLOWED_DEVICES, allow_probe=False
        )
    except ValueError as error:
        raise _decision_error("Invalid planner decision", "planner_schema_invalid") from error
    return normalized


def _history_evidence(context):
    history = context.get("history") or []
    if not isinstance(history, list):
        history = []
    history_metrics = []
    best_history = None
    best_id = context.get("best_id")
    for item in history:
        if not isinstance(item, dict):
            continue
        item_metrics = metrics(normalize(item.get("tags") or {}))
        hard_gates = item.get("hard_gates")
        if isinstance(hard_gates, dict):
            item_metrics["hard_gate_passed"] = bool(hard_gates.get("passed"))
            if isinstance(hard_gates.get("failures"), list):
                item_metrics["hard_gate_failures"] = list(hard_gates["failures"])[:8]
        optimization = item.get("optimization")
        if isinstance(optimization, dict):
            if _is_finite_number(optimization.get("duration_ratio")):
                item_metrics["duration_ratio"] = optimization["duration_ratio"]
            if _is_finite_number(optimization.get("duration_ratio_score")):
                item_metrics["duration_ratio_score"] = optimization["duration_ratio_score"]
        diagnostics = item.get("diagnostics")
        if isinstance(diagnostics, dict) and isinstance(diagnostics.get("speaker_source"), dict):
            source = diagnostics["speaker_source"].get("source")
            if isinstance(source, str):
                item_metrics["speaker_source"] = source
        soft_gates = item.get("soft_gates")
        if isinstance(soft_gates, dict):
            pause_gate = soft_gates.get("pause")
            if isinstance(pause_gate, dict):
                if pause_gate.get("evaluated"):
                    item_metrics["pause_gate_passed"] = bool(pause_gate.get("passed"))
                failures = pause_gate.get("failures")
                if isinstance(failures, list):
                    item_metrics["pause_gate_failures"] = [
                        item for item in failures[:8] if isinstance(item, str)
                    ]
        history_metrics.append(item_metrics)
        if best_id is not None and item.get("id") == best_id:
            best_history = item_metrics
    if best_history is None:
        for item in reversed(history):
            if not isinstance(item, dict):
                continue
            review = item.get("review")
            if isinstance(review, dict) and review.get("accept"):
                best_history = metrics(normalize(item.get("tags") or {}))
                break
    return history_metrics, best_history


class ClaudeDeepSeek:
    def __init__(self, config):
        self.config = dict(config or {}) if isinstance(config, dict) else {}
        devices = self.config.get("device_presets") or self.config.get("allowed_devices")
        if isinstance(devices, (list, tuple)) and devices:
            self.allowed_devices = tuple(str(item) for item in devices)
        else:
            self.allowed_devices = ALLOWED_DEVICES
        self.trace = []

    def __call__(self, role, context):
        try:
            return self._decide(role, context)
        except Exception as error:
            _record_decision_failure(self.trace, role, error)
            raise

    def _role_rule(self, role, context):
        is_baseline = context.get("id") == "baseline"
        devices = ", ".join(self.allowed_devices)
        if role == "revision":
            if is_baseline:
                return (
                    "Revision baseline: provisionally accept a valid baseline with accept true only when all deterministic hard gates pass. "
                    "Hard gates are basic audio/transcript, exact SURE speaker_count and per-speaker gender composition, and final/original duration ratio within 0.85-1.15; missing labels fail closed and cannot be overridden by this decision. "
                    "Continue with stop false if the baseline SNR differs from the target SNR by more than 1 dB or if there is an actionable issue. "
                    "If the baseline is invalid or fails a hard gate, do not accept it. "
                    "Use the duration ratio optimization score (closer to 1 is better); never chase or optimize low DNSMOS scores. "
                    "Use speaker_source diagnostics to tell whether a speaker issue comes from TTS dry audio or the background. "
                    "soft_gates.pause is a non-hard diagnostic derived from silence_segments; it does not override validity and must NEVER block accepting a valid hard-gate-passing baseline. Do not reject solely because pause_gate fails. "
                    "Return strict JSON with exactly boolean accept, boolean stop, and nonempty string reason."
                )
            return (
                "Revision: compare the candidate with the best history and accept only a valid candidate that passes all deterministic hard gates and is the best so far. "
                "Hard gates (basic audio/transcript, exact speaker_count and per-speaker gender composition, duration ratio 0.85-1.15) are enforced deterministically and cannot be overridden by accept true; missing labels fail closed. "
                "Set stop true when further revision is not useful, and never chase or optimize low DNSMOS scores. "
                "Optimize duration ratio toward 1 and prefer preserving speaker count/intelligibility over SNR. "
                "Use speaker_source diagnostics to attribute speaker problems to TTS or background. "
                "soft_gates.pause is a non-hard diagnostic derived from silence_segments; it does not override validity and must NEVER by itself prevent accepting a valid candidate that passes all hard gates. "
                "Accept a valid candidate that passes all hard gates and is the best so far whenever its duration ratio is reasonably close to 1 (for example 0.95-1.05) or no clearly actionable high-impact hard-gate fix remains; trailing silence from an RIR tail is not actionable and must not block acceptance. "
                "Never reject a valid hard-gate-passing candidate solely because soft_gates.pause fails. "
                "Return strict JSON with exactly boolean accept, boolean stop, and nonempty string reason."
            )
        if role == "reasoner":
            return (
                "Reasoner: diagnose mismatches using only the supplied allowlisted metrics, hard_gates, optimization score, speaker_source diagnostics and bounded recipe. "
                "Explain whether speaker count/gender problems originate in TTS dry audio or background per speaker_source, and whether duration ratio should move toward 1. "
                "A hard_gates failure named dry_precheck means the dry TTS dialogue already failed the target speaker_count/gender composition before RIR/background/device processing, so fix voices, turns, turn-level edits or reassign speaker slots instead of changing chain parameters. "
                "The original transcript word sequence is immutable: never suggest adding, removing, replacing, or reordering words to change duration or pauses; adjust turn rate, Dots TTS Edit pause controls, or turn layout instead. "
                "soft_gates.pause is a non-hard pause diagnostic over silence_segments preprocessed into leading_silence_sec, trailing_silence_sec, internal_silence_sec and max_internal_pause_sec; explain actionable internal pause mismatches and recommend Dots TTS Edit pause controls (turn.edit pause:N:ins|red:level) rather than trailing turn.pause_sec padding. "
                "Dots TTS Edit pause controls only insert/reduce pauses between words (1..word_count-1) and cannot create leading or trailing silence; leading silence can use first-turn start_sec, and trailing silence is affected by the RIR tail and must not be padded with final-turn pause_sec. "
                "Do not over-fix a non-hard pause mismatch once hard gates pass and duration ratio is acceptable. "
                "Singing background is allowed only if target labels explicitly contain singing; otherwise only music/ambient is allowed. "
                "Return strict JSON with exactly one string key diagnosis. Never chase or optimize low DNSMOS scores."
            )
        update_example = (
            chr(123)
            + '"type":"arrange_turns","update_turns":['
            + chr(123)
            + '"index":0,"speaker":1,"rate":1.1,"edit":"pause:1:red:1"'
            + chr(125)
            + "]}"
        )
        return (
            "Planner: support only edit or stop. Return strict JSON with only action edit or stop, optional base_id (nonempty string; use \"best\" to roll back to the best candidate), optional reason (nonempty string). "
            "Do not output any other top-level key, prose, markdown, file paths, transcripts, shell commands, or raw audio. "
            "For edit, provide changes and/or operations, never both. Legacy changes may contain only device in [" + devices + "], snr_db in [-10, 40], or snr_offset_db in [-12, 12], and must be nonempty. "
            "operations is a nonempty list (max 8) of layered structured operations, each an object with type and only its allowed keys: "
            "set_audio {device?, snr_db?, snr_offset_db?} with at least one field; device in [" + devices + "], snr_db in [-10, 40], snr_offset_db in [-12, 12]; "
            "reselect_speaker {speaker? (int>=0, default 0), voice_id (nonempty string) or voice_index (int>=0)} with exactly one of voice_id or voice_index from capabilities.voices; "
            "voice_design {speaker? (int>=0, default 0), instruct (nonempty string <=2000 chars), language? (nonempty string <=64 chars), seed? (int 0..4294967295)} only when capabilities.voice_design.available is true; "
            "add_speaker {voice_id|voice_index OR instruct, language?, seed?, turns?} with exactly one of external voice reference or instruct; language/seed allowed only with instruct; turns is 1..16 turn objects; "
            "remove_speaker {speaker (int>=0, required), reassign_to? (int>=0, must reference a different existing speaker)}; cannot remove the last speaker; without reassign_to the speaker's turns are dropped and later speaker indices remapped (old standalone default), while reassign_to reassigns those turns to the named speaker before remapping so transcript words are preserved (required in real runs); "
            "arrange_turns {turns? OR any of add_turns/update_turns/remove_turns/split_turns} (one of turns or incremental keys); turns fully replaces dialogue (1..64 turns); add_turns 1..16; update_turns 1..16 items each with index (int>=0) plus at least one turn field; remove_turns 1..64 unique int>=0 indices; split_turns 1..16 items {index (int>=0), at_word (int>=1 and less than that turn's word count), speaker? (int>=0), pause_sec? (0..600)}; "
            "turn fields: text (nonempty string <=4000 chars; required in turns/add_turns unless from_turn), from_turn (int>=0 source turn index, copies its text), speaker (int>=0, default 0), start_sec (null or 0..600), gain_db (-60..24), rate (0.5..2.0), pause_sec (0..600; appended silence after a turn; nonzero pause_sec on the final turn is rejected), edit (nonempty string <=4000 chars or null; per-turn dots.tts.edit instruction); "
            "update_turns example: " + update_example + "; "
            "edit_audio {instruction (nonempty string <=4000 chars), source? \"dry\" (default) or \"mix\", source_text? (string <=10000 chars), target_text? (string <=10000 chars), seed? (int 0..4294967295), num_steps? (int 1..128)}; "
            "clear_edits {type only, no other keys} clears inherited global audio_edits; structural operations (reselect_speaker, voice_design, add_speaker, remove_speaker, arrange_turns) automatically clear inherited global audio_edits while preserving new edit_audio operations from the same round; use clear_edits when you need to clear global edits explicitly; "
            "select_rir {rir (required): null or int>=0 index or nonempty id string from capabilities.rirs}; "
            "select_background {category? or asset? or background?, low_interference? bool}; category must be allowed background category (speech and singing follow policy below); asset/background is null to disable or int>=0/ nonempty string; asset and background are mutually exclusive; category cannot be combined with null asset/background; "
            "Singing background (category singing or a singing asset) is allowed ONLY when capabilities.singing_policy.target_allows_singing is true; otherwise use pure music or ambient categories only. Prefer low-interference singing. "
            "Speaker selection order: prefer external catalog voices FIRST via reselect_speaker/add_speaker with voice_id or voice_index from capabilities.voices; only when no external voice fits or for an explicit comparison use VoiceDesign (voice_design/add_speaker with instruct), and only when capabilities.voice_design.available is true. "
            "For multi-speaker recipes use per-turn edit instructions (the turn edit field via arrange_turns/update_turns or add_speaker turns); global edit_audio is forbidden for dialogue. "
            "For edit_audio.instruction or turn.edit ONLY use a control string like rate:1.08 (0.55-1.95, 2 decimals, excluding 1), pitch:-5 (semitones ±5/7/9), emotion:calm, or pause:4:ins:2 (after word 4, ins/red, level 1-3; word position must be 1..word_count-1 of that turn). The executor inserts local text. Never supply transcripts, prose instructions or raw markup. "
            "Use Dots TTS Edit (turn.edit via arrange_turns/update_turns for dialogue, or global edit_audio only for single-speaker) to actually insert/reduce internal pauses or change rate/pitch/emotion; do not use trailing turn.pause_sec to pad duration. "
            "The transcript word sequence is immutable: NEVER add, remove, reorder, or replace words in turn text to change duration; every turn text change must preserve the exact original transcript word sequence. To lengthen audio, lower turn rate and use valid Dots TTS Edit internal pause controls, not new text. "
            "Dots TTS Edit pause controls only work between words (1..word_count-1) and cannot create leading/trailing silence; leading silence can use first-turn start_sec, and trailing silence is affected by the RIR tail and is not actionable with final-turn pause_sec. "
            "soft_gates.pause is a non-hard diagnostic over leading_silence_sec, trailing_silence_sec, internal_silence_sec and max_internal_pause_sec; if it fails, only fix actionable internal pauses with valid Dots TTS Edit pause controls (and rate/turn layout as needed) while keeping hard gates and duration ratio as the priority. Do not chase trailing RIR tail or over-fix pause_gate. "
            "When planning duration or edit targets, account for the RIR tail: compute the dry target as the final target duration minus the current RIR tail (reverb tail from the active RIR; use capabilities.rirs rt60_sec and observed mix-minus-dry duration), and aim dry audio at that dry target before convolution instead of the final target duration directly. "
            "All actions are validated and executed by a deterministic executor; do not output file paths, transcripts, shell commands, or extra keys. "
            "Candidate hard gates are enforced by code: exact speaker_count and per-speaker gender composition plus duration ratio 0.85-1.15; missing labels fail. "
            "Aim for duration ratio 0.95-1.05, then prioritize intelligibility, speech rate and pause patterns before SNR; do not satisfy duration with trailing silence. Prefer small coherent layered changes, and roll back with base_id best if a branch regressed. "
            "Stop has no operations/changes and no extra keys. Never chase or optimize low DNSMOS scores."
        )

    def _decide(self, role, context):
        if role not in ("revision", "reasoner", "planner") or role not in ROLE_PROMPTS:
            raise ValueError(f"Unknown role: {role}")
        if not isinstance(context, dict):
            context = {}
        role_rule = self._role_rule(role, context)
        prompt = ROLE_PROMPTS[role] + "\n" + role_rule
        history, best_history = _history_evidence(context)
        recipe = context.get("recipe") if isinstance(context.get("recipe"), dict) else {}
        diagnosis = context.get("diagnosis")
        if isinstance(diagnosis, str):
            diagnosis = diagnosis[:2000]
        else:
            diagnosis = None
        evidence = {
            "tags": metrics(normalize(context.get("tags") or {})),
            "target_tags": metrics(normalize(context.get("target_tags") or {})),
            "history": history,
            "best_history": best_history,
            "best_id": context.get("best_id"),
            "active_id": context.get("active_id"),
            "valid": context.get("valid"),
            "diagnosis": diagnosis,
            "recipe": bounded_recipe(recipe, self.allowed_devices),
            "hard_gates": _safe_snapshot(context.get("hard_gates")),
            "soft_gates": _safe_snapshot(context.get("soft_gates")),
            "optimization": _safe_snapshot(context.get("optimization")),
            "diagnostics": _safe_snapshot(context.get("diagnostics")),
            "capabilities": _safe_snapshot(context.get("capabilities")),
        }
        attempts = 2 if role == "planner" else 1
        retry_reason = None
        payload = None
        decision = None
        model_usage = None
        for attempt in range(attempts):
            attempt_prompt = prompt
            attempt_evidence = evidence
            if attempt:
                attempt_prompt = prompt + (
                    "\nStrict schema retry: the previous planner output was rejected ("
                    + str(retry_reason)
                    + "). Return only one strict JSON object matching the Planner schema exactly, with no extra keys, no prose, and no raw output."
                )
                attempt_evidence = dict(evidence)
                attempt_evidence["schema_retry"] = dict(attempt=1, reason=retry_reason)
            command = [
                "claude",
                "-p",
                "--model",
                "deepseek-flash",
                "--tools",
                "",
                "--no-session-persistence",
                "--output-format",
                "json",
                "--system-prompt",
                attempt_prompt,
            ]
            try:
                completed = subprocess.run(
                    command,
                    input=json.dumps(attempt_evidence),
                    text=True,
                    capture_output=True,
                    timeout=180,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise _decision_error(
                    "Claude invocation failed", "claude_invocation_failed"
                ) from error
            if completed.returncode != 0:
                raise _decision_error(
                    f"Claude failed with exit code {completed.returncode}", "claude_failed"
                )
            try:
                try:
                    payload = json.loads(completed.stdout)
                except json.JSONDecodeError as error:
                    raise _decision_error(
                        "Invalid Claude JSON output", "claude_json_invalid"
                    ) from error
                if not isinstance(payload, dict):
                    raise _decision_error("Invalid Claude output", "claude_output_invalid")
                model_usage = payload.get("modelUsage")
                if (
                    payload.get("is_error") is not False
                    or not isinstance(model_usage, dict)
                    or "deepseek-flash" not in model_usage
                ):
                    raise _decision_error(
                        "Claude output failed validation", "claude_output_invalid"
                    )
                try:
                    decision = _parse_json_object(payload.get("result"))
                except Exception as error:
                    raise _decision_error(
                        "Invalid decision JSON", "decision_json_invalid"
                    ) from error
                if not isinstance(decision, dict):
                    raise _decision_error("Decision must be an object", "decision_not_object")
                if role == "revision":
                    try:
                        _validate_revision(decision)
                    except ValueError as error:
                        raise _decision_error(
                            "Invalid revision decision", "revision_schema_invalid"
                        ) from error
                elif role == "reasoner":
                    try:
                        _validate_reasoner(decision)
                    except ValueError as error:
                        raise _decision_error(
                            "Invalid diagnosis", "reasoner_schema_invalid"
                        ) from error
                else:
                    decision = _validate_planner(decision, self.allowed_devices)
            except ValueError as error:
                if role == "planner" and attempt == 0:
                    retry_reason = _safe_failure_reason(error)
                    _record_decision_retry(self.trace, role, retry_reason)
                    continue
                raise
            break
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        self.trace.append(
            {
                "role": role,
                "model": "deepseek-flash",
                "decision": decision,
                "usage": usage,
                "model_usage": model_usage,
            }
        )
        return decision
