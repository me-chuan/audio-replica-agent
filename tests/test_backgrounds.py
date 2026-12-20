import tempfile
import unittest
from pathlib import Path

from audio_replica import backgrounds
from audio_replica.replica_config import BackgroundCatalog


def target_tags(*, singing=False, music=False, noise=None):
    events = ["speech"]
    if music:
        events.append("music")
    if singing:
        events.append("singing")
    scene = {
        "speech_music_events": events,
        "music_present": bool(music or singing),
        "noise_composition": noise or [],
        "external_noise_type": [],
    }
    return {"sound_field_scene": scene}


class BackgroundPolicyTests(unittest.TestCase):
    def test_singing_requires_explicit_target_singing(self):
        self.assertFalse(backgrounds.target_allows_singing(target_tags(music=True)))
        self.assertTrue(backgrounds.target_allows_singing(target_tags(singing=True)))
        self.assertNotIn(
            "singing", backgrounds.allowed_background_categories(target_tags(music=True))
        )
        self.assertIn(
            "singing", backgrounds.allowed_background_categories(target_tags(singing=True))
        )
        self.assertNotIn("speech", backgrounds.allowed_background_categories(target_tags(singing=True)))

    def test_default_category_is_music_or_ambient_without_singing(self):
        self.assertEqual(
            backgrounds.select_background_category(target_tags(music=True)), "music"
        )
        self.assertEqual(
            backgrounds.select_background_category(target_tags(noise=["nature"])),
            "nature",
        )
        self.assertEqual(
            backgrounds.select_background_category(target_tags(singing=True)), "singing"
        )

    def test_requested_singing_rejected_without_target_singing(self):
        entries = [
            {"id": "music/a", "path": "/tmp/music-a.wav", "category": "music"},
            {"id": "singing/a", "path": "/tmp/singing-a.wav", "category": "singing"},
        ]
        with self.assertRaisesRegex(backgrounds.BackgroundPolicyError, "singing"):
            backgrounds.choose_background(
                entries, target_tags(music=True), category="singing"
            )
        with self.assertRaises(backgrounds.BackgroundPolicyError,):
            backgrounds.choose_background(
                entries, target_tags(music=True), asset="singing/a"
            )
        with self.assertRaises(backgrounds.BackgroundPolicyError):
            backgrounds.choose_background(
                entries, target_tags(music=True), category="speech"
            )

    def test_explicit_singing_prefers_low_interference(self):
        entries = [
            {
                "id": "singing/high",
                "path": "/tmp/singing-high.wav",
                "category": "singing",
                "interference": "high",
            },
            {
                "id": "singing/low",
                "path": "/tmp/singing-low.wav",
                "category": "singing",
                "interference": "low",
            },
            {
                "id": "singing/mid",
                "path": "/tmp/singing-mid.wav",
                "category": "singing",
                "interference_score": 0.4,
            },
        ]
        chosen = backgrounds.choose_background(
            entries,
            target_tags(singing=True),
            category="singing",
            seed_key="case-1",
        )
        self.assertEqual(chosen["id"], "singing/low")
        self.assertEqual(chosen["category"], "singing")
        self.assertTrue(chosen["low_interference"])
        self.assertEqual(chosen["selection_reason"], "low_interference_singing")

    def test_preferred_singing_list_overrides_tie(self):
        entries = [
            {"id": "singing/a", "path": "/tmp/a.wav", "category": "singing"},
            {"id": "singing/b", "path": "/tmp/b.wav", "category": "singing"},
        ]
        chosen = backgrounds.choose_background(
            entries,
            target_tags(singing=True),
            category="singing",
            preferred_singing=["singing/b"],
            seed_key="case-1",
        )
        self.assertEqual(chosen["id"], "singing/b")

    def test_asset_selection_and_category_mismatch(self):
        entries = [
            {"id": "music/a", "path": "/tmp/a.wav", "category": "music"},
            {"id": "music/b", "path": "/tmp/b.wav", "category": "music"},
        ]
        self.assertEqual(
            backgrounds.choose_background(entries, target_tags(), asset=1)["id"],
            "music/b",
        )
        self.assertEqual(
            backgrounds.choose_background(entries, target_tags(), asset="music/a")["id"],
            "music/a",
        )
        with self.assertRaises(backgrounds.BackgroundPolicyError):
            backgrounds.choose_background(
                entries, target_tags(), category="formless", asset="music/a"
            )
        with self.assertRaises(ValueError):
            backgrounds.choose_background(entries, target_tags(), asset=99)

    def test_catalog_from_directory_and_policy_validation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "music").mkdir()
            (root / "singing").mkdir()
            music_file = root / "music" / "bed.wav"
            singing_file = root / "singing" / "vocal.wav"
            music_file.write_bytes(b"RIFF-music")
            singing_file.write_bytes(b"RIFF-singing")
            catalog = BackgroundCatalog(
                [], root=root, preferred_singing=["singing/vocal"]
            )
            chosen = catalog.select(
                target_tags(music=True), category="music", seed_key="x"
            )
            self.assertEqual(chosen["category"], "music")
            self.assertTrue(chosen["path"].endswith("bed.wav"))
            with self.assertRaises(backgrounds.BackgroundPolicyError):
                catalog.select(target_tags(music=True), category="singing")
            singing = catalog.select(target_tags(singing=True), category="singing")
            self.assertEqual(singing["category"], "singing")
            self.assertTrue(singing["low_interference"])
            with self.assertRaises(backgrounds.BackgroundPolicyError):
                catalog.validate_policy(
                    {"id": "singing/vocal", "path": str(singing_file), "category": "singing"},
                    target_tags(music=True),
                )


if __name__ == "__main__":
    unittest.main()
