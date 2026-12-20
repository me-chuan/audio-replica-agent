import json
import tempfile
import unittest
from pathlib import Path

from audio_replica import backgrounds, replica_config


class ReplicaConfigTests(unittest.TestCase):
    def test_derived_default_exposes_v2_keys_and_old_cases_load(self):
        config = replica_config.derive_default_config()
        self.assertIn("device_presets", config)
        self.assertIn("external_voices", config)
        self.assertIn("voice_design", config)
        self.assertIn("dry_tagging", config)
        self.assertEqual(config["max_revisions"], 5)
        self.assertEqual(config["dry_tagging"]["groups"], ["speaker"])
        with tempfile.TemporaryDirectory() as temp_dir:
            loaded = replica_config.load_replica_config(Path(temp_dir))
            self.assertEqual(loaded["config_source"], "derived_default")
            replica_config.validate_config(loaded)

    def test_explicit_config_resolves_relative_paths_and_snapshots(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "voice.wav").write_bytes(b"voice")
            (root / "room.wav").write_bytes(b"rir")
            (root / "music.wav").write_bytes(b"music")
            (root / "singing_low.wav").write_bytes(b"singing-low")
            (root / "singing_high.wav").write_bytes(b"singing-high")
            config_path = root / "replica_config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "device_presets": ["clean", "phone"],
                        "external_voices": [
                            {
                                "id": "voice-a",
                                "wav": "voice.wav",
                                "transcript": "hello",
                                "gender": "female",
                            }
                        ],
                        "rirs": ["room.wav"],
                        "backgrounds": [
                            {"id": "music/a", "path": "music.wav", "category": "music"},
                            {
                                "id": "singing/low",
                                "path": "singing_low.wav",
                                "category": "singing",
                                "interference": "low",
                            },
                            {
                                "id": "singing/high",
                                "path": "singing_high.wav",
                                "category": "singing",
                                "interference": "high",
                            },
                        ],
                        "backgrounds_root": None,
                        "low_interference_singing": ["singing/low"],
                        "background_categories": ["music", "singing"],
                    }
                ),
                encoding="utf-8",
            )
            run_dir = root / "run"
            run_dir.mkdir()
            config = replica_config.load_replica_config(run_dir, config_path)
            self.assertEqual(config["config_source"], str(config_path.resolve()))
            self.assertTrue(Path(config["external_voices"][0]["wav"]).is_absolute())
            self.assertTrue(Path(config["rirs"][0]).is_absolute())
            self.assertTrue(Path(config["backgrounds"][0]["path"]).is_absolute())
            snapshot = replica_config.snapshot_config(config)
            self.assertNotIn("config_source", snapshot)

            voices = replica_config.VoiceCatalog(config["external_voices"])
            descriptor = voices.resolve({"voice_id": "voice-a"})
            self.assertEqual(descriptor["id"], "voice-a")
            self.assertEqual(voices.resolve({"voice_index": 0})["id"], "voice-a")
            self.assertEqual(voices.summary(), [{"id": "voice-a", "gender": "female"}])
            self.assertNotIn("wav", voices.summary()[0])

            rirs = replica_config.RirCatalog(config["rirs"])
            self.assertTrue(rirs.resolve("room")["path"].endswith("room.wav"))
            with self.assertRaises(ValueError):
                rirs.resolve("missing")

            catalog = replica_config.BackgroundCatalog(
                config["backgrounds"],
                preferred_singing=config["low_interference_singing"],
            )
            no_singing_target = {
                "sound_field_scene": {
                    "speech_music_events": ["speech", "music"],
                    "music_present": True,
                }
            }
            with self.assertRaises(backgrounds.BackgroundPolicyError):
                catalog.select(no_singing_target, category="singing")
            music = catalog.select(no_singing_target, category="music")
            self.assertEqual(music["id"], "music/a")
            singing_target = {
                "sound_field_scene": {
                    "speech_music_events": ["speech", "music", "singing"],
                    "music_present": True,
                }
            }
            singing = catalog.select(singing_target, category="singing")
            self.assertEqual(singing["id"], "singing/low")
            self.assertTrue(singing["low_interference"])

    def test_voice_design_and_rir_catalogs_reject_bad_types(self):
        with self.assertRaises(ValueError):
            replica_config.VoiceCatalog([{"id": "v"}])
        with self.assertRaises(ValueError):
            replica_config.RirCatalog([object()])
        with self.assertRaises(ValueError):
            replica_config.validate_config({"device_presets": []})


if __name__ == "__main__":
    unittest.main()
