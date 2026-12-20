import json, subprocess, tempfile, threading, time, unittest, wave
from pathlib import Path
from unittest import mock
from audio_replica.live_decisions import ClaudeDeepSeek as CLAUDE_CLASS
from audio_replica.live_tags import BatchedSure as BATCHED_SURE_CLASS
from audio_replica.prepare_live import check_assets

def invoke(agent, role, context, decision, model_name="deepseek-flash"):
    payload = {"is_error": False, "result": json.dumps(decision), "modelUsage": {model_name: {"inputTokens": 4}}, "usage": {"input_tokens": 4}}
    completed = subprocess.CompletedProcess(["claude"], 0, stdout=json.dumps(payload), stderr="")
    with mock.patch("subprocess.run", return_value=completed) as mocked_run: answer = agent(role, context)
    return answer, mocked_run

def write_asset(root, name, content):
    path = root / name; path.write_bytes(content); return str(path)

def make_case(asset_paths, source_path, index):
    return {
        "source": {"audio": source_path},
        "voice": {"wav": asset_paths[f"voice_{index}"]},
        "rir": {"path": asset_paths[f"rir_{index}"]},
        "bg_asset": {"path": asset_paths[f"bg_{index}"]},
    }

class ClaudeDeepSeekTests(unittest.TestCase):
    def assert_payload_rejected(self, agent, role, context, decision, model_name="deepseek-flash"):
        with self.assertRaises(ValueError): invoke(agent, role, context, decision, model_name)
        recorded = agent.trace[-1]
        self.assertEqual((recorded["error"], recorded["error_type"]), ("decision_failed", "ValueError"))
    def test_baseline_prompt_trace_and_filtering(self):
        decision = {"accept": True, "stop": False, "reason": "baseline valid"}
        context = {"id": "baseline", "tags": {"snr_db": 12.5, "pitch": "low", "speaker_count": 2, "gender": "female", "text": "SECRET_TEXT", "transcript": "SECRET_TRANSCRIPT", "audio": {"path": "/tmp/secret.wav"}, "keys": ["SECRET_KEY"]}, "target_tags": {"snr_db": 14.0}, "recipe": {"device": "clean", "snr_db": 12, "snr_offset_db": 0, "text": "drop"}}
        agent = CLAUDE_CLASS({})
        answer, mocked_run = invoke(agent, "revision", context, decision)
        self.assertEqual(answer, decision)
        command = mocked_run.call_args[0][0]; prompt = command[command.index("--system-prompt") + 1]
        self.assertIn("Revision baseline:", prompt); self.assertIn("deepseek-flash", command)
        evidence = json.loads(mocked_run.call_args.kwargs["input"]); tags = evidence["tags"]
        self.assertTrue(all(hidden not in tags for hidden in ("text", "transcript", "audio", "keys")))
        self.assertEqual((tags["snr_db"], tags["speaker_count"]), (12.5, 2))
        self.assertEqual(tags["pitch"], "low")
        self.assertEqual(evidence["recipe"], {"device": "clean", "snr_db": 12, "snr_offset_db": 0})
        recorded = agent.trace[-1]
        self.assertEqual((recorded["role"], recorded["model"], recorded["decision"], recorded["model_usage"]), ("revision", "deepseek-flash", decision, {"deepseek-flash": {"inputTokens": 4}}))
    def test_rejects_wrong_model(self):
        self.assert_payload_rejected(CLAUDE_CLASS({}), "revision", {}, {"accept": True, "stop": False, "reason": "ok"}, model_name="other-model")
    def test_rejects_arbitrary_planner_field(self):
        self.assert_payload_rejected(CLAUDE_CLASS({}), "planner", {}, {"action": "edit", "changes": {"arbitrary": 1}})
    def test_rejects_invalid_planner_values(self):
        invalid_changes = ({"device": "heavy"}, {"snr_db": 41}, {"snr_offset_db": -13}, {"snr_db": True})
        for changes in invalid_changes:
            with self.subTest(changes=changes):
                self.assert_payload_rejected(CLAUDE_CLASS({}), "planner", {}, {"action": "edit", "changes": changes})
    def test_accepts_safe_planner_edits(self):
        decision = {"action": "edit", "changes": {"device": "phone", "snr_db": 5.0, "snr_offset_db": -2}}
        agent = CLAUDE_CLASS({}); answer, mocked_run = invoke(agent, "planner", {}, decision)
        self.assertEqual(answer, decision)
        self.assertEqual(agent.trace[-1]["decision"], decision)
        self.assertEqual(mocked_run.call_args[0][0][0], "claude")

    def test_accepts_new_structured_planner_operations(self):
        decision = {
            "action": "edit",
            "base_id": "best",
            "operations": [
                {"type": "reselect_speaker", "speaker": 0, "voice_id": "voice-male"},
                {"type": "add_speaker", "voice_index": 1, "turns": [{"text": "hello there", "speaker": 1}]},
                {"type": "arrange_turns", "split_turns": [{"index": 0, "at_word": 2, "speaker": 1}]},
                {"type": "select_rir", "rir": "room-a"},
                {"type": "select_background", "category": "music"},
                {"type": "edit_audio", "instruction": "emotion:calm"},
                {"type": "voice_design", "speaker": 0, "instruct": "calm narrator"},
                {"type": "remove_speaker", "speaker": 1},
            ],
            "reason": "layered repair",
        }
        agent = CLAUDE_CLASS({})
        answer, mocked_run = invoke(agent, "planner", {"capabilities": {}}, decision)
        self.assertEqual(answer["action"], "edit")
        self.assertEqual(answer["base_id"], "best")
        self.assertEqual(len(answer["operations"]), 8)
        self.assertEqual(agent.trace[-1]["decision"], answer)
        prompt = mocked_run.call_args[0][0][mocked_run.call_args[0][0].index("--system-prompt") + 1]
        for token in ("reselect_speaker", "voice_design", "add_speaker", "remove_speaker", "arrange_turns", "edit_audio", "select_rir", "select_background", "base_id", "singing", "hard gate"):
            self.assertIn(token, prompt)

    def test_atomic_planner_action_normalizes(self):
        decision = {"action": "select_rir", "rir": 0}
        agent = CLAUDE_CLASS({})
        answer, _ = invoke(agent, "planner", {}, decision)
        self.assertEqual(answer, {"action": "edit", "operations": [{"type": "select_rir", "rir": 0}]})

    def test_rejects_invalid_new_operations(self):
        invalid = [
            {"action": "edit", "operations": [{"type": "unknown"}]},
            {"action": "edit", "operations": [{"type": "select_background", "category": "speech"}]},
            {"action": "edit", "operations": [{"type": "select_rir"}]},
            {"action": "edit", "operations": [{"type": "reselect_speaker", "voice_id": "a", "voice_index": 0}]},
            {"action": "edit", "operations": [{"type": "edit_audio", "instruction": ""}]},
            {"action": "edit", "operations": [{"type": "voice_design", "instruct": ""}]},
            {"action": "edit", "operations": [{"type": "arrange_turns", "split_turns": [{"index": 0, "at_word": 0}]}]},
        ]
        for decision in invalid:
            with self.subTest(decision=decision):
                self.assert_payload_rejected(CLAUDE_CLASS({}), "planner", {}, decision)

    def test_evidence_exposes_gates_scores_diagnostics_without_paths_or_transcripts(self):
        decision = {"accept": False, "stop": False, "reason": "inspect"}
        context = {
            "id": "rev_1",
            "tags": {
                "snr_db": 10.0,
                "speaker_count": 1,
                "profiles": [{"speaker_id": "s1", "gender": "male"}],
                "asr_transcript": "SECRET_TRANSCRIPT",
            },
            "target_tags": {
                "snr_db": 12.0,
                "speaker_count": 1,
                "profiles": [{"speaker_id": "s1", "gender": "male"}],
            },
            "recipe": {
                "device": "clean",
                "snr_db": 12.0,
                "snr_offset_db": 0.0,
                "voices": [{"id": "v1", "wav": "/secret/voice.wav", "transcript": "SECRET"}],
                "turns": [{"text": "SECRET_TEXT", "speaker": 0, "rate": 1.0}],
                "rir": {"id": "room-a", "path": "/secret/rir.wav"},
                "background": {"id": "music/a", "category": "music", "path": "/secret/bg.wav"},
                "audio_edits": [{"instruction": "<emo>keep</emo>", "source": "dry", "source_text": "SECRET"}],
            },
            "hard_gates": {
                "passed": False,
                "failures": ["speaker_count_mismatch"],
                "speaker_count": {"target": 1, "candidate": 2},
                "gender_composition": {"target": ["male"], "candidate": ["female", "male"]},
                "duration_ratio": {"ratio": 0.9, "passed": True},
            },
            "optimization": {"duration_ratio": 0.9, "duration_ratio_score": 0.9, "score": 0.9},
            "diagnostics": {
                "speaker_source": {
                    "source": "background",
                    "reason": "dry_matches_target_but_mix_changes_speakers",
                }
            },
            "capabilities": {
                "voices": [{"id": "v1", "gender": "male", "path": "/secret/voice.wav", "transcript": "SECRET"}],
                "voice_design": {"available": False, "reason": "probe failed"},
            },
        }
        agent = CLAUDE_CLASS({})
        answer, mocked_run = invoke(agent, "revision", context, decision)
        self.assertEqual(answer, decision)
        evidence = json.loads(mocked_run.call_args.kwargs["input"])
        self.assertEqual(evidence["hard_gates"]["failures"], ["speaker_count_mismatch"])
        self.assertEqual(evidence["optimization"]["duration_ratio_score"], 0.9)
        self.assertEqual(evidence["diagnostics"]["speaker_source"]["source"], "background")
        self.assertEqual(evidence["capabilities"]["voices"][0]["id"], "v1")
        recipe = evidence["recipe"]
        self.assertNotIn("path", json.dumps(recipe))
        self.assertNotIn("SECRET", json.dumps(evidence))
        self.assertNotIn("/secret", json.dumps(evidence))
        self.assertEqual(recipe["voices"], [{"id": "v1"}])
        self.assertEqual(recipe["turns"], [{"speaker": 0, "rate": 1.0, "word_count": 1, "has_edit": False}])
        self.assertEqual(recipe["rir"], {"id": "room-a"})
        self.assertEqual(recipe["background"], {"id": "music/a", "category": "music"})
        self.assertEqual(evidence["tags"]["speaker_genders"], ["male"])

    def test_planner_prompt_includes_constraints_and_update_turns_example(self):
        decision = dict(action="stop", reason="done")
        agent = CLAUDE_CLASS({})
        answer, mocked_run = invoke(agent, "planner", {}, decision)
        self.assertEqual(answer, decision)
        command = mocked_run.call_args[0][0]
        prompt = command[command.index("--system-prompt") + 1]
        tokens = (
            "clear_edits",
            "update_turns example",
            "index",
            "RIR tail",
            "dry target",
            "per-turn",
            "external catalog voices FIRST",
            "VoiceDesign",
            "0.5..2.0",
            "-60..24",
            "1..128",
            "4294967295",
            "select_background",
            "0..600",
            "<=4000",
            "<=10000",
            "1..16",
            "max 8",
        )
        for token in tokens:
            self.assertIn(token, prompt)

    def test_invalid_planner_output_retries_once_with_strict_schema(self):
        invalid = dict(
            is_error=False,
            result=json.dumps(
                dict(action="edit", changes=dict(arbitrary="SECRET_RAW"))
            ),
            usage=dict(input_tokens=4),
        )
        invalid["modelUsage"] = dict([("deepseek-flash", dict(inputTokens=4))])
        valid_decision = dict(action="stop", reason="retry ok")
        valid = dict(
            is_error=False,
            result=json.dumps(valid_decision),
            usage=dict(input_tokens=4),
        )
        valid["modelUsage"] = dict([("deepseek-flash", dict(inputTokens=4))])
        completed = [
            subprocess.CompletedProcess(
                ["claude"], 0, stdout=json.dumps(invalid), stderr=""
            ),
            subprocess.CompletedProcess(
                ["claude"], 0, stdout=json.dumps(valid), stderr=""
            ),
        ]
        agent = CLAUDE_CLASS({})
        with mock.patch("subprocess.run", side_effect=completed) as mocked_run:
            answer = agent("planner", {})
        self.assertEqual(answer, valid_decision)
        self.assertEqual(mocked_run.call_count, 2)
        self.assertEqual(agent.trace[0]["error"], "decision_retry")
        self.assertEqual(agent.trace[0]["reason"], "planner_schema_invalid")
        self.assertEqual(agent.trace[-1]["decision"], valid_decision)
        retry_command = mocked_run.call_args_list[1][0][0]
        retry_prompt = retry_command[
            retry_command.index("--system-prompt") + 1
        ]
        self.assertIn("Strict schema retry", retry_prompt)
        retry_evidence = json.loads(mocked_run.call_args_list[1][1]["input"])
        self.assertEqual(
            retry_evidence["schema_retry"],
            dict(attempt=1, reason="planner_schema_invalid"),
        )
        self.assertNotIn("SECRET_RAW", json.dumps(agent.trace))
        self.assertNotIn("SECRET_RAW", json.dumps(retry_evidence))

    def test_invalid_planner_output_final_failure_logs_only_safe_reason(self):
        invalid = dict(
            is_error=False,
            result=json.dumps(
                dict(action="edit", changes=dict(arbitrary="SECRET_RAW"))
            ),
            usage=dict(input_tokens=4),
        )
        invalid["modelUsage"] = dict([("deepseek-flash", dict(inputTokens=4))])
        completed = subprocess.CompletedProcess(
            ["claude"], 0, stdout=json.dumps(invalid), stderr=""
        )
        agent = CLAUDE_CLASS({})
        with mock.patch("subprocess.run", return_value=completed) as mocked_run:
            with self.assertRaises(ValueError):
                agent("planner", {})
        self.assertEqual(mocked_run.call_count, 2)
        self.assertEqual(len(agent.trace), 2)
        self.assertEqual(agent.trace[0]["error"], "decision_retry")
        self.assertEqual(agent.trace[0]["reason"], "planner_schema_invalid")
        last = agent.trace[-1]
        self.assertEqual(
            (last["error"], last["error_type"]), ("decision_failed", "ValueError")
        )
        self.assertEqual(last["reason"], "planner_schema_invalid")
        self.assertNotIn("SECRET_RAW", json.dumps(agent.trace))

    def test_pause_soft_gate_metrics_and_dots_edit_guidance_reach_planner(self):
        context = {
            "tags": {
                "leading_silence_sec": 0.2,
                "trailing_silence_sec": 3.0,
                "internal_silence_sec": 0.0,
                "max_internal_pause_sec": 0.0,
                "pitch": "mid",
                "speaker_volume": "variable",
                "speech_rate_band": "variable",
            },
            "target_tags": {
                "leading_silence_sec": 0.8,
                "trailing_silence_sec": 0.9,
                "pitch": "mid",
            },
            "soft_gates": {
                "pause": {
                    "evaluated": True,
                    "soft": True,
                    "hard_gate": False,
                    "passed": False,
                    "failures": ["trailing_silence_mismatch"],
                }
            },
            "recipe": {
                "turns": [
                    {
                        "text": "one two three",
                        "speaker": 0,
                        "edit": "pause:1:red:1",
                    }
                ]
            },
        }
        agent = CLAUDE_CLASS({})
        answer, mocked_run = invoke(
            agent, "planner", context, {"action": "stop", "reason": "done"}
        )
        self.assertEqual(answer, {"action": "stop", "reason": "done"})
        command = mocked_run.call_args[0][0]
        prompt = command[command.index("--system-prompt") + 1]
        for token in (
            "soft_gates.pause",
            "Dots TTS Edit",
            "leading_silence_sec",
            "trailing_silence_sec",
            "internal_silence_sec",
            "turn.pause_sec",
        ):
            self.assertIn(token, prompt)
        evidence = json.loads(mocked_run.call_args.kwargs["input"])
        self.assertEqual(evidence["tags"]["leading_silence_sec"], 0.2)
        self.assertEqual(evidence["tags"]["trailing_silence_sec"], 3.0)
        self.assertEqual(evidence["tags"]["pitch"], "mid")
        self.assertEqual(evidence["tags"]["speaker_volume"], "variable")
        self.assertEqual(evidence["tags"]["speech_rate_band"], "variable")
        self.assertFalse(evidence["soft_gates"]["pause"]["passed"])
        self.assertEqual(evidence["recipe"]["turns"][0]["edit"], "pause:1:red:1")


class BatchedSureTests(unittest.TestCase):
    def test_verify_rejects_duration_mismatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir); audio_path = root / "tone.wav"
            with wave.open(str(audio_path), "wb") as audio_file:
                audio_file.setnchannels(1); audio_file.setsampwidth(2); audio_file.setframerate(8000); audio_file.writeframes(b"\x00\x00" * 4000)
            output_path = root / "output.jsonl"; output_path.write_text(json.dumps({"basic_acoustic": {"duration_sec": 1.5}}) + "\n", encoding="utf-8")
            sure = BATCHED_SURE_CLASS(root / "legacy", root / "run", 1)
            with self.assertRaisesRegex(ValueError, "duration mismatch"):
                sure._verify([{"path": str(audio_path)}], output_path)
    def test_tagger_early_finish_delivers_result(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir); sure = BATCHED_SURE_CLASS(root / "legacy", root / "run", 2); outcome = {"result": None, "error": None}
            sample_path = root / "sample.wav"
            def run_tagger():
                try: outcome["result"] = sure.tagger(str(sample_path))
                except Exception as error: outcome["error"] = error
            with mock.patch.object(sure, "_run_batch", return_value=[{"tag": "ok"}]):
                worker = threading.Thread(target=run_tagger, daemon=True); worker.start()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    with sure._condition: pending_count = len(sure._pending)
                    if pending_count == 1: break
                    time.sleep(0.01)
                else: self.fail("tagger did not queue request")
                sure.finish(); worker.join(2.0)
                self.assertFalse(worker.is_alive()); self.assertIsNone(outcome["error"]); self.assertEqual(outcome["result"], {"tag": "ok"})
    def test_group_tagger_uses_only_tags_env_and_caches(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            audio_path = root / "dry.wav"
            audio_path.write_bytes(b"audible-pcm")
            sure = BATCHED_SURE_CLASS(root / "legacy", root / "run", 1)
            calls = []
            def fake_run(command, **kwargs):
                if command[0] == "sox":
                    self.assertIn("16000", command)
                    self.assertIn("1", command)
                    return subprocess.CompletedProcess(command, 0)
                calls.append((command, kwargs))
                output_path = Path(command[command.index("--output-jsonl") + 1])
                output_path.write_text(
                    json.dumps({"speaker": {"speaker_count": 1, "profiles": [{"gender": "male"}]}}) + "\n",
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, "", "")
            with mock.patch("audio_replica.live_tags.subprocess.run", side_effect=fake_run):
                first = sure.tagger(audio_path, groups=["speaker"])
                second = sure.tagger(audio_path, groups="speaker")
            self.assertEqual(first, second)
            self.assertEqual(len(calls), 1)
            command, kwargs = calls[0]
            self.assertIn("vc_sure_tagger.sh", command[1])
            self.assertEqual(kwargs["env"]["TAGGER_ONLY_TAGS"], "speaker")
            with self.assertRaises(ValueError):
                sure.tagger(audio_path, groups=["unknown-group"])

class PrepareLiveTests(unittest.TestCase):
    def test_check_assets_rejects_cross_case_reference_copy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            shared_path = write_asset(root, "source_shared.wav", b"reference-source"); copied_path = write_asset(root, "source_copied.wav", b"reference-source")
            asset_paths = {}
            for index in range(1, 3):
                for kind in ("voice", "rir", "bg"): asset_paths[f"{kind}_{index}"] = write_asset(root, f"{kind}_{index}.wav", f"{kind}-{index}".encode())
            asset_paths["voice_2"] = copied_path
            cases = {
                "case_alpha": make_case(asset_paths, shared_path, 1),
                "case_beta": make_case(asset_paths, write_asset(root, "another.wav", b"reference-two"), 2),
            }
            with self.assertRaises(ValueError):
                check_assets(cases)
