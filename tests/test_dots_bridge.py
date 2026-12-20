import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from audio_replica import dots_bridge


class RecordingRunner:
    def __init__(self, returncode=0, stderr="", error=None):
        self.calls = []
        self.returncode = returncode
        self.stderr = stderr
        self.error = error

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(command, self.returncode, "", self.stderr)


class DotsBridgeTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.input_audio = Path(self.temp_dir.name) / "input.wav"
        self.input_audio.write_bytes(b"RIFF")
        self.output_audio = Path(self.temp_dir.name) / "output.wav"

    def invoke(self, arguments, payload, runner):
        stream = io.StringIO(payload if isinstance(payload, str) else json.dumps(payload))
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            code = dots_bridge.main(arguments, stdin=stream, runner=runner)
        return code, captured.getvalue()

    def tts_payload(self):
        return {
            "text": "Hello world.",
            "prompt_audio": str(self.input_audio),
            "prompt_text": "Reference transcript.",
            "output": str(self.output_audio),
        }

    def edit_payload(self):
        return {
            "input": str(self.input_audio),
            "instruction": 'Hello <sub targ="brave">world</sub>.',
            "output": str(self.output_audio),
        }

    def test_tts_builds_documented_command(self):
        runner = RecordingRunner()
        code, stderr = self.invoke(["tts", "model-id"], self.tts_payload(), runner)
        self.assertEqual(code, 0, stderr)
        command, kwargs = runner.calls[0]
        expected = [
            "dots.tts", "--model-name-or-path", "model-id", "--text", "Hello world.",
            "--prompt-audio", str(self.input_audio), "--prompt-text", "Reference transcript.",
            "--output", str(self.output_audio),
        ]
        self.assertEqual(command, expected)
        self.assertFalse(kwargs["shell"])
        self.assertFalse(kwargs["check"])

    def test_edit_builds_documented_command(self):
        runner = RecordingRunner()
        code, stderr = self.invoke(["edit", "dots-studio/dots.tts.edit"], self.edit_payload(), runner)
        self.assertEqual(code, 0, stderr)
        command, kwargs = runner.calls[0]
        expected = [
            "dots.tts.edit", "--model-name-or-path", "dots-studio/dots.tts.edit",
            "--source-audio", str(self.input_audio),
            "--instruction", 'Hello <sub targ="brave">world</sub>.',
            "--output", str(self.output_audio),
        ]
        self.assertEqual(command, expected)
        self.assertFalse(kwargs["shell"])

    def test_required_fields_and_paths_are_validated(self):
        runner = RecordingRunner()
        payload = self.tts_payload()
        del payload["prompt_text"]
        code, stderr = self.invoke(["tts", "model"], payload, runner)
        self.assertEqual(code, 2)
        self.assertIn("prompt_text", stderr)
        payload = self.tts_payload()
        payload["prompt_audio"] = str(self.input_audio.with_name("missing.wav"))
        code, stderr = self.invoke(["tts", "model"], payload, runner)
        self.assertEqual(code, 2)
        self.assertIn("prompt_audio", stderr)
        payload = self.tts_payload()
        payload["output"] = self.temp_dir.name
        code, stderr = self.invoke(["tts", "model"], payload, runner)
        self.assertEqual(code, 2)
        self.assertIn("output", stderr)
        self.assertEqual(runner.calls, [])

    def test_edit_requires_existing_source_audio(self):
        runner = RecordingRunner()
        payload = self.edit_payload()
        payload["input"] = str(self.input_audio.with_name("missing.wav"))
        code, stderr = self.invoke(["edit", "model"], payload, runner)
        self.assertEqual(code, 2)
        self.assertIn("input", stderr)
        self.assertEqual(runner.calls, [])

    def test_invalid_json_is_rejected(self):
        runner = RecordingRunner()
        code, stderr = self.invoke(["tts", "model"], "{", runner)
        self.assertEqual(code, 2)
        self.assertIn("invalid JSON", stderr)
        self.assertEqual(runner.calls, [])

    def test_command_failures_are_reported(self):
        runner = RecordingRunner(returncode=3, stderr="synthesis failed")
        code, stderr = self.invoke(["tts", "model"], self.tts_payload(), runner)
        self.assertEqual(code, 1)
        self.assertIn("status 3", stderr)
        self.assertIn("synthesis failed", stderr)
        runner = RecordingRunner(error=FileNotFoundError("dots.tts"))
        code, stderr = self.invoke(["tts", "model"], self.tts_payload(), runner)
        self.assertEqual(code, 1)
        self.assertIn("command not found", stderr)

    def test_invalid_mode_is_rejected(self):
        runner = RecordingRunner()
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured), self.assertRaises(SystemExit) as raised:
            dots_bridge.main(["speak", "model"], stdin=io.StringIO("{}"), runner=runner)
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(runner.calls, [])


    def test_edit_optional_transcript_and_sampling_flags(self):
        runner = RecordingRunner()
        payload = self.edit_payload()
        payload.update(
            {
                "source_text": "Hello world.",
                "target_text": "Hello brave world.",
                "seed": 7,
                "num_steps": 12,
            }
        )
        code, stderr = self.invoke(["edit", "model"], payload, runner)
        self.assertEqual(code, 0, stderr)
        command, _kwargs = runner.calls[0]
        self.assertEqual(
            command,
            [
                "dots.tts.edit",
                "--model-name-or-path",
                "model",
                "--source-audio",
                str(self.input_audio),
                "--instruction",
                'Hello <sub targ="brave">world</sub>.',
                "--output",
                str(self.output_audio),
                "--source-text",
                "Hello world.",
                "--target-text",
                "Hello brave world.",
                "--seed",
                "7",
                "--num-steps",
                "12",
            ],
        )

    def test_optional_fields_validate_types(self):
        runner = RecordingRunner()
        payload = self.tts_payload()
        payload["seed"] = True
        code, stderr = self.invoke(["tts", "model"], payload, runner)
        self.assertEqual(code, 2)
        self.assertIn("seed", stderr)
        payload = self.tts_payload()
        payload["num_steps"] = 0
        code, stderr = self.invoke(["tts", "model"], payload, runner)
        self.assertEqual(code, 2)
        self.assertIn("num_steps", stderr)
        self.assertEqual(runner.calls, [])

    def test_run_returns_output_path(self):
        runner = RecordingRunner()
        result = dots_bridge.run("edit", "model", self.edit_payload(), runner=runner)
        self.assertEqual(result, self.output_audio)
        self.assertEqual(len(runner.calls), 1)
