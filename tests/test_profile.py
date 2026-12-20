import unittest

from audio_replica import profile


def build_tags(gender="male", pitch="low", volume="variable", band="fast", snr=20.0):
    return {
        "audio_quality": {"snr_db": snr, "dnsmos_sig": 3.5},
        "basic_acoustic": {"duration_sec": 4.0, "nonspeech_ratio": 0.2},
        "room_acoustic": {"rt60_sec": 0.3, "c50_db": 12.0},
        "speaker": {
            "speaker_count": 1,
            "overlap_ratio": 0.0,
            "profiles": [{
                "speaker_id": "speaker_1",
                "gender": gender,
                "pitch": pitch,
                "speaker_volume": volume,
                "speech_rate": {"band": band, "unit": "word_per_min", "value": 180.0},
            }],
        },
        "language_content": {
            "asr_transcript": "hello world",
            "word_count": 2,
            "filler": 0,
            "punctuation": {"punctuation_count": 1},
        },
        "sound_field_scene": {
            "music_present": False,
            "silence_segments": [{"start_sec": 0.0, "end_sec": 0.5}],
            "external_noise_type": {"traffic": True, "wind": False},
            "noise_composition": ["traffic"],
        },
        "deterministic_derived": {"filler_ratio": 0.0},
    }


class ProfileTests(unittest.TestCase):
    def test_normalize_profiles_and_fields(self):
        result = profile.normalize(build_tags())
        self.assertEqual(result["gender"], "male")
        self.assertEqual(result["speaker_volume"], "variable")
        self.assertEqual(result["speech_rate_wpm"], 180.0)
        self.assertEqual(result["speech_rate_band"], "fast")
        self.assertEqual(result["speaker_count"], 1)
        self.assertEqual(result["snr_db"], 20.0)
        self.assertEqual(result["rt60_sec"], 0.3)
        self.assertEqual(result["c50_db"], 12.0)
        self.assertEqual(result["dnsmos_sig"], 3.5)
        self.assertEqual(result["asr_transcript"], "hello world")
        self.assertEqual(result["silence_segments"], [{"start_sec": 0.0, "end_sec": 0.5}])
        self.assertEqual(result["profiles"][0]["speaker_id"], "speaker_1")
        self.assertEqual(result["external_noise_type"], ["traffic"])
        self.assertEqual(result["leading_silence_sec"], 0.5)
        self.assertEqual(result["trailing_silence_sec"], 0.0)
        self.assertEqual(result["internal_silence_sec"], 0.0)
        self.assertEqual(result["max_internal_pause_sec"], 0.0)
        self.assertEqual(result["internal_pause_count"], 0)

    def test_silence_segments_preprocessed_into_pause_features(self):
        tags = build_tags()
        tags["sound_field_scene"]["silence_segments"] = [
            {"start_sec": 0.0, "end_sec": 0.6},
            {"start_sec": 1.5, "end_sec": 2.2},
            {"start_sec": 2.8, "end_sec": 3.0},
            {"start_sec": 3.7, "end_sec": 4.0},
        ]
        result = profile.normalize(tags)
        self.assertAlmostEqual(result["leading_silence_sec"], 0.6)
        self.assertAlmostEqual(result["trailing_silence_sec"], 0.3)
        self.assertAlmostEqual(result["internal_silence_sec"], 0.9)
        self.assertAlmostEqual(result["max_internal_pause_sec"], 0.7)
        self.assertEqual(result["internal_pause_count"], 2)
        missing_duration = build_tags()
        missing_duration["basic_acoustic"].pop("duration_sec")
        normalized = profile.normalize(missing_duration)
        self.assertIsNone(normalized["leading_silence_sec"])
        self.assertIsNone(normalized["trailing_silence_sec"])

    def test_missing_and_conflicting_labels_are_preserved(self):
        missing = profile.normalize({})
        self.assertIsNone(missing["gender"])
        self.assertIsNone(missing["speaker_count"])
        self.assertIsNone(missing["overlap_ratio"])
        self.assertIsNone(missing["silence_segments"])
        self.assertIsNone(missing["profiles"])
        raw = {
            "speaker": {"profiles": [
                {"speaker_id": "speaker_1", "gender": "male", "pitch": "low"},
                {"speaker_id": "speaker_2", "gender": "female", "pitch": "high"},
            ]},
            "sound_field_scene": {
                "external_noise_type": {"traffic": True, "music": True},
                "noise_composition": {},
            },
        }
        result = profile.normalize(raw)
        self.assertEqual(result["gender"], "male")
        self.assertEqual(len(result["profiles"]), 2)
        self.assertEqual(result["profiles"][1]["gender"], "female")
        self.assertEqual(result["external_noise_type"], ["music", "traffic"])
        self.assertEqual(result["noise_composition"], [])
        self.assertIsNone(result["music_present"])

    def test_rank_voices_uses_speaker_labels_and_stable_ids(self):
        target = build_tags()
        pool = [
            {"id": "voice_b", "wav": "b.wav", "tags": build_tags()},
            {"id": "voice_a", "wav": "a.wav", "tags": build_tags(), "transcript": "other"},
            {"id": "voice_c", "wav": "c.wav", "tags": build_tags(gender="female")},
            {"id": "voice_d", "wav": "d.wav", "tags": {}},
        ]
        ranked = profile.rank_voices(target, pool)
        self.assertEqual([entry["id"] for entry in ranked], ["voice_a", "voice_b", "voice_d", "voice_c"])
        self.assertIs(ranked[0], pool[1])

    def test_compare_instance_missing_is_not_zero(self):
        target = build_tags(snr=20.0)
        candidate = build_tags(snr=23.0)
        candidate["sound_field_scene"]["music_present"] = True
        result = profile.compare(target, candidate, "instance")
        self.assertEqual(result["snr_db"], 3.0)
        self.assertFalse(result["music_present"])
        self.assertIn("asr_transcript", result["fields"])
        self.assertIn("silence_segments", result["fields"])
        missing = profile.compare({}, build_tags(), "instance")
        self.assertIsNone(missing["deltas"]["snr_db"])
        self.assertIsNone(missing["fields"]["snr_db"]["match"])
        self.assertEqual(missing["fields"]["snr_db"]["status"], "missing")

    def test_distribution_ignores_words_and_timing(self):
        target = build_tags()
        candidate = build_tags()
        candidate["language_content"]["asr_transcript"] = "completely different words"
        candidate["sound_field_scene"]["silence_segments"] = [
            {"start_sec": 1.0, "end_sec": 2.5}
        ]
        result = profile.compare(target, candidate, "distribution")
        self.assertNotIn("asr_transcript", result["fields"])
        self.assertNotIn("silence_segments", result["deltas"])
        self.assertNotIn("leading_silence_sec", result["deltas"])
        self.assertIn("asr_transcript", result["ignored"])
        self.assertTrue(result["equal"])
        self.assertEqual(result["snr_db"], 0)

    def test_compare_profiles_per_speaker_and_invalid_mode(self):
        target = {"speaker": {"profiles": [
            {"speaker_id": "speaker_1", "gender": "male"},
            {"speaker_id": "speaker_2", "gender": "female"},
        ]}}
        candidate = {"speaker": {"profiles": [
            {"speaker_id": "speaker_2", "gender": "female"},
            {"speaker_id": "speaker_1", "gender": "male"},
        ]}}
        result = profile.compare(target, candidate, "instance")
        self.assertTrue(result["profiles"])
        self.assertEqual(len(result["fields"]["profiles"]["pairs"]), 2)
        with self.assertRaises(ValueError):
            profile.compare(target, candidate, "unknown")


if __name__ == "__main__":
    unittest.main()
