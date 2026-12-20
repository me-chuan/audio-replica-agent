import unittest

from audio_replica import gates


def norm_text(**overrides):
    tags = {
        "speaker_count": 1,
        "profiles": [{"speaker_id": "speaker_1", "gender": "male"}],
        "duration_sec": 4.0,
        "asr_transcript": "hello world",
    }
    tags.update(overrides)
    return tags


class SpeakerRequirementTests(unittest.TestCase):
    def test_requires_count_and_one_known_gender_per_speaker(self):
        req = gates.speaker_requirement(norm_text())
        self.assertTrue(req["complete"])
        self.assertEqual(req["speaker_count"], 1)
        self.assertEqual(req["genders"], ["male"])

        missing = gates.speaker_requirement({})
        self.assertFalse(missing["complete"])
        self.assertIn("speaker_count", missing["missing"])
        self.assertIn("gender_composition", missing["missing"])

        missing_gender = gates.speaker_requirement(
            {
                "speaker_count": 2,
                "profiles": [
                    {"gender": "male"},
                    {"gender": None},
                ],
            }
        )
        self.assertFalse(missing_gender["complete"])
        self.assertIn("gender_missing", missing_gender["missing"])

        mismatch_count = gates.speaker_requirement(
            {
                "speaker_count": 2,
                "profiles": [{"gender": "male"}],
            }
        )
        self.assertFalse(mismatch_count["complete"])
        self.assertIn("profile_count_mismatch", mismatch_count["missing"])


class HardGateTests(unittest.TestCase):
    def evaluate(self, target, candidate, *, original=4.0, candidate_duration=4.0):
        return gates.evaluate_hard_gates(
            target,
            candidate,
            original_duration_sec=original,
            candidate_duration_sec=candidate_duration,
        )

    def test_speaker_count_and_gender_composition_match_order_independent(self):
        target = norm_text(
            speaker_count=2,
            profiles=[{"gender": "male"}, {"gender": "female"}],
        )
        candidate = norm_text(
            speaker_count=2,
            profiles=[{"gender": "female"}, {"gender": "male"}],
        )
        result = self.evaluate(target, candidate)
        self.assertTrue(result["passed"], result["failures"])
        self.assertEqual(result["gender_composition"]["target"], ["female", "male"])

    def test_speaker_count_mismatch_fails(self):
        target = norm_text()
        candidate = norm_text(
            speaker_count=2,
            profiles=[{"gender": "male"}, {"gender": "female"}],
        )
        result = self.evaluate(target, candidate)
        self.assertFalse(result["passed"])
        self.assertIn("speaker_count_mismatch", result["failures"])

    def test_gender_composition_mismatch_and_missing_labels_fail(self):
        target = norm_text(
            speaker_count=2,
            profiles=[{"gender": "male"}, {"gender": "female"}],
        )
        wrong_gender = norm_text(
            speaker_count=2,
            profiles=[{"gender": "male"}, {"gender": "male"}],
        )
        result = self.evaluate(target, wrong_gender)
        self.assertFalse(result["passed"])
        self.assertIn("gender_composition_mismatch", result["failures"])

        missing_candidate = norm_text(
            speaker_count=2,
            profiles=[{"gender": "male"}, {"gender": None}],
        )
        result = self.evaluate(target, missing_candidate)
        self.assertFalse(result["passed"])
        self.assertIn("missing_gender", result["failures"])

        missing_target = norm_text(profiles=None, speaker_count=1)
        result = self.evaluate(missing_target, norm_text())
        self.assertFalse(result["passed"])
        self.assertTrue(
            any(item.startswith("target_missing") for item in result["failures"])
        )

        missing_target_count = norm_text(speaker_count=None)
        result = self.evaluate(missing_target_count, norm_text())
        self.assertFalse(result["passed"])
        self.assertIn("target_missing_speaker_count", result["failures"])

    def test_duration_ratio_bounds_are_inclusive(self):
        target = norm_text()
        candidate = norm_text()
        for duration in (3.4, 4.0, 4.6):
            result = self.evaluate(target, candidate, original=4.0, candidate_duration=duration)
            self.assertTrue(result["duration_ratio"]["passed"], duration)
            self.assertTrue(result["passed"], result["failures"])
        for duration in (3.39, 4.61):
            result = self.evaluate(target, candidate, original=4.0, candidate_duration=duration)
            self.assertFalse(result["duration_ratio"]["passed"])
            self.assertIn("duration_ratio_out_of_range", result["failures"])

    def test_missing_durations_fail_closed(self):
        target = norm_text()
        result = self.evaluate(target, norm_text(), original=None)
        self.assertFalse(result["passed"])
        self.assertIn("missing_original_duration", result["failures"])
        result = self.evaluate(target, norm_text(), original=4.0, candidate_duration=None)
        self.assertFalse(result["passed"])
        self.assertIn("missing_candidate_duration", result["failures"])

    def test_duration_ratio_score_is_maximized_at_one(self):
        self.assertEqual(gates.duration_ratio_score(1.0), 1.0)
        self.assertGreater(
            gates.duration_ratio_score(0.95),
            gates.duration_ratio_score(0.85),
        )
        self.assertIsNone(gates.duration_ratio_score(None))


class SpeakerDiagnosisTests(unittest.TestCase):
    def test_background_attribution_when_dry_matches_but_mix_does_not(self):
        target = norm_text()
        dry = norm_text()
        mix = norm_text(
            speaker_count=2,
            profiles=[{"gender": "male"}, {"gender": "female"}],
        )
        result = gates.diagnose_speaker_source(target, dry, mix)
        self.assertEqual(result["source"], "background")

    def test_tts_attribution_when_dry_already_mismatches(self):
        target = norm_text()
        dry = norm_text(
            profiles=[{"gender": "female"}],
        )
        mix = norm_text(
            profiles=[{"gender": "female"}],
        )
        result = gates.diagnose_speaker_source(target, dry, mix)
        self.assertEqual(result["source"], "tts")

    def test_combined_tts_and_background_attribution(self):
        target = norm_text()
        dry = norm_text(profiles=[{"gender": "female"}])
        mix = norm_text(
            speaker_count=2,
            profiles=[{"gender": "female"}, {"gender": "female"}],
        )
        result = gates.diagnose_speaker_source(target, dry, mix)
        self.assertEqual(result["source"], "tts+background")

    def test_missing_dry_labels_marked_unknown(self):
        target = norm_text()
        dry = {"profiles": [{"gender": None}]}
        mix = norm_text()
        result = gates.diagnose_speaker_source(target, dry, mix)
        self.assertEqual(result["source"], "unknown")


class DrySpeakerPrecheckTests(unittest.TestCase):
    def test_match_passes(self):
        target = {
            "speaker_count": 2,
            "profiles": [{"gender": "male"}, {"gender": "female"}],
        }
        dry = {
            "speaker_count": 2,
            "profiles": [{"gender": "female"}, {"gender": "male"}],
        }
        result = gates.dry_speaker_precheck(target, dry)
        self.assertTrue(result["enforced"])
        self.assertTrue(result["passed"])
        self.assertEqual(result["failures"], [])

    def test_count_and_gender_mismatches_fail(self):
        target = {
            "speaker_count": 2,
            "profiles": [{"gender": "male"}, {"gender": "female"}],
        }
        single = norm_text()
        result = gates.dry_speaker_precheck(target, single)
        self.assertTrue(result["enforced"])
        self.assertFalse(result["passed"])
        self.assertIn("dry_speaker_count_mismatch", result["failures"])
        two_male = {
            "speaker_count": 2,
            "profiles": [{"gender": "male"}, {"gender": "male"}],
        }
        result = gates.dry_speaker_precheck(target, two_male)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failures"], ["dry_gender_composition_mismatch"])

    def test_missing_dry_labels_fail_closed(self):
        result = gates.dry_speaker_precheck(norm_text(), {})
        self.assertTrue(result["enforced"])
        self.assertFalse(result["passed"])
        self.assertIn("dry_missing_speaker_count", result["failures"])

    def test_incomplete_target_is_not_enforced(self):
        result = gates.dry_speaker_precheck({}, norm_text())
        self.assertFalse(result["enforced"])
        self.assertTrue(result["passed"])


class PauseGateTests(unittest.TestCase):
    def values(self, leading=1.0, trailing=1.0, internal=0.5, max_internal=0.5):
        return {
            "leading_silence_sec": leading,
            "trailing_silence_sec": trailing,
            "internal_silence_sec": internal,
            "max_internal_pause_sec": max_internal,
        }

    def test_matching_pause_profile_passes(self):
        result = gates.evaluate_pause_gate(self.values(), self.values(trailing=1.2))
        self.assertTrue(result["evaluated"])
        self.assertTrue(result["soft"])
        self.assertFalse(result["hard_gate"])
        self.assertTrue(result["passed"])
        self.assertEqual(result["failures"], [])
        self.assertAlmostEqual(result["deltas"]["trailing_silence_sec"], 0.2)

    def test_trailing_padding_and_internal_pause_mismatches_fail_softly(self):
        target = self.values(
            leading=0.5, trailing=1.0, internal=1.0, max_internal=1.0
        )
        candidate = self.values(leading=0.2, trailing=3.2, internal=0.0, max_internal=0.0)
        result = gates.evaluate_pause_gate(target, candidate)
        self.assertTrue(result["evaluated"])
        self.assertFalse(result["passed"])
        self.assertIn("trailing_silence_mismatch", result["failures"])
        self.assertIn("internal_silence_mismatch", result["failures"])
        self.assertIn("max_internal_pause_mismatch", result["failures"])
        self.assertNotIn("leading_silence_sec_mismatch", result["failures"])

    def test_missing_silence_labels_leave_gate_unevaluated(self):
        result = gates.evaluate_pause_gate({}, self.values())
        self.assertFalse(result["evaluated"])
        self.assertIsNone(result["passed"])
        self.assertEqual(result["failures"], [])
        self.assertIn("target_leading_silence_sec", result["missing"])


if __name__ == "__main__":
    unittest.main()
