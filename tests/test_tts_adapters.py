import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from audio_replica.tts_adapters import (
    DotsEditAdapter,
    DotsEditUnavailableError,
    DotsTtsAdapter,
    DotsTtsUnavailableError,
    VoiceDesignAdapter,
    VoiceDesignUnavailableError,
)


def make_model(root, model_type="voice_design"):
    model = root / "model"
    model.mkdir(parents=True)
    (model / "config.json").write_text(
        json.dumps({"tts_model_type": model_type}), encoding="utf-8"
    )
    (model / "model.safetensors").write_bytes(b"weights")
    return model


def make_script(path, body):
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class VoiceDesignAdapterTests(unittest.TestCase):
    def test_missing_model_or_command_fails_clearly(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            adapter = VoiceDesignAdapter(
                {
                    "command": ["/bin/true"],
                    "model": str(root / "missing-model"),
                    "probe_command": ["true"],
                }
            )
            status = adapter.availability()
            self.assertFalse(status["available"])
            self.assertIn("model directory not found", status["reason"])
            with self.assertRaisesRegex(VoiceDesignUnavailableError, "VoiceDesign unavailable"):
                adapter.require_available()

            adapter_no_command = VoiceDesignAdapter({"enabled": True, "model": str(root / "missing")})
            status = adapter_no_command.availability()
            self.assertFalse(status["available"])
            with self.assertRaises(VoiceDesignUnavailableError):
                adapter_no_command.require_available()

    def test_wrong_model_type_and_failed_probe_are_unavailable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            model = make_model(root, model_type="base")
            adapter = VoiceDesignAdapter(
                {
                    "command": ["/bin/true"],
                    "model": str(model),
                    "probe_command": ["true"],
                }
            )
            status = adapter.availability()
            self.assertFalse(status["available"])
            self.assertIn("not a VoiceDesign", status["reason"])

            model_design = make_model(root / "vd", model_type="voice_design")
            failing = VoiceDesignAdapter(
                {
                    "command": ["/bin/true"],
                    "model": str(model_design),
                    "probe_command": ["false"],
                }
            )
            status = failing.availability()
            self.assertFalse(status["available"])
            self.assertIn("runtime probe failed", status["reason"])

    def test_available_adapter_generates_with_cli_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            model = make_model(root)
            script = make_script(
                root / "fake_vd.py",
                """
import argparse
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--model")
parser.add_argument("--text")
parser.add_argument("--instruct")
parser.add_argument("--language")
parser.add_argument("--seed")
parser.add_argument("--output")
args = parser.parse_args()
assert args.text == "hello"
assert args.instruct == "calm narrator"
assert args.language == "English"
assert args.seed == "7"
Path(args.output).write_bytes(b"RIFF-fake-voice-design")
""",
            )
            output = root / "out.wav"
            adapter = VoiceDesignAdapter(
                {
                    "command": [sys.executable, str(script)],
                    "model": str(model),
                    "probe_command": ["true"],
                    "pass_model": True,
                }
            )
            self.assertTrue(adapter.availability()["available"])
            result = adapter.generate(
                "hello",
                "calm narrator",
                output=output,
                language="English",
                seed=7,
            )
            self.assertTrue(output.is_file())
            self.assertEqual(result["output"], str(output))
            self.assertEqual(result["sha256"], result["sha256"])
            self.assertIn("sha256", result)


class DotsAdapterTests(unittest.TestCase):
    def write_json_command_script(self, root, log_path):
        return make_script(
            root / "fake_dots.py",
            f"""
import json, sys
from pathlib import Path
payload = json.load(sys.stdin)
Path({str(log_path)!r}).write_text(json.dumps(payload), encoding="utf-8")
Path(payload["output"]).write_bytes(b"RIFF-fake")
""",
        )

    def test_tts_availability_missing_model_and_command_success(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            missing = DotsTtsAdapter(
                {
                    "model": str(root / "missing-model"),
                    "dots_tts_src": str(root / "missing-src"),
                    "python": sys.executable,
                }
            )
            self.assertFalse(missing.availability()["available"])
            with self.assertRaisesRegex(DotsTtsUnavailableError, "dots.tts unavailable"):
                missing.require_available()

            log_path = root / "tts_payload.json"
            script = self.write_json_command_script(root, log_path)
            output = root / "tts.wav"
            adapter = DotsTtsAdapter({"command": [sys.executable, str(script)]})
            self.assertTrue(adapter.availability()["available"])
            result = adapter.generate(
                "hello",
                prompt_audio="/tmp/voice.wav",
                prompt_text="ref text",
                output=output,
                seed=11,
                num_steps=6,
            )
            self.assertTrue(output.is_file())
            self.assertEqual(result["mode"], "command")
            payload = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["text"], "hello")
            self.assertEqual(payload["prompt_audio"], "/tmp/voice.wav")
            self.assertEqual(payload["prompt_text"], "ref text")
            self.assertEqual(payload["seed"], 11)
            self.assertEqual(payload["num_steps"], 6)

    def test_edit_availability_and_command_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            missing = DotsEditAdapter(
                {
                    "model": str(root / "missing-edit-model"),
                    "dots_tts_src": str(root / "missing-src"),
                    "python": sys.executable,
                }
            )
            self.assertFalse(missing.availability()["available"])
            with self.assertRaisesRegex(DotsEditUnavailableError, "dots.tts.edit unavailable"):
                missing.require_available()

            source = root / "source.wav"
            source.write_bytes(b"RIFF-source")
            output = root / "edited.wav"
            log_path = root / "edit_payload.json"
            script = self.write_json_command_script(root, log_path)
            adapter = DotsEditAdapter({"command": [sys.executable, str(script)]})
            result = adapter.edit(
                source,
                '<emo desc="calm">hello</emo>',
                output=output,
                source_text="hello",
                target_text="hello",
                seed=5,
                num_steps=8,
            )
            self.assertTrue(output.is_file())
            self.assertEqual(result["mode"], "command")
            payload = json.loads(log_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["input"], str(source))
            self.assertEqual(payload["instruction"], '<emo desc="calm">hello</emo>')
            self.assertEqual(payload["source_text"], "hello")
            self.assertEqual(payload["target_text"], "hello")
            self.assertEqual(payload["seed"], 5)
            self.assertEqual(payload["num_steps"], 8)
            with self.assertRaises(ValueError):
                adapter.edit(source, "", output=output)


if __name__ == "__main__":
    unittest.main()
