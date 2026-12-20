"""Deterministic acceptance gates and optimization scores.

These checks are executed after basic WAV validity and transcript agreement and
cannot be overridden by an LLM revision decision.  Missing target or candidate
labels fail closed.
"""

from __future__ import annotations

import math

DURATION_RATIO_LOWER = 0.85
DURATION_RATIO_UPPER = 1.15
TARGET_DURATION_RATIO = 1.0
VALID_GENDERS = frozenset({"male", "female"})
PAUSE_EDGE_TOLERANCE_SEC = 0.50
PAUSE_INTERNAL_TOTAL_TOLERANCE_SEC = 0.75
PAUSE_INTERNAL_MAX_TOLERANCE_SEC = 0.75
PAUSE_FIELDS = (
    "leading_silence_sec",
    "trailing_silence_sec",
    "internal_silence_sec",
    "max_internal_pause_sec",
)
PAUSE_FAILURE_NAMES = {
    "leading_silence_sec": "leading_silence_mismatch",
    "trailing_silence_sec": "trailing_silence_mismatch",
    "internal_silence_sec": "internal_silence_mismatch",
    "max_internal_pause_sec": "max_internal_pause_mismatch",
}
_EPSILON = 1e-9


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _normalize_gender(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if value in VALID_GENDERS else None


def speaker_requirement(normalized_tags):
    """Extract speaker_count and per-speaker gender composition.

    A requirement is complete only when ``speaker_count`` is present and the
    profile list contains exactly one known gender per speaker.
    """

    tags = normalized_tags if isinstance(normalized_tags, dict) else {}
    raw_count = _finite_number(tags.get("speaker_count"))
    speaker_count = None
    if raw_count is not None and raw_count >= 0 and abs(raw_count - round(raw_count)) < 1e-9:
        speaker_count = int(round(raw_count))

    profiles = tags.get("profiles")
    gender_list = []
    missing_profiles = not isinstance(profiles, list) or not profiles
    invalid_gender = False
    unknown_gender = False
    if isinstance(profiles, list):
        for profile in profiles:
            if not isinstance(profile, dict):
                invalid_gender = True
                gender_list.append(None)
                continue
            raw_gender = profile.get("gender")
            gender = _normalize_gender(raw_gender)
            if gender is None:
                if raw_gender is None:
                    unknown_gender = True
                else:
                    invalid_gender = True
                gender_list.append(None)
            else:
                gender_list.append(gender)

    count_profiles_match = (
        speaker_count is not None
        and isinstance(profiles, list)
        and len(profiles) == speaker_count
    )
    missing = []
    if speaker_count is None:
        missing.append("speaker_count")
    if missing_profiles:
        missing.append("gender_composition")
    elif any(item is None for item in gender_list):
        if unknown_gender:
            missing.append("gender_missing")
        if invalid_gender:
            missing.append("gender_invalid")
    if speaker_count is not None and isinstance(profiles, list) and len(profiles) != speaker_count:
        missing.append("profile_count_mismatch")

    return {
        "speaker_count": speaker_count,
        "genders": gender_list if isinstance(profiles, list) else None,
        "complete": not missing,
        "missing": sorted(set(missing)),
        "count_profiles_match": count_profiles_match,
        "profiles_present": isinstance(profiles, list) and bool(profiles),
        "unknown_gender": unknown_gender,
        "invalid_gender": invalid_gender,
    }


def _speaker_count_check(target_req, candidate_req):
    target_count = target_req["speaker_count"]
    candidate_count = candidate_req["speaker_count"]
    failures = []
    if target_count is None:
        failures.append("target_missing_speaker_count")
    if candidate_count is None:
        failures.append("missing_speaker_count")
    passed = target_count is not None and candidate_count is not None and target_count == candidate_count
    if target_count is not None and candidate_count is not None and target_count != candidate_count:
        failures.append("speaker_count_mismatch")
    return {
        "target": target_count,
        "candidate": candidate_count,
        "passed": passed,
        "failures": failures,
    }


def _gender_check(target_req, candidate_req):
    target_genders = target_req["genders"]
    candidate_genders = candidate_req["genders"]
    failures = []
    target_complete = target_req["complete"] and "gender_missing" not in target_req["missing"] and "gender_invalid" not in target_req["missing"] and "gender_composition" not in target_req["missing"] and "profile_count_mismatch" not in target_req["missing"]
    candidate_complete = candidate_req["complete"] and "gender_missing" not in candidate_req["missing"] and "gender_invalid" not in candidate_req["missing"] and "gender_composition" not in candidate_req["missing"] and "profile_count_mismatch" not in candidate_req["missing"]
    if not target_complete:
        if "gender_composition" in target_req["missing"]:
            failures.append("target_missing_gender_composition")
        if "gender_missing" in target_req["missing"]:
            failures.append("target_missing_gender")
        if "gender_invalid" in target_req["missing"]:
            failures.append("target_invalid_gender")
        if "profile_count_mismatch" in target_req["missing"]:
            failures.append("target_profile_count_mismatch")
    if not candidate_complete:
        if "gender_composition" in candidate_req["missing"]:
            failures.append("missing_gender_composition")
        if "gender_missing" in candidate_req["missing"]:
            failures.append("missing_gender")
        if "gender_invalid" in candidate_req["missing"]:
            failures.append("invalid_gender")
        if "profile_count_mismatch" in candidate_req["missing"]:
            failures.append("profile_count_mismatch")
    target_sorted = sorted(target_genders) if target_genders and all(target_genders) else None
    candidate_sorted = sorted(candidate_genders) if candidate_genders and all(candidate_genders) else None
    passed = bool(target_complete and candidate_complete and target_sorted == candidate_sorted)
    if target_complete and candidate_complete and target_sorted != candidate_sorted:
        failures.append("gender_composition_mismatch")
    return {
        "target": target_sorted,
        "candidate": candidate_sorted,
        "target_raw": target_genders,
        "candidate_raw": candidate_genders,
        "passed": passed,
        "failures": failures,
    }


def duration_ratio_score(ratio):
    value = _finite_number(ratio)
    if value is None or value <= 0:
        return None
    return max(0.0, TARGET_DURATION_RATIO - abs(value - TARGET_DURATION_RATIO))


def _duration_check(original_duration_sec, candidate_duration_sec):
    original = _finite_number(original_duration_sec)
    candidate = _finite_number(candidate_duration_sec)
    failures = []
    if original is None or original <= 0:
        failures.append("missing_original_duration")
        original = None
    if candidate is None or candidate <= 0:
        failures.append("missing_candidate_duration")
        candidate = None
    ratio = None
    passed = False
    if original is not None and candidate is not None:
        ratio = candidate / original
        passed = (
            ratio + _EPSILON >= DURATION_RATIO_LOWER
            and ratio - _EPSILON <= DURATION_RATIO_UPPER
        )
        if not passed:
            failures.append("duration_ratio_out_of_range")
    return {
        "original_sec": original,
        "candidate_sec": candidate,
        "ratio": ratio,
        "target_ratio": TARGET_DURATION_RATIO,
        "lower": DURATION_RATIO_LOWER,
        "upper": DURATION_RATIO_UPPER,
        "passed": passed,
        "failures": failures,
    }


def evaluate_pause_gate(target_normalized, candidate_normalized):
    """Evaluate a non-hard pause diagnostic derived from silence_segments.

    This is intentionally separate from :func:`evaluate_hard_gates`: a pause
    mismatch never invalidates an otherwise hard-gate-passing candidate.  It
    gives the Reasoner/Revision/Planner explicit leading/trailing/internal
    silence differences so duration is not matched by trailing padding alone.
    Missing labels leave the soft gate unevaluated instead of blocking.
    """

    target = target_normalized if isinstance(target_normalized, dict) else {}
    candidate = candidate_normalized if isinstance(candidate_normalized, dict) else {}
    tolerances = {
        "leading_silence_sec": PAUSE_EDGE_TOLERANCE_SEC,
        "trailing_silence_sec": PAUSE_EDGE_TOLERANCE_SEC,
        "internal_silence_sec": PAUSE_INTERNAL_TOTAL_TOLERANCE_SEC,
        "max_internal_pause_sec": PAUSE_INTERNAL_MAX_TOLERANCE_SEC,
    }
    target_values = {}
    candidate_values = {}
    missing = []
    for field in PAUSE_FIELDS:
        target_value = _finite_number(target.get(field))
        candidate_value = _finite_number(candidate.get(field))
        target_values[field] = target_value
        candidate_values[field] = candidate_value
        if target_value is None:
            missing.append("target_" + field)
        if candidate_value is None:
            missing.append("candidate_" + field)
    if missing:
        return {
            "evaluated": False,
            "soft": True,
            "hard_gate": False,
            "passed": None,
            "failures": [],
            "missing": missing,
            "tolerances": tolerances,
            "target": target_values,
            "candidate": candidate_values,
            "deltas": {field: None for field in PAUSE_FIELDS},
        }
    deltas = {
        field: candidate_values[field] - target_values[field]
        for field in PAUSE_FIELDS
    }
    failures = []
    for field in PAUSE_FIELDS:
        if abs(deltas[field]) > tolerances[field] + _EPSILON:
            failures.append(PAUSE_FAILURE_NAMES[field])
    return {
        "evaluated": True,
        "soft": True,
        "hard_gate": False,
        "passed": not failures,
        "failures": failures,
        "missing": [],
        "tolerances": tolerances,
        "target": target_values,
        "candidate": candidate_values,
        "deltas": deltas,
    }


def evaluate_hard_gates(
    target_normalized,
    candidate_normalized,
    *,
    original_duration_sec,
    candidate_duration_sec,
):
    """Evaluate speaker_count, per-speaker gender composition and duration ratio."""

    target_req = speaker_requirement(target_normalized)
    candidate_req = speaker_requirement(candidate_normalized)
    speaker_count = _speaker_count_check(target_req, candidate_req)
    gender_composition = _gender_check(target_req, candidate_req)
    duration = _duration_check(original_duration_sec, candidate_duration_sec)

    failures = []
    for part in (speaker_count, gender_composition, duration):
        for failure in part["failures"]:
            if failure not in failures:
                failures.append(failure)

    return {
        "evaluated": True,
        "passed": not failures,
        "failures": failures,
        "speaker_count": speaker_count,
        "gender_composition": gender_composition,
        "duration_ratio": duration,
        "target_requirement": target_req,
        "candidate_requirement": candidate_req,
    }


def _speaker_composition_matches(target_req, candidate_req):
    if not target_req["complete"] or not candidate_req["complete"]:
        return False
    return (
        target_req["speaker_count"] == candidate_req["speaker_count"]
        and sorted(target_req["genders"]) == sorted(candidate_req["genders"])
    )


def _speaker_brief(req):
    return {
        "speaker_count": req["speaker_count"],
        "genders": sorted(req["genders"]) if req["genders"] and all(req["genders"]) else req["genders"],
        "complete": req["complete"],
        "missing": req["missing"],
    }


def diagnose_speaker_source(target_normalized, dry_normalized, mix_normalized):
    """Attribute a speaker mismatch to TTS dry audio or the mixed background."""

    target_req = speaker_requirement(target_normalized)
    dry_req = speaker_requirement(dry_normalized)
    mix_req = speaker_requirement(mix_normalized)

    if not target_req["complete"]:
        source = "unknown"
        reason = "target_speaker_labels_missing"
    elif not dry_req["complete"]:
        source = "unknown"
        reason = "dry_speaker_labels_missing"
    elif not mix_req["complete"]:
        source = "unknown"
        reason = "mix_speaker_labels_missing"
    else:
        dry_ok = _speaker_composition_matches(target_req, dry_req)
        mix_ok = _speaker_composition_matches(target_req, mix_req)
        if dry_ok and mix_ok:
            source = "none"
            reason = "dry_and_mix_match_target"
        elif dry_ok and not mix_ok:
            source = "background"
            reason = "dry_matches_target_but_mix_changes_speakers"
        elif not dry_ok and mix_ok:
            source = "tts"
            reason = "dry_mismatches_target_but_mix_matches"
        else:
            dry_composition = (dry_req["speaker_count"], sorted(dry_req["genders"]))
            mix_composition = (mix_req["speaker_count"], sorted(mix_req["genders"]))
            if dry_composition == mix_composition:
                source = "tts"
                reason = "dry_and_mix_share_same_speaker_mismatch_as_tts"
            else:
                source = "tts+background"
                reason = "dry_mismatches_target_and_mix_adds_further_speaker_difference"

    return {
        "source": source,
        "reason": reason,
        "target": _speaker_brief(target_req),
        "dry": _speaker_brief(dry_req),
        "mix": _speaker_brief(mix_req),
    }


def dry_speaker_precheck(target_normalized, dry_normalized):
    """Check that dry TTS audio already has the target speaker composition.

    This runs before RIR convolution, background mixing and device processing so
    candidates whose dry dialogue cannot meet the speaker hard gates do not
    spend chain work.  When target speaker labels are incomplete the precheck
    is not enforced; final hard gates still fail closed.
    """

    target_req = speaker_requirement(target_normalized)
    dry_req = speaker_requirement(dry_normalized)
    if not target_req["complete"]:
        return {
            "enforced": False,
            "passed": True,
            "failures": [],
            "target": _speaker_brief(target_req),
            "dry": _speaker_brief(dry_req),
        }
    failures = []
    if dry_req["speaker_count"] is None:
        failures.append("dry_missing_speaker_count")
    elif dry_req["speaker_count"] != target_req["speaker_count"]:
        failures.append("dry_speaker_count_mismatch")
    if "gender_composition" in dry_req["missing"]:
        failures.append("dry_missing_gender_composition")
    if "gender_missing" in dry_req["missing"]:
        failures.append("dry_missing_gender")
    if "gender_invalid" in dry_req["missing"]:
        failures.append("dry_invalid_gender")
    if "profile_count_mismatch" in dry_req["missing"]:
        failures.append("dry_profile_count_mismatch")
    if (
        dry_req["complete"]
        and dry_req["speaker_count"] == target_req["speaker_count"]
        and sorted(dry_req["genders"]) != sorted(target_req["genders"])
    ):
        failures.append("dry_gender_composition_mismatch")
    passed = not failures
    return {
        "enforced": True,
        "passed": passed,
        "failures": failures,
        "target": _speaker_brief(target_req),
        "dry": _speaker_brief(dry_req),
    }
