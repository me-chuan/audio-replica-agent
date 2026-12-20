import array
import copy
import tempfile
import unittest
import wave
from pathlib import Path

from audio_replica.controller import run

TEXT = "hello world"


def _wav(path, amp=1000, frames=1600, rate=16000):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(array.array("h", [amp] * frames).tobytes())
    return str(path)


def _tags(text=TEXT, genders=("male",), speaker_count=None, duration=None):
    if speaker_count is None and genders is not None:
        speaker_count = len(genders)
    speaker = {"asr_transcript": text, "speaker_count": speaker_count}
    if genders is not None:
        speaker["profiles"] = [
            {"speaker_id": f"speaker_{index + 1}", "gender": gender}
            for index, gender in enumerate(genders)
        ]
    tags = {"speaker": speaker}
    if duration is not None:
        tags["basic_acoustic"] = {"duration_sec": duration}
    return tags


def _request(target_tags, recipe=None):
    return {
        "text": TEXT,
        "mode": "instance",
        "target_tags": target_tags,
        "recipe": recipe
        if recipe is not None
        else {
            "device": "clean",
            "snr_db": 20.0,
            "snr_offset_db": 0.0,
            "bad": False,
        },
        "original_duration_sec": 0.1,
    }


class ControllerTest(unittest.TestCase):
    def test_voice_pair_survives_early_stop_and_concurrent_failures_are_visible(self):
        request = _request(_tags())
        request["voice_trials"] = [
            {"action": "edit", "base_id": "baseline", "changes": {"snr_db": level}}
            for level in (1, 2)
        ]
        def tag(path):
            if "rev_2" in path:
                return _tags("hello", ("female", "male"))
            return _tags()
        with tempfile.TemporaryDirectory() as folder:
            result = run(request, folder, lambda role, ctx: {"accept": True, "stop": True},
                         lambda recipe, dest: _wav(Path(dest) / "sample.wav"), tag, max_revisions=2)
        self.assertEqual(result["best_id"], "rev_1")
        self.assertEqual(result["candidates"][-1]["parent"], "baseline")
        failures = result["candidates"][-1]["hard_gates"]["failures"]
        self.assertIn("speaker_count_mismatch", failures)
        self.assertIn("transcript", failures)

    def test_reject_failed_edit_retain_best(self):
        with tempfile.TemporaryDirectory() as td:
            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav", 0 if recipe.get("bad") else 1000)

            def tag(wav, groups=None):
                return _tags()

            def decide(role, ctx):
                if role == "revision":
                    return {"accept": True, "stop": False, "reason": "ok"}
                if role == "reasoner":
                    return {"diagnosis": "bad edit"}
                return {
                    "action": "edit",
                    "base_id": ctx.get("best_id") or "baseline",
                    "changes": {"bad": True},
                }

            res = run(_request(_tags()), td, decide, render, tag, max_revisions=1)
            self.assertEqual(res["best_id"], "baseline")
            self.assertEqual(res["stop_reason"], "max_revisions")
            self.assertEqual(len(res["candidates"]), 2)
            bad = res["candidates"][1]
            self.assertFalse(bad["valid"])
            self.assertFalse(bad["review"]["accept"])
            self.assertIn("inaudible", bad["issues"])
            self.assertIn("inaudible", bad["review"]["reason"])
            best = Path(td, "best.wav")
            self.assertTrue(best.is_file())
            self.assertEqual(
                best.read_bytes(), Path(res["candidates"][0]["wav"]).read_bytes()
            )

    def test_hard_gate_blocks_llm_accept_and_baseline_cannot_bypass(self):
        with tempfile.TemporaryDirectory() as td:
            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav")

            def tag(wav, groups=None):
                return _tags(genders=("female",))

            def decide(role, ctx):
                if role == "revision":
                    return {"accept": True, "stop": False, "reason": "LLM would accept"}
                if role == "reasoner":
                    return {"diagnosis": "female mismatch"}
                return {"action": "stop", "reason": "done"}

            res = run(
                _request(_tags(genders=("male",))), td, decide, render, tag, max_revisions=0
            )
            self.assertIsNone(res["best_id"])
            self.assertFalse(Path(td, "best.wav").exists())
            baseline = res["candidates"][0]
            self.assertFalse(baseline["valid"])
            self.assertFalse(baseline["review"]["accept"])
            self.assertFalse(baseline["hard_gates"]["passed"])
            self.assertEqual(res["preview_id"], "baseline")
            self.assertEqual(res["selected_id"], "baseline")
            self.assertFalse(res["selected_qualified"])
            self.assertTrue(baseline["preview_eligible"])
            self.assertTrue(Path(td, "preview.wav").is_file())
            self.assertIn(
                "hard_gate:gender_composition_mismatch", baseline["issues"]
            )

    def test_missing_speaker_labels_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav")

            def tag(wav, groups=None):
                return _tags(genders=(None,))

            def decide(role, ctx):
                return {"accept": True, "stop": False, "reason": "ok"}

            res = run(
                _request(_tags(genders=("male",))), td, decide, render, tag, max_revisions=0
            )
            candidate = res["candidates"][0]
            self.assertFalse(candidate["valid"])
            self.assertIn("hard_gate:missing_gender", candidate["issues"])
            self.assertIsNone(res["best_id"])

    def test_target_missing_labels_also_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            target = {
                "speaker": {
                    "asr_transcript": TEXT,
                    "profiles": [{"speaker_id": "s1", "gender": "male"}],
                }
            }

            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav")

            def tag(wav, groups=None):
                return _tags()

            def decide(role, ctx):
                return {"accept": True, "stop": False, "reason": "ok"}

            res = run(
                _request(target), td, decide, render, tag, max_revisions=0
            )
            candidate = res["candidates"][0]
            self.assertFalse(candidate["valid"])
            self.assertIn(
                "hard_gate:target_missing_speaker_count", candidate["issues"]
            )

    def test_duration_ratio_gate_bounds_and_optimization_score(self):
        def run_ratio(duration):
            with tempfile.TemporaryDirectory() as td:
                frames = int(round(16000 * duration))

                def render(recipe, outdir):
                    return _wav(Path(outdir) / "a.wav", frames=frames)

                def tag(wav, groups=None):
                    return _tags(duration=duration)

                def decide(role, ctx):
                    if role == "revision":
                        return {"accept": True, "stop": False, "reason": "ok"}
                    if role == "reasoner":
                        return {"diagnosis": "none"}
                    return {"action": "stop", "reason": "done"}

                request = _request(_tags(duration=1.0))
                request["original_duration_sec"] = 1.0
                res = run(request, td, decide, render, tag, max_revisions=0)
                return res["candidates"][0]

        for ratio in (0.85, 1.0, 1.15):
            candidate = run_ratio(ratio)
            self.assertTrue(candidate["valid"], ratio)
            self.assertTrue(candidate["hard_gates"]["passed"])
            self.assertAlmostEqual(
                candidate["optimization"]["duration_ratio"], ratio, places=4
            )
        self.assertAlmostEqual(
            run_ratio(1.0)["optimization"]["duration_ratio_score"], 1.0, places=6
        )
        self.assertGreater(
            run_ratio(0.95)["optimization"]["duration_ratio_score"],
            run_ratio(0.85)["optimization"]["duration_ratio_score"],
        )
        for ratio in (0.84, 1.16):
            candidate = run_ratio(ratio)
            self.assertFalse(candidate["valid"], ratio)
            self.assertIn("hard_gate:duration_ratio_out_of_range", candidate["issues"])
            self.assertFalse(candidate["hard_gates"]["duration_ratio"]["passed"])

    def test_default_max_revisions_is_five(self):
        with tempfile.TemporaryDirectory() as td:
            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav")

            def tag(wav, groups=None):
                return _tags()

            def decide(role, ctx):
                if role == "revision":
                    return {"accept": False, "stop": False, "reason": "keep trying"}
                if role == "reasoner":
                    return {"diagnosis": "adjust"}
                return {
                    "action": "edit",
                    "changes": {"snr_db": float(ctx["recipe"].get("snr_db", 20.0)) - 0.5},
                }

            res = run(_request(_tags()), td, decide, render, tag)
            self.assertEqual(len(res["candidates"]), 6)
            self.assertEqual(res["stop_reason"], "max_revisions")

    def test_rollback_best_and_layered_actions_are_recorded(self):
        with tempfile.TemporaryDirectory() as td:
            captured = []

            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav")

            def tag(wav, groups=None):
                return _tags()

            revision_calls = {"count": 0}

            def decide(role, ctx):
                if role == "revision":
                    revision_calls["count"] += 1
                    if ctx["id"] == "baseline":
                        return {"accept": True, "stop": False, "reason": "baseline ok"}
                    if ctx["id"] == "rev_1":
                        return {"accept": True, "stop": False, "reason": "rev1 better"}
                    return {"accept": False, "stop": False, "reason": "rev2 worse"}
                if role == "reasoner":
                    return {"diagnosis": "tune"}
                if ctx["id"] == "baseline":
                    return {"action": "edit", "changes": {"snr_db": 10.0}}
                return {
                    "action": "edit",
                    "base_id": "best",
                    "changes": {"snr_db": 5.0},
                }

            def apply_action(base_recipe, plan, candidate_id):
                captured.append((candidate_id, copy.deepcopy(base_recipe)))
                recipe = copy.deepcopy(base_recipe)
                recipe.update(plan.get("changes") or {})
                recipe.setdefault("layers", []).append(candidate_id)
                return {
                    "recipe": recipe,
                    "operations": [
                        {
                            "type": "set_audio",
                            "inputs": {"base_snr_db": base_recipe.get("snr_db")},
                            "outputs": {"snr_db": recipe.get("snr_db")},
                            "status": "ok",
                        }
                    ],
                }

            res = run(
                _request(_tags()),
                td,
                decide,
                render,
                tag,
                max_revisions=2,
                apply_action=apply_action,
            )
            self.assertEqual(res["best_id"], "rev_1")
            self.assertEqual(captured[0][0], "rev_1")
            self.assertEqual(captured[0][1].get("snr_db"), 20.0)
            self.assertEqual(captured[1][0], "rev_2")
            # Rollback to best resolved the parent recipe from rev_1, not baseline.
            self.assertEqual(captured[1][1].get("snr_db"), 10.0)
            self.assertEqual(captured[1][1].get("layers"), ["rev_1"])
            rev2 = res["candidates"][2]
            self.assertEqual(rev2["parent"], "rev_1")
            self.assertEqual(rev2["recipe"]["snr_db"], 5.0)
            self.assertEqual(rev2["recipe"]["layers"], ["rev_1", "rev_2"])
            self.assertEqual(
                rev2["action_results"][0]["outputs"]["snr_db"], 5.0
            )

    def test_failed_action_records_action_error_and_keeps_best(self):
        with tempfile.TemporaryDirectory() as td:
            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav")

            def tag(wav, groups=None):
                return _tags()

            def decide(role, ctx):
                if role == "revision":
                    return {
                        "accept": ctx["id"] == "baseline",
                        "stop": False,
                        "reason": "ok",
                    }
                if role == "reasoner":
                    return {"diagnosis": "try"}
                if ctx["id"] == "baseline":
                    return {"action": "edit", "changes": {"snr_db": 10.0}}
                return {"action": "stop", "reason": "done"}

            def apply_action(base_recipe, plan, candidate_id):
                raise RuntimeError("dots.tts.edit unavailable: configured model missing")

            res = run(
                _request(_tags()),
                td,
                decide,
                render,
                tag,
                max_revisions=2,
                apply_action=apply_action,
            )
            self.assertEqual(res["best_id"], "baseline")
            failed = res["candidates"][1]
            self.assertFalse(failed["valid"])
            self.assertTrue(failed["issues"][0].startswith("action_error:"))
            self.assertIn("dots.tts.edit unavailable", failed["issues"][0])
            self.assertEqual(failed["parent"], "baseline")

    def test_dry_precheck_failure_marks_candidate_invalid_and_allows_replan(self):
        with tempfile.TemporaryDirectory() as td:
            calls = {"render": 0, "chain": 0}

            def render(recipe, outdir):
                calls["render"] += 1
                if calls["render"] == 2:
                    return {
                        "wav": "",
                        "assets": {"dry_audio": {"path": str(Path(outdir) / "dry.wav")}},
                        "precheck": {
                            "enforced": True,
                            "passed": False,
                            "failures": ["dry_gender_composition_mismatch"],
                            "target": {"speaker_count": 1, "genders": ["male"]},
                            "dry": {"speaker_count": 1, "genders": ["female"]},
                            "tags": {
                                "speaker_count": 1,
                                "profiles": [{"speaker_id": "speaker_1", "gender": "female"}],
                                "asr_transcript": TEXT,
                            },
                        },
                    }
                return _wav(Path(outdir) / "a.wav")

            def tag(wav, groups=None):
                return _tags()

            def decide(role, ctx):
                if role == "revision":
                    return {"accept": False, "stop": False, "reason": "not accepted"}
                if role == "reasoner":
                    return {"diagnosis": "dry speaker mismatch"}
                if ctx.get("id") == "baseline":
                    return {"action": "edit", "changes": {"snr_db": 5.0}}
                if ctx.get("id") == "rev_1":
                    self.assertIn("hard_gates", ctx)
                    return {"action": "edit", "changes": {"snr_db": 6.0}}
                return {"action": "stop", "reason": "done"}

            res = run(_request(_tags()), td, decide, render, tag, max_revisions=2)
            rev1 = res["candidates"][1]
            self.assertFalse(rev1["valid"])
            self.assertIn("dry_precheck:dry_gender_composition_mismatch", rev1["issues"])
            self.assertEqual(rev1["hard_gates"]["failures"], ["dry_precheck"])
            self.assertEqual(rev1["diagnostics"]["speaker_source"]["source"], "tts")
            self.assertEqual(rev1["diagnostics"]["speaker_source"]["reason"], "dry_precheck_failed")
            self.assertIsNone(res["best_id"])
            self.assertEqual(res["candidates"][2]["parent"], "rev_1")

    def test_dry_mix_diagnostics_distinguish_background_from_tts(self):
        def run_case(dry_genders, mix_genders):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                dry_path = str(root / "dry.wav")
                mix_path = str(root / "mix.wav")
                _wav(dry_path)
                _wav(mix_path)

                def render(recipe, outdir):
                    return {
                        "wav": mix_path,
                        "assets": {"dry_audio": {"path": dry_path}},
                    }

                def tag(path, groups=None):
                    if Path(path).resolve() == Path(dry_path).resolve() or groups:
                        return _tags(genders=dry_genders)
                    return _tags(genders=mix_genders)

                def decide(role, ctx):
                    if role == "revision":
                        return {"accept": False, "stop": False, "reason": "no"}
                    if role == "reasoner":
                        return {"diagnosis": "check"}
                    return {"action": "stop", "reason": "done"}

                request = _request(_tags(genders=("male",)))
                request["dry_tag_groups"] = ["speaker"]
                res = run(request, td, decide, render, tag, max_revisions=0)
                return res["candidates"][0]["diagnostics"]["speaker_source"]["source"]

        self.assertEqual(run_case(("male",), ("female",)), "background")
        self.assertEqual(run_case(("female",), ("female",)), "tts")


    def test_pause_soft_gate_is_reported_without_blocking_hard_gates(self):
        with tempfile.TemporaryDirectory() as td:
            target = _tags(duration=4.0)
            target["basic_acoustic"]["silence_segments"] = [
                {"start_sec": 0.0, "end_sec": 1.0},
                {"start_sec": 2.0, "end_sec": 2.5},
                {"start_sec": 3.0, "end_sec": 4.0},
            ]

            def render(recipe, outdir):
                return _wav(Path(outdir) / "a.wav", frames=64000)

            def tag(wav, groups=None):
                candidate = _tags(duration=4.0)
                candidate["basic_acoustic"]["silence_segments"] = [
                    {"start_sec": 0.0, "end_sec": 0.8},
                    {"start_sec": 2.2, "end_sec": 4.0},
                ]
                return candidate

            def decide(role, ctx):
                if role == "revision":
                    return {"accept": True, "stop": True, "reason": "hard gates pass"}
                if role == "reasoner":
                    return {"diagnosis": "pause mismatch"}
                return {"action": "stop", "reason": "done"}

            request = _request(target)
            request["original_duration_sec"] = 4.0
            res = run(request, td, decide, render, tag, max_revisions=0)
            baseline = res["candidates"][0]
            self.assertTrue(baseline["valid"])
            self.assertTrue(baseline["hard_gates"]["passed"])
            self.assertEqual(res["best_id"], "baseline")
            pause_gate = baseline["soft_gates"]["pause"]
            self.assertTrue(pause_gate["evaluated"])
            self.assertFalse(pause_gate["passed"])
            self.assertIn("trailing_silence_mismatch", pause_gate["failures"])
            self.assertNotIn("soft_gate", " ".join(baseline["issues"]))


if __name__ == "__main__":
    unittest.main()
