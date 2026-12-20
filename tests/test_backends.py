import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from audio_replica import backends


def completion_response(content):
    response = mock.MagicMock()
    payload = {"choices": [{"message": {"content": content}}]}
    response.__enter__.return_value.read.return_value = json.dumps(payload).encode("utf-8")
    return response


class DeepSeekTests(unittest.TestCase):
    def make_client(self):
        return backends.DeepSeek({"deepseek_url": "http://local.invalid/chat", "model": "test-model", "deepseek_timeout": 5})
    def test_missing_api_key_raises(self):
        client = self.make_client()
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "DEEPSEEK_API_KEY"):
                client("revision", {"value": 1})
    def test_revision_success_parses_fenced_json_and_auth(self):
        content = "```json\n{\"accept\": true, \"stop\": false, \"reason\": \"ok\"}\n```"
        response = completion_response(content)
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "unit-test-placeholder"}), mock.patch.object(backends.urllib_request, "urlopen", return_value=response) as urlopen_patch:
            result = self.make_client()("revision", {"candidate": "x"})
        self.assertEqual(result, {"accept": True, "stop": False, "reason": "ok"})
        request_object = urlopen_patch.call_args.args[0]
        self.assertEqual(request_object.get_header("Authorization"), "Bearer unit-test-placeholder")
        self.assertEqual(urlopen_patch.call_args.kwargs["timeout"], 5.0)
    def test_planner_invalid_action_raises(self):
        response = completion_response("{\"action\": \"dance\"}")
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "unit-test-placeholder"}), mock.patch.object(backends.urllib_request, "urlopen", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "invalid action"):
                self.make_client()("planner", {})
    def test_http_error_becomes_runtime_error(self):
        http_error = backends.urllib_error.HTTPError("http://local.invalid/chat", 500, "boom", {}, io.BytesIO(b"bad gateway"))
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "unit-test-placeholder"}), mock.patch.object(backends.urllib_request, "urlopen", side_effect=http_error):
            with self.assertRaisesRegex(RuntimeError, "HTTP error 500"):
                self.make_client()("reasoner", {})


class SureTaggerTests(unittest.TestCase):
    def make_tagger(self, temp_root):
        return backends.SureTagger({"tagger_command": ["tagger"], "tagger_timeout": 5}, temp_root)
    @staticmethod
    def write_single_row(command, **kwargs):
        output_path = Path(command[command.index("--output-jsonl") + 1])
        output_path.write_text(json.dumps({"speaker": {"segments": []}}) + "\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    def test_missing_audio_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as temp_root:
            with self.assertRaises(FileNotFoundError):
                self.make_tagger(temp_root)(Path(temp_root) / "missing.wav")
    def test_success_then_cache_hit(self):
        with tempfile.TemporaryDirectory() as temp_root:
            audio_path = Path(temp_root) / "sample.wav"
            audio_path.write_bytes(b"audible-pcm")
            tagger = self.make_tagger(temp_root)
            with mock.patch.object(backends.subprocess, "run", side_effect=self.write_single_row) as run_patch:
                first = tagger(audio_path, groups=["speaker", "unknown-group"])
                second = tagger(audio_path, groups="speaker")
            self.assertEqual(first, {"speaker": {"segments": []}})
            self.assertEqual(second, first)
            self.assertEqual(run_patch.call_count, 1)
    def test_nonzero_exit_raises_runtime_error(self):
        with tempfile.TemporaryDirectory() as temp_root:
            audio_path = Path(temp_root) / "sample.wav"
            audio_path.write_bytes(b"audible-pcm")
            completed = SimpleNamespace(returncode=2, stdout="", stderr="bad tagger")
            with mock.patch.object(backends.subprocess, "run", return_value=completed):
                with self.assertRaisesRegex(RuntimeError, "exit code 2"):
                    self.make_tagger(temp_root)(audio_path)
    def test_multiple_output_rows_rejected(self):
        with tempfile.TemporaryDirectory() as temp_root:
            audio_path = Path(temp_root) / "sample.wav"
            audio_path.write_bytes(b"audible-pcm")
            def write_two_rows(command, **kwargs):
                output_path = Path(command[command.index("--output-jsonl") + 1])
                output_path.write_text("{}\n{}\n", encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            with mock.patch.object(backends.subprocess, "run", side_effect=write_two_rows):
                with self.assertRaisesRegex(RuntimeError, "exactly one JSONL row"):
                    self.make_tagger(temp_root)(audio_path)


if __name__ == "__main__":
    unittest.main()
