import tempfile
import unittest
from pathlib import Path

from audio_replica import backgrounds
from audio_replica.render import Renderer


class TestRenderValidation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.r = Renderer({"device_presets": ["cpu"], "pool": [{"id": "v"}], "backgrounds": ["bg.wav"]}, [], self.tmp.name)

    def test_idx_rejects_out_of_range_and_bad_type(self):
        for bad in (-1, 1, True, "0", 1.0):
            with self.assertRaises(ValueError):
                Renderer._idx(bad, 1, "x")

    def test_pool_voice_rejects_out_of_range_index(self):
        for bad in (-1, 1, 99):
            with self.assertRaises(ValueError):
                self.r._pool_voice(bad)

    def test_choice_rejects_untrusted_background_path(self):
        for bad in ("/etc/passwd", "../bg.wav", "bg.wav", 1, True):
            with self.assertRaises(ValueError):
                self.r._choice(bad, "backgrounds", "background")

    def test_device_rejects_bad_preset(self):
        for bad in ("gpu", "", None, 0):
            with self.assertRaises(ValueError):
                self.r._device({"device": bad})

    def test_resolve_voice_ref_supports_pool_and_voice_design_descriptors(self):
        renderer = Renderer(
            {
                "device_presets": ["cpu"],
                "pool": [{"id": "v", "wav": "/tmp/v.wav", "transcript": "t"}],
                "backgrounds": [],
            },
            [],
            self.tmp.name,
        )
        self.assertEqual(
            renderer._resolve_voice_ref({"kind": "pool_voice", "pool_ref": 0})["id"],
            "v",
        )
        with self.assertRaises(ValueError):
            renderer._resolve_voice_ref({"kind": "pool_voice", "pool_ref": 3})
        design = {"kind": "voice_design", "instruct": "calm narrator", "language": "English", "seed": 3}
        self.assertEqual(renderer._resolve_voice_ref(design), design)
        with self.assertRaises(ValueError):
            renderer._resolve_voice_ref({"kind": "voice_design", "instruct": ""})

    def test_background_policy_in_renderer(self):
        config = {
            "device_presets": ["cpu"],
            "pool": [],
            "backgrounds": [
                {"id": "music/a", "path": "/tmp/music-a.wav", "category": "music"},
                {
                    "id": "singing/low",
                    "path": "/tmp/singing-low.wav",
                    "category": "singing",
                    "low_interference": True,
                },
            ],
        }
        no_singing = {
            "sound_field_scene": {
                "speech_music_events": ["speech", "music"],
                "music_present": True,
            }
        }
        renderer = Renderer(config, [], self.tmp.name, target_tags=no_singing)
        with self.assertRaises(backgrounds.BackgroundPolicyError):
            renderer._background({"background": "singing"})
        self.assertEqual(
            renderer._background({"background": "music"})["path"],
            "/tmp/music-a.wav",
        )
        with self.assertRaises(backgrounds.BackgroundPolicyError):
            renderer._background({"background": "speech"})

        singing_target = {
            "sound_field_scene": {
                "speech_music_events": ["speech", "music", "singing"],
                "music_present": True,
            }
        }
        singing_renderer = Renderer(config, [], self.tmp.name, target_tags=singing_target)
        self.assertEqual(
            singing_renderer._background({"background": "singing"})["path"],
            "/tmp/singing-low.wav",
        )

    def test_audio_edit_requires_edit_command(self):
        with self.assertRaisesRegex(ValueError, "edit_command"):
            self.r._apply_audio_edits(
                Path(self.tmp.name) / "input.wav",
                [{"instruction": "<emo>hello</emo>"}],
                Path(self.tmp.name) / "candidate",
                "dry",
                [],
            )


if __name__ == "__main__":
    unittest.main()
