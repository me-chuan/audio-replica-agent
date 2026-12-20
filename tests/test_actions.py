import copy
import tempfile
import unittest
from pathlib import Path

from audio_replica import actions, backgrounds
from audio_replica.tts_adapters import VoiceDesignUnavailableError


class FakeAdapter:
    def __init__(self, available=True, reason="probe ok"):
        self.available = available
        self.reason = reason
        self.calls = []

    def availability(self):
        return {"available": self.available, "reason": self.reason, "probe": "fake"}

    def require_available(self):
        if not self.available:
            raise VoiceDesignUnavailableError(f"VoiceDesign unavailable: {self.reason}")
        return self.availability()

    def generate(self, text, instruct, *, output, language=None, seed=1234, model=None):
        self.calls.append((text, instruct, output, language, seed))
        Path(output).write_bytes(b"RIFF-fake")
        return {"output": str(output)}


class FakeRuntime:
    allowed_devices = ("clean", "meeting-phone", "phone")
    max_speakers = 4
    max_turns = 12

    def __init__(self, *, target_tags=None, voice_design=None, edit_available=True):
        self.target_tags = target_tags or {
            "sound_field_scene": {"speech_music_events": ["speech"], "music_present": False}
        }
        self.voice_entries = [
            {
                "id": "voice-male",
                "wav": "/tmp/voice-male.wav",
                "transcript": "Reference one.",
                "gender": "male",
            },
            {
                "id": "voice-female",
                "wav": "/tmp/voice-female.wav",
                "transcript": "Reference two.",
                "gender": "female",
            },
        ]
        self.rir_entries = [
            {"id": "room-a", "path": "/tmp/room-a.wav", "rt60_sec": 0.3},
            {"id": "room-b", "path": "/tmp/room-b.wav", "rt60_sec": 0.7},
        ]
        self.background_entries = [
            {"id": "music/a", "path": "/tmp/music-a.wav", "category": "music"},
            {"id": "singing/high", "path": "/tmp/singing-high.wav", "category": "singing", "interference": "high"},
            {"id": "singing/low", "path": "/tmp/singing-low.wav", "category": "singing", "interference": "low"},
        ]
        self.voice_design = voice_design if voice_design is not None else FakeAdapter(False, "no runtime")
        self.edit_available = edit_available
        self.tts_checked = 0
        self.edit_checked = 0

    def resolve_voice(self, operation):
        if "voice_id" in operation:
            for entry in self.voice_entries:
                if entry["id"] == operation["voice_id"]:
                    return copy.deepcopy(entry)
            raise ValueError("unknown voice")
        index = operation["voice_index"]
        if index < 0 or index >= len(self.voice_entries):
            raise ValueError("voice index out of range")
        return copy.deepcopy(self.voice_entries[index])

    def resolve_rir(self, value):
        if isinstance(value, int):
            return copy.deepcopy(self.rir_entries[value])
        for entry in self.rir_entries:
            if entry["id"] == value:
                return copy.deepcopy(entry)
        raise ValueError("unknown rir")

    def resolve_background(self, *, category=None, asset=None, low_interference=None):
        return backgrounds.choose_background(
            self.background_entries,
            self.target_tags,
            category=category,
            asset=asset,
            preferred_singing=["singing/low"],
            low_interference=low_interference,
        )

    def require_tts_available(self):
        self.tts_checked += 1

    def require_edit_available(self):
        self.edit_checked += 1
        if not self.edit_available:
            raise RuntimeError("dots.tts.edit unavailable: edit_command is not configured")


def base_recipe():
    return {
        "voices": [
            {
                "id": "voice-male",
                "wav": "/tmp/voice-male.wav",
                "transcript": "Reference one.",
                "gender": "male",
            }
        ],
        "turns": [
            {
                "text": "one two three four",
                "speaker": 0,
                "start_sec": None,
                "gain_db": 0.0,
                "rate": 1.0,
                "pause_sec": 0.0,
            }
        ],
        "rir": None,
        "background": None,
        "snr_db": 20.0,
        "snr_offset_db": 0.0,
        "device": "clean",
        "audio_edits": [],
    }


class PlannerValidationTests(unittest.TestCase):
    def test_legacy_edit_is_preserved(self):
        decision = {"action": "edit", "changes": {"device": "phone", "snr_db": 5.0}}
        self.assertEqual(actions.normalize_planner_decision(decision), decision)

    def test_accepts_all_structured_operation_types(self):
        operations = [
            {"type": "set_audio", "device": "phone", "snr_db": 10, "snr_offset_db": -1},
            {"type": "reselect_speaker", "speaker": 0, "voice_id": "voice-female"},
            {"type": "voice_design", "speaker": 0, "instruct": "calm male voice", "language": "English", "seed": 1},
            {"type": "add_speaker", "voice_id": "voice-female", "turns": [{"text": "hi", "speaker": 1}]},
            {"type": "remove_speaker", "speaker": 1},
            {"type": "arrange_turns", "split_turns": [{"index": 0, "at_word": 2, "speaker": 1}]},
            {"type": "edit_audio", "instruction": "emotion:calm", "source": "dry"},
            {"type": "select_rir", "rir": "room-b"},
        ]
        normalized = actions.normalize_planner_decision(
            {"action": "edit", "base_id": "best", "operations": operations, "reason": "layered repair"},
            allowed_devices=FakeRuntime.allowed_devices,
        )
        self.assertEqual(normalized["action"], "edit")
        self.assertEqual(normalized["base_id"], "best")
        self.assertEqual(len(normalized["operations"]), len(operations))
        self.assertEqual(normalized["operations"][0]["type"], "set_audio")
        self.assertEqual(normalized["operations"][5]["type"], "arrange_turns")

    def test_atomic_action_alias_normalizes_to_edit_operations(self):
        normalized = actions.normalize_planner_decision(
            {"action": "select_rir", "rir": 1}, allowed_devices=FakeRuntime.allowed_devices
        )
        self.assertEqual(normalized["action"], "edit")
        self.assertEqual(normalized["operations"], [{"type": "select_rir", "rir": 1}])

    def test_rejects_invalid_planner_decisions(self):
        invalid = [
            {"action": "dance"},
            {"action": "edit"},
            {"action": "edit", "changes": {}},
            {"action": "edit", "changes": {"arbitrary": 1}},
            {"action": "edit", "changes": {"snr_db": 41}},
            {"action": "edit", "changes": {"device": "heavy"}},
            {"action": "stop", "changes": {"snr_db": 1}},
            {"action": "edit", "base_id": "", "changes": {"snr_db": 1}},
            {"action": "edit", "operations": []},
            {"action": "edit", "operations": [{"type": "unknown"}]},
            {"action": "edit", "operations": [{"type": "set_audio"}]},
            {"action": "edit", "operations": [{"type": "reselect_speaker"}]},
            {"action": "edit", "operations": [{"type": "reselect_speaker", "voice_id": "a", "voice_index": 0}]},
            {"action": "edit", "operations": [{"type": "voice_design", "instruct": ""}]},
            {"action": "edit", "operations": [{"type": "voice_design", "instruct": "x", "extra": 1}]},
            {"action": "edit", "operations": [{"type": "select_rir"}]},
            {"action": "edit", "operations": [{"type": "select_background", "category": "speech"}]},
            {"action": "edit", "operations": [{"type": "edit_audio", "instruction": ""}]},
            {"action": "edit", "operations": [{"type": "edit_audio", "instruction": "x", "source": "other"}]},
            {"action": "edit", "operations": [{"type": "arrange_turns", "split_turns": [{"index": 0, "at_word": 0}]}]},
            {"action": "edit", "operations": [{"type": "add_speaker", "voice_id": "v", "instruct": "x"}]},
            {"action": "edit", "operations": [{"type": "set_audio", "seed": 1}]},
            {"action": "edit", "actions": [{"type": "set_audio", "snr_db": 1}], "operations": [{"type": "set_audio", "snr_db": 1}]},
        ]
        for decision in invalid:
            with self.subTest(decision=decision):
                with self.assertRaises(ValueError):
                    actions.normalize_planner_decision(
                        decision, allowed_devices=FakeRuntime.allowed_devices
                    )

    def test_stop_allows_reason_only(self):
        decision = {"action": "stop", "reason": "done"}
        self.assertEqual(actions.normalize_planner_decision(decision), decision)

    def test_edit_controls_are_validated_before_render(self):
        valid = (
            {"type": "edit_audio", "instruction": "rate:1.12"},
            {"type": "edit_audio", "instruction": "pitch:-5"},
            {"type": "edit_audio", "instruction": "emotion:calm"},
            {"type": "edit_audio", "instruction": "pause:2:ins:1"},
            {
                "type": "arrange_turns",
                "update_turns": [{"index": 0, "edit": "rate:0.9"}],
            },
        )
        for operation in valid:
            with self.subTest(operation=operation):
                normalized = actions.normalize_planner_decision(
                    {"action": "edit", "operations": [operation]}
                )
                self.assertEqual(normalized["operations"][0]["type"], operation["type"])
        invalid = (
            {"type": "edit_audio", "instruction": "speed up"},
            {"type": "edit_audio", "instruction": "rate:2.0"},
            {"type": "edit_audio", "instruction": "rate:1.0"},
            {"type": "edit_audio", "instruction": "pitch:9.5"},
            {"type": "edit_audio", "instruction": "<emo>hello</emo>"},
            {"type": "edit_audio", "instruction": "pause:0:ins:1"},
            {"type": "edit_audio", "instruction": "pause:2:foo:1"},
            {
                "type": "arrange_turns",
                "update_turns": [{"index": 0, "edit": "remove silence"}],
            },
        )
        for operation in invalid:
            with self.subTest(operation=operation):
                with self.assertRaises(ValueError):
                    actions.normalize_planner_decision(
                        {"action": "edit", "operations": [operation]}
                    )

    def test_remove_speaker_reassign_to_schema(self):
        normalized = actions.normalize_planner_decision(
            {
                "action": "edit",
                "operations": [{"type": "remove_speaker", "speaker": 0, "reassign_to": 1}],
            }
        )
        self.assertEqual(
            normalized["operations"],
            [{"type": "remove_speaker", "speaker": 0, "reassign_to": 1}],
        )
        for bad in (True, -1, 1.5, "1"):
            with self.subTest(reassign_to=bad):
                with self.assertRaises(ValueError):
                    actions.normalize_planner_decision(
                        {
                            "action": "edit",
                            "operations": [
                                {"type": "remove_speaker", "speaker": 0, "reassign_to": bad}
                            ],
                        }
                    )


class ExecutorTests(unittest.TestCase):
    def test_layered_speaker_turn_rir_background_and_edit_operations_record_assets(self):
        runtime = FakeRuntime()
        decision = {
            "action": "edit",
            "operations": [
                {"type": "set_audio", "device": "phone", "snr_db": 12.0},
                {"type": "reselect_speaker", "speaker": 0, "voice_id": "voice-female"},
                {"type": "add_speaker", "voice_id": "voice-male", "turns": [{"text": "five six", "speaker": 1}]},
                {"type": "arrange_turns", "split_turns": [{"index": 0, "at_word": 2, "speaker": 1, "pause_sec": 0.1}]},
                {"type": "select_rir", "rir": "room-b"},
                {"type": "select_background", "category": "music"},
            ],
        }
        result = actions.execute_operations(base_recipe(), decision, runtime)
        recipe = result["recipe"]
        self.assertEqual(recipe["device"], "phone")
        self.assertEqual(recipe["snr_db"], 12.0)
        self.assertEqual([voice["id"] for voice in recipe["voices"]], ["voice-female", "voice-male"])
        self.assertEqual(len(recipe["turns"]), 3)
        self.assertEqual(recipe["turns"][0]["text"], "one two")
        self.assertEqual(recipe["turns"][0]["speaker"], 0)
        self.assertEqual(recipe["turns"][1]["text"], "three four")
        self.assertEqual(recipe["turns"][1]["speaker"], 1)
        self.assertEqual(recipe["turns"][2]["text"], "five six")
        self.assertEqual(recipe["turns"][2]["speaker"], 1)
        self.assertEqual(recipe["rir"]["id"], "room-b")
        self.assertEqual(recipe["background"]["category"], "music")
        self.assertEqual(recipe["audio_edits"], [])
        self.assertEqual(len(result["operations"]), 6)
        for record in result["operations"]:
            self.assertEqual(record["status"], "ok")
            self.assertIn("inputs", record)
            self.assertIn("outputs", record)
        self.assertEqual(
            result["operations"][1]["outputs"]["voice"]["id"], "voice-female"
        )
        self.assertEqual(runtime.tts_checked, 2)
        self.assertEqual(runtime.edit_checked, 0)

    def test_remove_speaker_removes_turns_and_remaps_speakers(self):
        runtime = FakeRuntime()
        recipe = base_recipe()
        recipe["voices"].append(
            {"id": "voice-female", "wav": "/tmp/voice-female.wav", "transcript": "Reference two."}
        )
        recipe["turns"].append({"text": "female line", "speaker": 1})
        result = actions.execute_operations(
            recipe,
            {"action": "edit", "operations": [{"type": "remove_speaker", "speaker": 0}]},
            runtime,
        )
        rec = result["recipe"]
        self.assertEqual([voice["id"] for voice in rec["voices"]], ["voice-female"])
        self.assertEqual(len(rec["turns"]), 1)
        self.assertEqual(rec["turns"][0]["speaker"], 0)
        self.assertEqual(result["operations"][0]["outputs"]["removed_turns"], 1)

    def test_voice_design_unavailable_fails_clearly(self):
        runtime = FakeRuntime(voice_design=FakeAdapter(False, "model directory missing"))
        with self.assertRaisesRegex(VoiceDesignUnavailableError, "model directory missing"):
            actions.execute_operations(
                base_recipe(),
                {
                    "action": "edit",
                    "operations": [
                        {"type": "voice_design", "speaker": 0, "instruct": "calm narrator"}
                    ],
                },
                runtime,
            )
        runtime_without_adapter = FakeRuntime()
        runtime_without_adapter.voice_design = None
        with self.assertRaisesRegex(VoiceDesignUnavailableError, "no VoiceDesign adapter configured"):
            actions.execute_operations(
                base_recipe(),
                {
                    "action": "edit",
                    "operations": [{"type": "add_speaker", "instruct": "young female"}],
                },
                runtime_without_adapter,
            )

    def test_voice_design_available_records_adapter_and_descriptor(self):
        adapter = FakeAdapter(True, "probe ok")
        runtime = FakeRuntime(voice_design=adapter)
        result = actions.execute_operations(
            base_recipe(),
            {
                "action": "edit",
                "operations": [
                    {
                        "type": "voice_design",
                        "speaker": 0,
                        "instruct": "calm male narrator",
                        "language": "English",
                        "seed": 7,
                    }
                ],
            },
            runtime,
        )
        voice = result["recipe"]["voices"][0]
        self.assertEqual(voice["kind"], "voice_design")
        self.assertEqual(voice["instruct"], "calm male narrator")
        self.assertEqual(voice["seed"], 7)
        self.assertEqual(
            result["operations"][0]["outputs"]["adapter"]["available"], True
        )

    def test_edit_unavailable_fails_clearly(self):
        runtime = FakeRuntime(edit_available=False)
        with self.assertRaisesRegex(RuntimeError, "dots.tts.edit unavailable"):
            actions.execute_operations(
                base_recipe(),
                {
                    "action": "edit",
                    "operations": [
                        {"type": "edit_audio", "instruction": "emotion:calm"}
                    ],
                },
                runtime,
            )

    def test_singing_background_policy_enforced_and_low_interference_selected(self):
        runtime = FakeRuntime()
        with self.assertRaisesRegex(backgrounds.BackgroundPolicyError, "singing"):
            actions.execute_operations(
                base_recipe(),
                {
                    "action": "edit",
                    "operations": [{"type": "select_background", "category": "singing"}],
                },
                runtime,
            )
        singing_runtime = FakeRuntime(
            target_tags={
                "sound_field_scene": {
                    "speech_music_events": ["speech", "singing", "music"],
                    "music_present": True,
                }
            }
        )
        result = actions.execute_operations(
            base_recipe(),
            {
                "action": "edit",
                "operations": [{"type": "select_background", "category": "singing"}],
            },
            singing_runtime,
        )
        background = result["recipe"]["background"]
        self.assertEqual(background["id"], "singing/low")
        self.assertTrue(background["low_interference"])

    def test_disable_background_and_rir_with_null(self):
        runtime = FakeRuntime()
        recipe = base_recipe()
        recipe["background"] = {"id": "music/a", "path": "/tmp/music-a.wav", "category": "music"}
        recipe["rir"] = {"id": "room-a", "path": "/tmp/room-a.wav"}
        result = actions.execute_operations(
            recipe,
            {
                "action": "edit",
                "operations": [
                    {"type": "select_background", "background": None},
                    {"type": "select_rir", "rir": None},
                ],
            },
            runtime,
        )
        self.assertIsNone(result["recipe"]["background"])
        self.assertIsNone(result["recipe"]["rir"])

    def test_clear_edits_operation_validates_and_runs_as_atomic_action(self):
        normalized = actions.normalize_planner_decision(
            dict(action="clear_edits"), allowed_devices=FakeRuntime.allowed_devices
        )
        self.assertEqual(
            normalized,
            dict(action="edit", operations=[dict(type="clear_edits")]),
        )
        with self.assertRaises(ValueError):
            actions.normalize_planner_decision(
                dict(
                    action="edit",
                    operations=[dict(type="clear_edits", extra=1)],
                ),
                allowed_devices=FakeRuntime.allowed_devices,
            )

    def test_structural_operations_clear_inherited_edits_and_keep_new_ones(self):
        runtime = FakeRuntime()
        old_edits = [
            dict(instruction="rate:1.1", source="dry"),
            dict(instruction="pitch:-5", source="mix"),
        ]
        cases = [
            (
                "reselect_speaker",
                [
                    dict(type="reselect_speaker", speaker=0, voice_id="voice-female"),
                    dict(type="edit_audio", instruction="emotion:calm", source="dry"),
                ],
            ),
            (
                "arrange_turns_update_rate",
                [
                    dict(type="edit_audio", instruction="emotion:calm", source="dry"),
                    dict(
                        type="arrange_turns",
                        update_turns=[dict(index=0, rate=1.2, speaker=0)],
                    ),
                ],
            ),
            (
                "arrange_turns_split_speaker",
                [
                    dict(
                        type="arrange_turns",
                        split_turns=[dict(index=0, at_word=2, speaker=0)],
                    ),
                    dict(type="edit_audio", instruction="emotion:calm", source="dry"),
                ],
            ),
        ]
        for name, operations in cases:
            with self.subTest(name=name):
                recipe = base_recipe()
                recipe["audio_edits"] = copy.deepcopy(old_edits)
                result = actions.execute_operations(
                    recipe, dict(action="edit", operations=operations), runtime
                )
                edits = result["recipe"]["audio_edits"]
                self.assertEqual(len(edits), 1)
                self.assertEqual(edits[0]["instruction"], "emotion:calm")
                structural = [
                    record
                    for record in result["operations"]
                    if record["type"] in actions._STRUCTURAL_OPERATIONS
                ]
                self.assertEqual(len(structural), 1)
                self.assertEqual(
                    len(structural[0]["inputs"]["previous_audio_edits"]), 2
                )
                self.assertEqual(structural[0]["outputs"]["cleared_audio_edits"], 2)
                expected_count = (
                    0
                    if operations[0]["type"] in actions._STRUCTURAL_OPERATIONS
                    else 1
                )
                self.assertEqual(
                    structural[0]["outputs"]["audio_edits_count"],
                    expected_count,
                )

    def test_remove_speaker_reassign_to_preserves_turns_and_remaps(self):
        runtime = FakeRuntime()
        recipe = base_recipe()
        recipe["voices"].append(
            {"id": "voice-female", "wav": "/tmp/voice-female.wav", "transcript": "Reference two."}
        )
        recipe["turns"] = [
            {"text": "one two", "speaker": 1},
            {"text": "three four", "speaker": 0},
        ]
        runtime.expected_text = "one two three four"
        result = actions.execute_operations(
            recipe,
            {
                "action": "edit",
                "operations": [
                    {"type": "remove_speaker", "speaker": 0, "reassign_to": 1}
                ],
            },
            runtime,
        )
        rec = result["recipe"]
        self.assertEqual([voice["id"] for voice in rec["voices"]], ["voice-female"])
        self.assertEqual([turn["speaker"] for turn in rec["turns"]], [0, 0])
        self.assertEqual(
            " ".join(turn["text"] for turn in rec["turns"]), "one two three four"
        )
        outputs = result["operations"][0]["outputs"]
        self.assertEqual(outputs["reassigned_turns"], 1)
        self.assertEqual(outputs["removed_turns"], 0)
        self.assertEqual(outputs["remapped_turns"], 1)

    def test_remove_speaker_reassign_to_remaps_target_above_removed_slot(self):
        runtime = FakeRuntime()
        runtime.max_speakers = 4
        recipe = base_recipe()
        recipe["voices"].extend(
            [
                {"id": "voice-b", "wav": "/tmp/voice-b.wav", "transcript": "B"},
                {"id": "voice-c", "wav": "/tmp/voice-c.wav", "transcript": "C"},
            ]
        )
        recipe["turns"] = [{"text": "one two three four", "speaker": 0}]
        result = actions.execute_operations(
            recipe,
            {
                "action": "edit",
                "operations": [
                    {"type": "remove_speaker", "speaker": 0, "reassign_to": 2}
                ],
            },
            runtime,
        )
        rec = result["recipe"]
        self.assertEqual([voice["id"] for voice in rec["voices"]], ["voice-b", "voice-c"])
        self.assertEqual(rec["turns"][0]["speaker"], 1)
        self.assertEqual(
            result["operations"][0]["outputs"]["reassign_to_scene_index"], 1
        )

    def test_remove_speaker_invalid_reassign_to_raises_structured_error(self):
        runtime = FakeRuntime()
        recipe = base_recipe()
        recipe["voices"].extend(
            [
                {"id": "voice-female", "wav": "/tmp/voice-female.wav", "transcript": "two"},
                {"id": "voice-c", "wav": "/tmp/voice-c.wav", "transcript": "three"},
            ]
        )
        for token in (0, 3):
            with self.subTest(reassign_to=token):
                with self.assertRaisesRegex(ValueError, "reassign_to"):
                    actions.execute_operations(
                        recipe,
                        {
                            "action": "edit",
                            "operations": [
                                {
                                    "type": "remove_speaker",
                                    "speaker": 0,
                                    "reassign_to": token,
                                }
                            ],
                        },
                        runtime,
                    )

    def test_real_runtime_requires_complete_transcript_word_order(self):
        runtime = FakeRuntime()
        runtime.expected_text = "one two three four"
        recipe = base_recipe()
        recipe["voices"].append(
            {"id": "voice-female", "wav": "/tmp/voice-female.wav", "transcript": "two"}
        )
        recipe["turns"].append({"text": "five six", "speaker": 1})
        # New word adds text not in the original transcript.
        with self.assertRaisesRegex(ValueError, "preserve the original transcript"):
            actions.execute_operations(
                recipe,
                {"action": "edit", "operations": [{"type": "select_rir", "rir": None}]},
                runtime,
            )
        # Dropping a speaker's turns without reassign_to loses words.
        dropping = base_recipe()
        dropping["voices"].append(
            {"id": "voice-female", "wav": "/tmp/voice-female.wav", "transcript": "two"}
        )
        dropping["turns"] = [
            {"text": "one two", "speaker": 0},
            {"text": "three four", "speaker": 1},
        ]
        with self.assertRaisesRegex(ValueError, "preserve the original transcript"):
            actions.execute_operations(
                dropping,
                {"action": "edit", "operations": [{"type": "remove_speaker", "speaker": 1}]},
                runtime,
            )

    def test_global_edit_audio_forbidden_for_dialogue_and_pause_bounds_checked(self):
        runtime = FakeRuntime()
        recipe = base_recipe()
        recipe["voices"].append(
            {"id": "voice-female", "wav": "/tmp/voice-female.wav", "transcript": "two"}
        )
        recipe["turns"] = [
            {"text": "one two", "speaker": 0},
            {"text": "three four", "speaker": 1},
        ]
        with self.assertRaisesRegex(ValueError, "multi-speaker dialogue"):
            actions.execute_operations(
                recipe,
                {
                    "action": "edit",
                    "operations": [{"type": "edit_audio", "instruction": "rate:1.1"}],
                },
                runtime,
            )
        # Turn-level edits are allowed for dialogue.
        result = actions.execute_operations(
            recipe,
            {
                "action": "edit",
                "operations": [
                    {
                        "type": "arrange_turns",
                        "update_turns": [
                            {"index": 0, "edit": "rate:1.1"},
                            {"index": 1, "edit": "emotion:calm"},
                        ],
                    }
                ],
            },
            runtime,
        )
        self.assertEqual(result["recipe"]["turns"][0]["edit"], "rate:1.1")
        self.assertEqual(result["recipe"]["turns"][1]["edit"], "emotion:calm")
        self.assertEqual(result["recipe"]["audio_edits"], [])
        # Pause controls are bounds-checked against the real transcript text.
        single = FakeRuntime()
        single.expected_text = "one two three four"
        with self.assertRaisesRegex(ValueError, "pause control position"):
            actions.execute_operations(
                base_recipe(),
                {
                    "action": "edit",
                    "operations": [
                        {"type": "edit_audio", "instruction": "pause:9:ins:1"}
                    ],
                },
                single,
            )
        ok = actions.execute_operations(
            base_recipe(),
            {
                "action": "edit",
                "operations": [{"type": "edit_audio", "instruction": "pause:2:ins:1"}],
            },
            single,
        )
        self.assertEqual(ok["recipe"]["audio_edits"][0]["instruction"], "pause:2:ins:1")

    def test_explicit_clear_edits_removes_old_and_records_before_new_edits(self):
        runtime = FakeRuntime()
        recipe = base_recipe()
        recipe["audio_edits"] = [
            dict(instruction="rate:1.1", source="dry"),
            dict(instruction="pitch:-5", source="mix"),
        ]
        result = actions.execute_operations(
            recipe,
            dict(
                action="edit",
                operations=[
                    dict(type="clear_edits"),
                    dict(type="edit_audio", instruction="emotion:calm", source="dry"),
                ],
            ),
            runtime,
        )
        edits = result["recipe"]["audio_edits"]
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["instruction"], "emotion:calm")
        cleared = result["operations"][0]
        self.assertEqual(cleared["type"], "clear_edits")
        self.assertEqual(len(cleared["inputs"]["previous_audio_edits"]), 2)
        self.assertEqual(cleared["outputs"]["cleared_audio_edits"], 2)
        self.assertEqual(cleared["outputs"]["audio_edits_count"], 0)
        self.assertEqual(result["operations"][1]["outputs"]["audio_edits_count"], 1)


    def test_trailing_pause_sec_is_rejected_in_favor_of_dots_edit_pause_control(self):
        runtime = FakeRuntime()
        with self.assertRaisesRegex(ValueError, "trailing pause_sec"):
            actions.execute_operations(
                base_recipe(),
                {
                    "action": "edit",
                    "operations": [
                        {
                            "type": "arrange_turns",
                            "update_turns": [{"index": 0, "pause_sec": 2.0}],
                        }
                    ],
                },
                runtime,
            )
        ok = actions.execute_operations(
            base_recipe(),
            {
                "action": "edit",
                "operations": [
                    {
                        "type": "arrange_turns",
                        "update_turns": [
                            {"index": 0, "pause_sec": 0.0, "edit": "pause:2:red:1"}
                        ],
                    }
                ],
            },
            runtime,
        )
        self.assertEqual(ok["recipe"]["turns"][0]["edit"], "pause:2:red:1")
        self.assertEqual(ok["recipe"]["turns"][0]["pause_sec"], 0.0)


if __name__ == "__main__":
    unittest.main()
