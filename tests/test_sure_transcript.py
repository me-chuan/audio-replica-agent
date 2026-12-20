import unittest

from audio_replica.profile import normalize


class TranscriptPriorityTest(unittest.TestCase):
    def test_speaker_transcript_takes_priority(self):
        norm = normalize({
            "speaker": {"asr_transcript": "Welcome to the evening news."},
            "language_content": {"asr_transcript": "A different sentence."},
        })
        self.assertEqual(norm["asr_transcript"], "Welcome to the evening news.")

    def test_language_content_fallback_remains(self):
        norm = normalize({
            "language_content": {"asr_transcript": "Fallback sentence."},
        })
        self.assertEqual(norm["asr_transcript"], "Fallback sentence.")


if __name__ == "__main__":
    unittest.main()
