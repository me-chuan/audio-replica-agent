"""Deterministic background material selection and singing policy.

The policy is intentionally independent from the LLM: a singing background is
allowed only when the target SURE labels explicitly contain ``singing``.  All
other targets may use pure music or ambient/environmental material only.
Speech backgrounds are never chosen.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

BACKGROUND_CATEGORIES = (
    "animal",
    "channel_environment",
    "formless",
    "mechanical",
    "music",
    "nature",
    "speech",
    "singing",
)

# Categories allowed when the target does NOT explicitly contain singing.
NON_SINGING_CATEGORIES = frozenset(
    {
        "animal",
        "channel_environment",
        "formless",
        "mechanical",
        "music",
        "nature",
    }
)
SINGING_ALLOWED_CATEGORIES = NON_SINGING_CATEGORIES | frozenset({"singing"})

_NOISE_PRIORITY = (
    "mechanical",
    "animal",
    "nature",
    "channel_environment",
    "music",
    "formless",
)


class BackgroundPolicyError(ValueError):
    """Raised when a background selection violates the singing policy."""


def _unwrap_tags(target_tags):
    if not isinstance(target_tags, dict):
        return {}
    wrapped = target_tags.get("tags")
    if isinstance(wrapped, dict):
        return wrapped
    return target_tags


def _scene_dict(target_tags):
    tags = _unwrap_tags(target_tags)
    for key in ("sound_field_scene", "soft_acoustic"):
        value = tags.get(key)
        if isinstance(value, dict):
            return value
    return tags


def _event_values(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        if any(key in value for key in ("value", "label", "band")):
            return _event_values(value.get("value") or value.get("label") or value.get("band"))
        return [key for key, present in value.items() if present]
    if isinstance(value, (list, tuple, set)):
        items = []
        for item in value:
            items.extend(_event_values(item))
        return items
    return [str(value)]


def _music_events(target_tags):
    scene = _scene_dict(target_tags)
    events = scene.get("speech_music_events")
    if events is None:
        tags = _unwrap_tags(target_tags)
        events = tags.get("speech_music_events")
    return [str(item).strip().lower() for item in _event_values(events)]


def target_allows_singing(target_tags) -> bool:
    """Return True only when target labels explicitly contain ``singing``."""

    return "singing" in _music_events(target_tags)


def allowed_background_categories(target_tags) -> set[str]:
    if target_allows_singing(target_tags):
        return set(SINGING_ALLOWED_CATEGORIES)
    return set(NON_SINGING_CATEGORIES)


def _active_noise_categories(target_tags):
    scene = _scene_dict(target_tags)
    categories = set()
    tags = _unwrap_tags(target_tags)
    for source in (scene.get("noise_composition"), scene.get("external_noise_type"),
                   tags.get("noise_composition"), tags.get("external_noise_type")):
        for value in _event_values(source):
            name = str(value).strip().lower()
            if name in NON_SINGING_CATEGORIES:
                categories.add(name)
    return categories


def select_background_category(target_tags) -> str:
    """Choose a policy-compliant default category from target labels."""

    events = _music_events(target_tags)
    scene = _scene_dict(target_tags)
    if target_allows_singing(target_tags):
        return "singing"
    music_present = scene.get("music_present")
    if music_present is True or "music" in events:
        return "music"
    active = _active_noise_categories(target_tags)
    for name in _NOISE_PRIORITY:
        if name in active:
            return name
    return "formless"


def _entry_id(entry):
    identifier = entry.get("id")
    if isinstance(identifier, str) and identifier:
        return identifier
    path = entry.get("path")
    category = entry.get("category")
    stem = Path(str(path)).stem if path else ""
    if category and stem:
        return f"{category}/{stem}"
    return stem or str(path or "")


def normalize_background_entries(entries):
    normalized = []
    seen = set()
    for entry in entries or []:
        if isinstance(entry, str):
            path = Path(entry)
            entry = {"path": str(path), "category": path.parent.name}
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            continue
        item = dict(entry)
        item["path"] = str(Path(path).expanduser())
        category = item.get("category")
        if not isinstance(category, str) or not category:
            category = Path(item["path"]).parent.name
            item["category"] = category
        item["id"] = _entry_id(item)
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        normalized.append(item)
    return normalized


def _as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            import math
            return float(value) if math.isfinite(float(value)) else None
        except (TypeError, ValueError):
            return None
    return None


def interference_score(entry) -> float:
    """Return a deterministic low-is-better interference score for an asset.

    Metadata is authoritative so that operators can pin low-interference
    singing without relying on an audio heuristic.  Unknown entries use a
    neutral score of 0.5.
    """

    if not isinstance(entry, dict):
        return 0.5
    if entry.get("low_interference") is True:
        return 0.0
    for key in ("interference_score", "interference"):
        value = entry.get(key)
        number = _as_number(value)
        if number is not None:
            return number
        if isinstance(value, str):
            label = value.strip().lower()
            if label in ("low", "none", "minimal"):
                return 0.0
            if label in ("medium", "moderate", "mid"):
                return 0.5
            if label in ("high", "heavy"):
                return 1.0
    return 0.5


def is_low_interference(entry, preferred_ids=()) -> bool:
    preferred = {str(item) for item in preferred_ids or ()}
    if not isinstance(entry, dict):
        return False
    identifiers = {
        str(entry.get("id") or ""),
        Path(str(entry.get("path") or "")).name,
        Path(str(entry.get("path") or "")).stem,
    }
    if identifiers & preferred:
        return True
    return interference_score(entry) <= 0.25


def _hash_index(seed_key, count):
    if count <= 1:
        return 0
    digest = hashlib.sha256(str(seed_key or "").encode("utf-8")).digest()
    return int.from_bytes(digest, "big") % count


def _sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def choose_background(
    entries,
    target_tags,
    *,
    category=None,
    asset=None,
    seed_key="",
    preferred_singing=(),
    low_interference=None,
):
    """Select a policy-compliant background asset deterministically.

    ``asset`` may be an integer catalog index or a string asset id.  Passing
    ``category`` selects the lowest-interference asset from that category
    (with deterministic tie breaking).  Invalid policy selections raise
    :class:`BackgroundPolicyError` instead of silently falling back.
    """

    catalog = normalize_background_entries(entries)
    allows_singing = target_allows_singing(target_tags)
    allowed = allowed_background_categories(target_tags)

    def _check_policy(entry):
        entry_category = entry.get("category")
        if entry_category == "speech":
            raise BackgroundPolicyError("speech background is not allowed")
        if entry_category == "singing" and not allows_singing:
            raise BackgroundPolicyError(
                "singing background is not allowed: target labels do not explicitly contain singing"
            )
        if entry_category not in BACKGROUND_CATEGORIES:
            raise BackgroundPolicyError(f"unknown background category: {entry_category!r}")
        if entry_category not in allowed:
            raise BackgroundPolicyError(
                f"background category {entry_category!r} is not allowed for target"
            )

    if asset is not None:
        selected = None
        if isinstance(asset, bool):
            raise ValueError("invalid background asset")
        if isinstance(asset, int):
            if asset < 0 or asset >= len(catalog):
                raise ValueError(f"background asset index out of range: {asset}")
            selected = catalog[asset]
        elif isinstance(asset, str) and asset:
            for entry in catalog:
                if entry["id"] == asset:
                    selected = entry
                    break
            if selected is None:
                for entry in catalog:
                    if Path(entry["path"]).name == asset or Path(entry["path"]).stem == asset:
                        selected = entry
                        break
            if selected is None:
                raise ValueError(f"unknown background asset: {asset!r}")
        else:
            raise ValueError("invalid background asset")
        if category is not None and selected.get("category") != category:
            raise BackgroundPolicyError(
                f"background asset category {selected.get('category')!r} does not match requested category {category!r}"
            )
        _check_policy(selected)
        chosen = dict(selected)
        result_reason = "explicit_asset"
    else:
        if category is None:
            category = select_background_category(target_tags)
        if not isinstance(category, str) or not category:
            raise ValueError("background category must be a non-empty string")
        if category == "speech":
            raise BackgroundPolicyError("speech background is not allowed")
        if category not in BACKGROUND_CATEGORIES:
            raise BackgroundPolicyError(f"unknown background category: {category!r}")
        if category == "singing" and not allows_singing:
            raise BackgroundPolicyError(
                "singing background is not allowed: target labels do not explicitly contain singing"
            )
        if category not in allowed:
            raise BackgroundPolicyError(
                f"background category {category!r} is not allowed for target"
            )
        candidates = [entry for entry in catalog if entry.get("category") == category]
        if not candidates:
            raise FileNotFoundError(f"no {category} background assets configured")
        if category == "singing":
            preferred = [str(item) for item in preferred_singing or ()]

            def _singing_key(item):
                entry = item[1]
                identifiers = {
                    str(entry.get("id") or ""),
                    Path(str(entry.get("path") or "")).name,
                    Path(str(entry.get("path") or "")).stem,
                }
                preference_rank = len(preferred)
                for position, identifier in enumerate(preferred):
                    if identifier in identifiers:
                        preference_rank = position
                        break
                score = interference_score(entry)
                low_flag = bool(low_interference) and not is_low_interference(entry, preferred)
                if low_interference:
                    score = score if is_low_interference(entry, preferred) else score + 10.0
                return (1 if low_flag else 0, preference_rank, score, entry["id"])

            ranked = sorted(enumerate(candidates), key=_singing_key)
            best_key = _singing_key(ranked[0])
            # Prefer the explicit low-interference pool when available.
            lowest_score = min(interference_score(entry) for entry in candidates)
            preferred_pool = [
                entry for entry in candidates
                if interference_score(entry) == lowest_score
                or is_low_interference(entry, preferred)
            ]
            if low_interference is False:
                preferred_pool = candidates
            if preferred_singing:
                explicit_pool = [
                    entry for entry in candidates
                    if any(
                        identifier in {
                            str(entry.get("id") or ""),
                            Path(str(entry.get("path") or "")).name,
                            Path(str(entry.get("path") or "")).stem,
                        }
                        for identifier in preferred
                    )
                ]
                if explicit_pool:
                    preferred_pool = explicit_pool
            preferred_pool = sorted(preferred_pool, key=lambda entry: (interference_score(entry), entry["id"]))
            chosen = dict(preferred_pool[_hash_index(seed_key, len(preferred_pool))])
            result_reason = "low_interference_singing" if is_low_interference(chosen, preferred) else "singing_category"
            del ranked, best_key
        else:
            ordered = sorted(candidates, key=lambda entry: entry["id"])
            chosen = dict(ordered[_hash_index(seed_key, len(ordered))])
            result_reason = "category_selection"

    chosen.setdefault("id", _entry_id(chosen))
    chosen["requested_category"] = category if category is not None else chosen.get("category")
    chosen["fallback_used"] = False
    chosen["low_interference"] = is_low_interference(chosen, preferred_singing)
    chosen["interference_score"] = interference_score(chosen)
    chosen["selection_reason"] = result_reason
    chosen["policy"] = {
        "target_allows_singing": allows_singing,
        "allowed_categories": sorted(allowed),
    }
    path = Path(chosen["path"])
    if path.is_file():
        chosen["sha256"] = _sha256_file(path)
    return chosen


def background_from_dir(root, categories=None):
    """Build deterministic background entries from a category directory."""

    root_path = Path(root)
    entries = []
    if not root_path.is_dir():
        return entries
    requested = set(categories or (BACKGROUND_CATEGORIES))
    for category in sorted(requested):
        folder = root_path / category
        if folder.is_dir():
            for path in sorted(folder.glob("*.wav")):
                if path.is_file():
                    entries.append(
                        {
                            "id": f"{category}/{path.stem}",
                            "path": str(path.resolve()),
                            "category": category,
                        }
                    )
    return entries
