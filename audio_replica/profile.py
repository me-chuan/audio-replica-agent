NUMERIC_FIELDS = (
    "dnsmos_sig", "dnsmos_bak", "dnsmos_ovrl", "dnsmos_p808", "snr_db",
    "duration_sec", "nonspeech_ratio", "rt60_sec", "c50_db", "speaker_count",
    "overlap_ratio", "speech_rate_wpm", "word_count", "filler", "filler_ratio",
    "punctuation_count", "silence_ratio",
    "leading_silence_sec", "trailing_silence_sec", "internal_silence_sec",
    "max_internal_pause_sec", "internal_pause_count",
)

LABEL_FIELDS = (
    "gender", "pitch", "speaker_volume", "speech_rate_band", "multi_speaker",
    "repetition", "music_present", "external_noise_type", "noise_composition",
    "speech_music_events",
)

PROFILE_LABEL_FIELDS = ("gender", "pitch", "speaker_volume", "speech_rate_band")
DISTRIBUTION_IGNORED = (
    "asr_transcript",
    "silence_segments",
    "leading_silence_sec",
    "trailing_silence_sec",
    "internal_silence_sec",
    "max_internal_pause_sec",
    "internal_pause_count",
)


def _labels(value):
    if value is None:
        return None
    if isinstance(value, dict):
        return sorted(key for key, labels in value.items() if labels)
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return sorted(set(value))
    return [value]


def _label(value):
    if value is None:
        return None
    if isinstance(value, dict):
        for key in ("value", "label", "band"):
            if key in value and value[key] is not None:
                return _label(value[key])
        return sorted(key for key, present in value.items() if present)
    if isinstance(value, (list, tuple, set)):
        items = []
        for item in value:
            normalized = _label(item)
            if isinstance(normalized, list):
                items.extend(normalized)
            elif normalized is not None:
                items.append(normalized)
        return sorted(set(items), key=str)
    return value


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, dict):
        for key in ("value", "mean", "estimate"):
            if key in value:
                return _number(value[key])
    return None


def _get(tags, group, key, *aliases):
    names = (key,) + aliases
    nested = tags.get(group)
    if isinstance(nested, dict):
        for name in names:
            if name in nested:
                return nested[name]
    for name in names:
        if name in tags:
            return tags[name]
    return None


def _transcript(value):
    if isinstance(value, dict):
        for key in ("text", "transcript", "asr_transcript", "value"):
            if key in value:
                return _transcript(value[key])
    return value


def _normalize_profile(source):
    rate = source.get("speech_rate")
    rate_map = rate if isinstance(rate, dict) else {}
    wpm = _number(rate_map.get("value"))
    if wpm is None and rate is not None and not isinstance(rate, dict):
        wpm = _number(rate)
    if wpm is None:
        wpm = _number(source.get("speech_rate_wpm"))
    if wpm is not None and rate_map.get("unit") in (
        "word_per_sec", "words_per_sec", "words_per_second"
    ):
        wpm = wpm * 60
    band = _label(rate_map.get("band")) if "band" in rate_map else None
    if band is None:
        band = _label(source.get("speech_rate_band"))
    return {
        "speaker_id": _label(source.get("speaker_id")),
        "gender": _label(source.get("gender")),
        "pitch": _label(source.get("pitch")),
        "speaker_volume": _label(source.get("speaker_volume")),
        "speech_rate_band": band,
        "speech_rate_wpm": wpm,
    }


_SILENCE_DERIVED_FIELDS = (
    "leading_silence_sec",
    "trailing_silence_sec",
    "internal_silence_sec",
    "max_internal_pause_sec",
    "internal_pause_count",
)
_SILENCE_EDGE_EPSILON = 0.05


def _silence_features(segments, duration):
    """Derive edge and internal pause timing from SURE silence_segments.

    SURE VAD returns a list of ``{"start_sec", "end_sec"}`` intervals.  The
    planner should not have to compare raw interval lists, so normalize them
    into leading/trailing silence, total internal silence, the longest internal
    pause and the number of internal pauses.  Missing or malformed inputs stay
    ``None`` (never fabricated as zero) so callers can fail open/closed
    explicitly.
    """

    result = {field: None for field in _SILENCE_DERIVED_FIELDS}
    if not isinstance(segments, list):
        return result
    duration = _number(duration)
    if duration is None or duration <= 0:
        return result
    intervals = []
    for segment in segments:
        if not isinstance(segment, dict):
            return result
        start = _number(segment.get("start_sec", segment.get("start")))
        end = _number(segment.get("end_sec", segment.get("end")))
        if start is None or end is None or end < start:
            return result
        start = max(0.0, min(float(duration), float(start)))
        end = max(0.0, min(float(duration), float(end)))
        if end > start:
            intervals.append((start, end))
    intervals.sort()
    merged = []
    for start, end in intervals:
        if merged and start <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    if not merged:
        return {
            "leading_silence_sec": 0.0,
            "trailing_silence_sec": 0.0,
            "internal_silence_sec": 0.0,
            "max_internal_pause_sec": 0.0,
            "internal_pause_count": 0,
        }
    leading = 0.0
    trailing = 0.0
    internal = []
    first_index = 0
    last_index = len(merged) - 1
    for index, (start, end) in enumerate(merged):
        is_leading = index == first_index and start <= _SILENCE_EDGE_EPSILON
        is_trailing = index == last_index and end >= float(duration) - _SILENCE_EDGE_EPSILON
        if is_leading and is_trailing:
            leading = max(leading, end)
            trailing = max(trailing, float(duration) - start)
        elif is_leading:
            leading = max(leading, end)
        elif is_trailing:
            trailing = max(trailing, float(duration) - start)
        else:
            internal.append((start, end))
    internal_total = sum(end - start for start, end in internal)
    return {
        "leading_silence_sec": round(leading, 6),
        "trailing_silence_sec": round(trailing, 6),
        "internal_silence_sec": round(internal_total, 6),
        "max_internal_pause_sec": round(
            max((end - start for start, end in internal), default=0.0), 6
        ),
        "internal_pause_count": len(internal),
    }


def normalize(tags):
    if not isinstance(tags, dict):
        tags = {}
    wrapped = tags.get("tags")
    if isinstance(wrapped, dict):
        tags = wrapped
    raw_profiles = _get(tags, "speaker", "profiles")
    if isinstance(raw_profiles, dict):
        if any(key in raw_profiles for key in PROFILE_LABEL_FIELDS):
            raw_profiles = [raw_profiles]
        else:
            raw_profiles = [
                dict(value, speaker_id=value.get("speaker_id", key))
                for key, value in raw_profiles.items() if isinstance(value, dict)
            ]
    if isinstance(raw_profiles, list):
        profiles = [
            _normalize_profile(item) for item in raw_profiles if isinstance(item, dict)
        ]
    elif raw_profiles is None:
        profiles = None
    else:
        profiles = []
    primary = profiles[0] if profiles else {}
    gender = primary.get("gender")
    if gender is None:
        gender = _label(_get(tags, "speaker", "gender"))
    pitch = primary.get("pitch")
    if pitch is None:
        pitch = _label(_get(tags, "speaker", "pitch"))
    speaker_volume = primary.get("speaker_volume")
    if speaker_volume is None:
        speaker_volume = _label(_get(tags, "speaker", "speaker_volume"))
    speech_rate_wpm = primary.get("speech_rate_wpm")
    if speech_rate_wpm is None:
        speech_rate_wpm = _number(_get(tags, "speaker", "speech_rate_wpm"))
    speech_rate_band = primary.get("speech_rate_band")
    if speech_rate_band is None:
        speech_rate_band = _label(_get(tags, "speaker", "speech_rate_band"))
    punctuation = _get(tags, "language_content", "punctuation")
    if isinstance(punctuation, dict):
        punctuation_count = _number(
            punctuation.get("punctuation_count", punctuation.get("count"))
        )
    else:
        punctuation_count = _number(punctuation)
    if punctuation_count is None:
        punctuation_count = _number(
            _get(tags, "language_content", "punctuation_count")
        )
    repetition = _get(tags, "language_content", "repetition")
    if isinstance(repetition, dict) and "has_repetition" in repetition:
        repetition = _label(repetition["has_repetition"])
    else:
        repetition = _label(repetition)
    filler = _number(_get(tags, "language_content", "filler"))
    word_count = _number(_get(tags, "language_content", "word_count"))
    filler_ratio = _number(_get(tags, "deterministic_derived", "filler_ratio"))
    if filler_ratio is None:
        filler_ratio = _number(_get(tags, "language_content", "filler_ratio"))
    if filler_ratio is None and filler is not None and word_count not in (None, 0):
        filler_ratio = filler / word_count
    silence_segments = _get(tags, "sound_field_scene", "silence_segments")
    if silence_segments is None:
        silence_segments = _get(tags, "basic_acoustic", "silence_segments")
    silence_ratio = _number(_get(tags, "sound_field_scene", "silence_ratio"))
    if silence_ratio is None:
        silence_ratio = _number(_get(tags, "basic_acoustic", "silence_ratio"))
    duration_sec = _number(_get(tags, "basic_acoustic", "duration_sec"))
    silence_features = _silence_features(silence_segments, duration_sec)
    for field in _SILENCE_DERIVED_FIELDS:
        if silence_features[field] is None:
            existing = _number(_get(tags, "", field))
            if existing is not None:
                if field == "internal_pause_count":
                    silence_features[field] = int(round(existing))
                else:
                    silence_features[field] = float(existing)
    speaker_transcript = _transcript(_get(tags, "speaker", "asr_transcript"))
    language_transcript = _transcript(
        _get(tags, "language_content", "asr_transcript", "transcript", "text")
    )
    asr_transcript = (
        speaker_transcript if speaker_transcript is not None else language_transcript
    )
    return {
        "dnsmos_sig": _number(_get(tags, "audio_quality", "dnsmos_sig")),
        "dnsmos_bak": _number(_get(tags, "audio_quality", "dnsmos_bak")),
        "dnsmos_ovrl": _number(_get(tags, "audio_quality", "dnsmos_ovrl")),
        "dnsmos_p808": _number(_get(tags, "audio_quality", "dnsmos_p808")),
        "snr_db": _number(_get(tags, "audio_quality", "snr_db")),
        "duration_sec": duration_sec,
        "nonspeech_ratio": _number(
            _get(tags, "basic_acoustic", "nonspeech_ratio")
        ),
        "rt60_sec": _number(_get(tags, "room_acoustic", "rt60_sec")),
        "c50_db": _number(_get(tags, "room_acoustic", "c50_db")),
        "speaker_count": _number(_get(tags, "speaker", "speaker_count")),
        "multi_speaker": _label(_get(tags, "speaker", "multi_speaker")),
        "overlap_ratio": _number(_get(tags, "speaker", "overlap_ratio")),
        "gender": gender,
        "pitch": pitch,
        "speaker_volume": speaker_volume,
        "speech_rate_band": speech_rate_band,
        "speech_rate_wpm": speech_rate_wpm,
        "asr_transcript": asr_transcript,
        "word_count": word_count,
        "filler": filler,
        "filler_ratio": filler_ratio,
        "repetition": repetition,
        "punctuation_count": punctuation_count,
        "external_noise_type": _labels(
            _get(tags, "sound_field_scene", "external_noise_type")
        ),
        "noise_composition": _labels(
            _get(tags, "sound_field_scene", "noise_composition")
        ),
        "speech_music_events": _labels(
            _get(tags, "sound_field_scene", "speech_music_events")
        ),
        "music_present": _label(
            _get(tags, "sound_field_scene", "music_present")
        ),
        "silence_segments": silence_segments,
        "silence_ratio": silence_ratio,
        **silence_features,
        "profiles": profiles,
    }


def _label_set(value):
    if isinstance(value, list):
        return {
            item if isinstance(item, (str, int, float, bool)) else repr(item)
            for item in value
        }
    return {value if isinstance(value, (str, int, float, bool)) else repr(value)}


def _label_agreement(target, candidate):
    if target is None or candidate is None:
        return None
    target_set = _label_set(target)
    candidate_set = _label_set(candidate)
    if not target_set and not candidate_set:
        return 1.0
    union = target_set | candidate_set
    return 2.0 * len(target_set & candidate_set) / len(union) - 1.0


def _profile_score(target, candidate):
    weights = (
        ("pitch", 2.0),
        ("speaker_volume", 1.5),
        ("speech_rate_band", 1.5),
    )
    score = 0.0
    gender_agreement = _label_agreement(target.get("gender"), candidate.get("gender"))
    if gender_agreement is not None:
        if gender_agreement > 0:
            score += 3.0 * gender_agreement
        else:
            score += 3.0 * gender_agreement - 4.0
    for field, weight in weights:
        agreement = _label_agreement(target.get(field), candidate.get(field))
        if agreement is not None:
            score += weight * agreement
    target_wpm = target.get("speech_rate_wpm")
    candidate_wpm = candidate.get("speech_rate_wpm")
    if target_wpm is not None and candidate_wpm is not None:
        scale = max(abs(target_wpm), 60.0)
        score += max(0.0, 1.0 - abs(candidate_wpm - target_wpm) / scale)
    return score


def _ranking_profiles(normalized):
    profiles = normalized.get("profiles")
    if isinstance(profiles, list) and profiles:
        return profiles
    fallback = {
        "gender": normalized.get("gender"),
        "pitch": normalized.get("pitch"),
        "speaker_volume": normalized.get("speaker_volume"),
        "speech_rate_band": normalized.get("speech_rate_band"),
        "speech_rate_wpm": normalized.get("speech_rate_wpm"),
    }
    if any(value is not None for value in fallback.values()):
        return [fallback]
    return []


def _match_profiles(target_profiles, candidate_profiles):
    if not target_profiles:
        return 0.0
    if not candidate_profiles:
        return 0.0
    if len(candidate_profiles) == 1 and len(target_profiles) > 1:
        candidate_profile = candidate_profiles[0]
        return max(
            _profile_score(target_profile, candidate_profile)
            for target_profile in target_profiles
        )
    remaining = list(candidate_profiles)
    total = 0.0
    for target_profile in target_profiles:
        if not remaining:
            break
        best_position = 0
        best_score = None
        for position, candidate_profile in enumerate(remaining):
            score = _profile_score(target_profile, candidate_profile)
            if best_score is None or score > best_score:
                best_score = score
                best_position = position
        remaining.pop(best_position)
        total += best_score or 0.0
    return total / len(target_profiles)


def _id_key(identifier, index):
    if isinstance(identifier, (int, float)) and not isinstance(identifier, bool):
        return (0, identifier, "", index)
    if identifier is None:
        return (2, 0.0, "", index)
    return (1, 0.0, str(identifier), index)


def rank_voices(tags, pool):
    target_profiles = _ranking_profiles(normalize(tags))
    ranked = []
    for index, entry in enumerate(pool):
        if not isinstance(entry, dict):
            continue
        candidate_profiles = _ranking_profiles(normalize(entry.get("tags") or {}))
        score = _match_profiles(target_profiles, candidate_profiles)
        ranked.append(((-score, _id_key(entry.get("id"), index)), entry))
    ranked.sort(key=lambda pair: pair[0])
    return [entry for _, entry in ranked]


def _numeric_detail(target, candidate):
    if target is None or candidate is None:
        return {
            "target": target, "candidate": candidate, "delta": None,
            "match": None, "status": "missing",
        }
    delta = candidate - target
    return {
        "target": target, "candidate": candidate, "delta": delta,
        "match": delta == 0, "status": "comparable",
    }


def _label_detail(target, candidate):
    if target is None or candidate is None:
        return {
            "target": target, "candidate": candidate, "delta": None,
            "match": None, "status": "missing",
        }
    target_set = _label_set(target)
    candidate_set = _label_set(candidate)
    union = target_set | candidate_set
    overlap = 1.0 if not union else len(target_set & candidate_set) / len(union)
    return {
        "target": target, "candidate": candidate, "delta": overlap - 1.0,
        "match": target_set == candidate_set, "overlap": overlap,
        "status": "comparable",
    }


def _text_detail(target, candidate):
    if target is None or candidate is None:
        return {
            "target": target, "candidate": candidate, "delta": None,
            "match": None, "status": "missing",
        }
    return {
        "target": target, "candidate": candidate, "delta": None,
        "match": target == candidate, "status": "comparable",
    }


def _segments_total(segments):
    if not isinstance(segments, list):
        return None
    total = 0.0
    for segment in segments:
        if not isinstance(segment, dict):
            return None
        start = segment.get("start_sec", segment.get("start"))
        end = segment.get("end_sec", segment.get("end"))
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            return None
        total += end - start
    return total


def _silence_detail(target, candidate):
    detail = _text_detail(target, candidate)
    target_total = _segments_total(target)
    candidate_total = _segments_total(candidate)
    if target_total is not None and candidate_total is not None:
        detail["delta"] = candidate_total - target_total
    return detail


def _pair_profiles(target_profiles, candidate_profiles):
    remaining = list(candidate_profiles)
    pairs = []
    for target_profile in target_profiles:
        if not remaining:
            break
        target_id = target_profile.get("speaker_id")
        best_position = 0
        best_score = None
        for position, candidate_profile in enumerate(remaining):
            if target_id is not None and target_id == candidate_profile.get("speaker_id"):
                score = 1000000.0
            else:
                score = _profile_score(target_profile, candidate_profile)
            if best_score is None or score > best_score:
                best_score = score
                best_position = position
        pairs.append((target_profile, remaining.pop(best_position)))
    return pairs


def _profile_signature(profile):
    return [
        tuple(value) if isinstance(value, list) else value
        for value in (profile.get(field) for field in PROFILE_LABEL_FIELDS)
    ]


def _profiles_detail(target, candidate, mode):
    if target is None or candidate is None:
        return {
            "target": target, "candidate": candidate, "delta": None,
            "match": None, "status": "missing",
        }
    target_list = target if isinstance(target, list) else []
    candidate_list = candidate if isinstance(candidate, list) else []
    delta = len(candidate_list) - len(target_list)
    if mode == "distribution":
        target_signatures = sorted(
            (_profile_signature(item) for item in target_list), key=repr
        )
        candidate_signatures = sorted(
            (_profile_signature(item) for item in candidate_list), key=repr
        )
        match = target_signatures == candidate_signatures
        return {
            "target": target_signatures, "candidate": candidate_signatures,
            "delta": delta, "match": match, "status": "comparable",
        }
    pairs = []
    matches = []
    for target_profile, candidate_profile in _pair_profiles(
        target_list, candidate_list
    ):
        pair_fields = {}
        for field in PROFILE_LABEL_FIELDS:
            detail = _label_detail(target_profile.get(field), candidate_profile.get(field))
            pair_fields[field] = detail
            if detail["match"] is not None:
                matches.append(detail["match"])
        detail = _numeric_detail(
            target_profile.get("speech_rate_wpm"),
            candidate_profile.get("speech_rate_wpm"),
        )
        pair_fields["speech_rate_wpm"] = detail
        if detail["match"] is not None:
            matches.append(detail["match"])
        pairs.append({
            "target_speaker_id": target_profile.get("speaker_id"),
            "candidate_speaker_id": candidate_profile.get("speaker_id"),
            "fields": pair_fields,
        })
    if len(target_list) != len(candidate_list):
        match = False
    elif matches:
        match = all(matches)
    else:
        match = None
    return {
        "target": target, "candidate": candidate, "delta": delta,
        "match": match, "pairs": pairs, "status": "comparable",
    }


def compare(target_tags, candidate_tags, mode):
    if mode not in ("instance", "distribution"):
        raise ValueError("mode must be instance or distribution")
    target = normalize(target_tags)
    candidate = normalize(candidate_tags)
    ignored = DISTRIBUTION_IGNORED if mode == "distribution" else ()
    fields = {}
    direct = {}
    for field in NUMERIC_FIELDS:
        if field in ignored:
            continue
        detail = _numeric_detail(target.get(field), candidate.get(field))
        fields[field] = detail
        direct[field] = detail["delta"]
    for field in LABEL_FIELDS:
        detail = _label_detail(target.get(field), candidate.get(field))
        fields[field] = detail
        direct[field] = detail["match"]
    if "asr_transcript" not in ignored:
        detail = _text_detail(target.get("asr_transcript"), candidate.get("asr_transcript"))
        fields["asr_transcript"] = detail
        direct["asr_transcript"] = detail["match"]
    if "silence_segments" not in ignored:
        detail = _silence_detail(
            target.get("silence_segments"), candidate.get("silence_segments")
        )
        fields["silence_segments"] = detail
        direct["silence_segments"] = detail["match"]
    profile_detail = _profiles_detail(
        target.get("profiles"), candidate.get("profiles"), mode
    )
    fields["profiles"] = profile_detail
    direct["profiles"] = profile_detail["match"]
    known_matches = [
        detail["match"] for detail in fields.values() if detail["match"] is not None
    ]
    equal = all(known_matches) if known_matches else None
    result = {
        "mode": mode,
        "fields": fields,
        "deltas": dict(direct),
        "equal": equal,
    }
    result.update(direct)
    if ignored:
        result["ignored"] = list(ignored)
    return result
