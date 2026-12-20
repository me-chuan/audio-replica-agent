import copy
import json
import tempfile
import unittest
from pathlib import Path

from audio_replica import real_batch, replica_config
from audio_replica.prepare_live import read_cases


class FakeAdapter:
    def __init__(self, available=True, reason="ok"):
        self.available = available
        self.reason = reason

    def availability(self):
        return {"available": self.available, "reason": self.reason, "probe": "fake"}


class FakeCatalog:
    def __init__(self, summary, categories=None):
        self._summary = summary
        self.categories = categories or []

    def summary(self):
        return self._summary


class OldCasesCompatibilityTests(unittest.TestCase):
    def test_local_editor_uses_only_original_words(self):
        compile_control = real_batch._edit_instruction
        self.assertEqual(compile_control("rate:1.12", "two words"), "<rate, factor=1.12>two words</rate>")
        self.assertEqual(compile_control("pitch:-5", "word"), "<pitch, semitones=-5>word</pitch>")
        self.assertEqual(compile_control("pause:1:ins:2", "two words"), 'two<pause act="ins" level="2"/> words')
        self.assertEqual(compile_control("emotion:calm", "a & b"), '<emo desc="calm">a &amp; b</emo>')
        for value in ("speed up", "rate:2.0", "pause:2:red:1", "pitch:9.5", "<del>words</del>"):
            with self.assertRaises(ValueError):
                compile_control(value, "two words")

    def test_old_cases_json_parses_and_initial_recipe_is_complete(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            voice_wav = root / "voice.wav"
            clean_wav = root / "clean.wav"
            rir_wav = root / "room.wav"
            bg_wav = root / "music-bed.wav"
            for path, content in (
                (voice_wav, b"voice"),
                (clean_wav, b"clean"),
                (rir_wav, b"rir"),
                (bg_wav, b"background"),
            ):
                path.write_bytes(content)
            cases_json = root / "cases.json"
            cases_json.write_text(
                json.dumps(
                    {
                        "cases": [
                            {
                                "case_id": "old-01",
                                "source": {"sample_id": "dataset/utt1", "audio": str(root / "source.wav")},
                                "voice": {
                                    "speaker_id": "voice-a",
                                    "wav": str(voice_wav),
                                    "transcript": "hello",
                                    "gender": "male",
                                },
                                "rir": {"path": str(rir_wav), "rt60_sec": 0.4},
                                "bg_asset": {"path": str(bg_wav), "category": "music"},
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            cases = read_cases(cases_json)
            self.assertIn("old-01", cases)
            case = cases["old-01"]

            voices = replica_config.VoiceCatalog([])
            voices.add_case_voice(case["voice"])
            rirs = replica_config.RirCatalog(case["rir"])
            backgrounds = replica_config.BackgroundCatalog(case["bg_asset"])
            row = {
                "text": "hello old case",
                "seed": 42,
                "preset": "clean",
                "snr_offset_db": 0.0,
                "noise": {"target_snr_db": 15.0},
                "bg_asset": case["bg_asset"],
                "clean_audio": str(clean_wav),
            }
            recipe = real_batch._initial_recipe(
                row, case, voices, rirs, backgrounds
            )
            self.assertEqual(recipe["device"], "clean")
            self.assertEqual(recipe["snr_db"], 15.0)
            self.assertEqual(recipe["snr_offset_db"], 0.0)
            self.assertEqual(recipe["voices"][0]["id"], "voice-a")
            self.assertEqual(recipe["turns"][0]["text"], "hello old case")
            self.assertEqual(recipe["turns"][0]["speaker"], 0)
            self.assertEqual(recipe["rir"]["path"], str(rir_wav.resolve()))
            self.assertEqual(recipe["background"]["category"], "music")
            self.assertEqual(recipe["audio_edits"], [])
            initial_key = real_batch._dry_generation_key(recipe)
            mix_only = copy.deepcopy(recipe)
            mix_only["snr_db"] = 20.0
            mix_only["device"] = "phone"
            self.assertEqual(real_batch._dry_generation_key(mix_only), initial_key)
            changed_turn = copy.deepcopy(recipe)
            changed_turn["turns"][0]["rate"] = 0.9
            self.assertNotEqual(real_batch._dry_generation_key(changed_turn), initial_key)
            changed_voice = copy.deepcopy(recipe)
            changed_voice["voices"][0]["id"] = "voice-b"
            self.assertNotEqual(real_batch._dry_generation_key(changed_voice), initial_key)

    def test_decision_context_carries_singing_policy_and_safe_capabilities(self):
        config = {
            "device_presets": ["clean", "phone"],
            "limits": {"max_speakers": 4, "max_turns": 8},
        }
        catalog_data = {
            "voices": FakeCatalog([{"id": "voice-a", "gender": "male"}]),
            "rirs": FakeCatalog([{"id": "room-a", "rt60_sec": 0.3}]),
            "backgrounds": FakeCatalog(
                {
                    "categories": {"music": 2, "singing": 2},
                    "configured_assets": [
                        {"id": "singing/low", "category": "singing", "low_interference": True}
                    ],
                    "low_interference_singing": ["singing/low"],
                    "preferred_singing": ["singing/low"],
                },
                categories=["music", "singing"],
            ),
            "voice_design": FakeAdapter(False, "model directory not found: /secret/path"),
            "edit": FakeAdapter(True, "ok"),
            "tts": FakeAdapter(True, "ok"),
        }
        target = {
            "speaker": {
                "speaker_count": 1,
                "profiles": [{"speaker_id": "s1", "gender": "male"}],
            },
            "basic_acoustic": {"duration_sec": 4.0},
            "sound_field_scene": {
                "speech_music_events": ["speech", "singing", "music"],
                "music_present": True,
            },
        }
        context = real_batch._decision_context(config, catalog_data, target)
        self.assertTrue(context["singing_policy"]["target_allows_singing"])
        self.assertIn("singing", context["singing_policy"]["allowed_categories"])
        self.assertFalse(context["voice_design"]["available"])
        self.assertIn("<path>", context["voice_design"]["reason"])
        self.assertNotIn("/secret", json.dumps(context))
        self.assertEqual(context["backgrounds"]["low_interference_singing"], ["singing/low"])
        self.assertEqual(context["target_speaker"]["genders"], ["male"])
        self.assertEqual(context["hard_gates"]["duration_ratio_bounds"], [0.85, 1.15])
        self.assertEqual(context["allowed_devices"], ["clean", "phone"])
        self.assertFalse(context["soft_gates"]["pause"]["hard_gate"])
        self.assertIn(
            "leading_silence_sec", context["soft_gates"]["pause"]["metrics"]
        )

        no_singing = copy.deepcopy(target)
        no_singing["sound_field_scene"]["speech_music_events"] = ["speech", "music"]
        context_no = real_batch._decision_context(config, catalog_data, no_singing)
        self.assertFalse(context_no["singing_policy"]["target_allows_singing"])
        self.assertNotIn("singing", context_no["singing_policy"]["allowed_categories"])


class DryPrecheckRendererTests(unittest.TestCase):
    def test_renderer_skips_chain_when_dry_precheck_fails(self):
        import threading

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            voice_wav = root / "voice.wav"
            clean_wav = root / "clean.wav"
            voice_wav.write_bytes(b"voice")
            clean_wav.write_bytes(b"clean")
            recipe = {
                "voices": [
                    {
                        "id": "voice-female",
                        "wav": str(voice_wav),
                        "transcript": "hello",
                        "gender": "female",
                    }
                ],
                "turns": [
                    {
                        "text": "hello world",
                        "speaker": 0,
                        "start_sec": None,
                        "gain_db": 0.0,
                        "rate": 1.0,
                        "pause_sec": 0.0,
                    }
                ],
                "rir": None,
                "background": None,
                "snr_db": 15.0,
                "snr_offset_db": 0.0,
                "device": "clean",
                "audio_edits": [],
            }
            row = {
                "text": "hello world",
                "audio": str(root / "baseline.wav"),
                "clean_audio": str(clean_wav),
                "seed": 42,
            }
            target = {
                "speaker": {
                    "speaker_count": 1,
                    "profiles": [{"speaker_id": "speaker_1", "gender": "male"}],
                }
            }
            checked = []

            def dry_precheck(path):
                checked.append(str(path))
                return {
                    "speaker": {
                        "speaker_count": 1,
                        "profiles": [{"speaker_id": "speaker_1", "gender": "female"}],
                        "asr_transcript": "hello world",
                    }
                }

            class NoChainConfig(dict):
                pass

            renderer = real_batch.CandidateAssetRenderer(
                config=NoChainConfig(device_presets=["clean"]),
                row=row,
                case={},
                target_tags=target,
                original_hashes=set(),
                tts_adapter=None,
                edit_adapter=None,
                voice_design_adapter=None,
                voice_catalog=None,
                rir_catalog=None,
                background_catalog=None,
                initial_recipe=recipe,
                cache_root=root / "cache",
                cache_lock=threading.Lock(),
                dry_precheck=dry_precheck,
            )
            rendered = renderer.render(recipe, root / "candidate")
            self.assertEqual(checked, [str(clean_wav)])
            self.assertEqual(rendered["wav"], "")
            self.assertFalse(rendered["precheck"]["passed"])
            self.assertIn(
                "dry_gender_composition_mismatch",
                rendered["precheck"]["failures"],
            )
            self.assertEqual(
                rendered["assets"]["chain"]["skipped"], "dry_speaker_precheck"
            )
            self.assertFalse((root / "candidate" / "chain").exists())


if __name__ == "__main__":
    unittest.main()
