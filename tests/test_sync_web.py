import unittest
import tempfile
from pathlib import Path
from audio_replica.sync_web import atomic, install, render_case

class RenderTest(unittest.TestCase):
    def test_render_case(self):
        def make(cid, parent, count):
            return {
                "id": cid, "parent": parent, "valid": True, "issues": [],
                "review": {"accept": cid != "rev_2"},
                "recipe": {"device": "clean", "snr_db": 3, "snr_offset_db": 0},
                "tags": {"snr_db": 3, "speaker_count": count},
                "diff": {"fields": {"speaker_count": {"target": 2}, "snr_db": {"target": 3}}},
            }
        baseline = make("baseline", None, 1)
        rev_1 = make("rev_1", "baseline", 2)
        rev_2 = make("rev_2", "rev_1", 3)
        case = {"case_id": "case-001", "source": {"tags": {}}}
        row = {"voice": "voice-a", "seed": 42, "text": "raw <test> text",
               "rir": {"path": "/data/rir/room.wav"},
               "bg_asset": {"path": "/data/bg/background.wav"}}
        result = {"candidates": [baseline, rev_1, rev_2], "best_id": "rev_1",
                  "stop_reason": "accepted"}
        trace = [{"role": "reviewer", "model": "model-a", "decision": "accept"}]
        links = {name: name + ".wav" for name in
                 ("original", "dry", "baseline", "rev_1", "rev_2", "selected")}
        html, md = render_case(case, row, result, trace, links)
        self.assertEqual(html.count("<audio controls"), 6)
        self.assertIn("| speaker_count | 2 | 1 | 2 | 3 | 2 |", md)
        self.assertIn("room.wav", html)
        self.assertIn("background.wav", html)
        self.assertNotIn("/data/rir/room.wav", html)
        self.assertNotIn("/data/bg/background.wav", html)
        self.assertNotIn("<test>", html)

    def test_unqualified_preview_is_labeled_for_listening(self):
        candidate = {
            "id": "baseline", "parent": None, "valid": False, "preview_eligible": True,
            "issues": ["hard_gate:speaker_count_mismatch"],
            "review": {"accept": False},
            "recipe": {"device": "clean", "snr_db": 0, "snr_offset_db": 0},
            "tags": {}, "diff": {"fields": {}},
        }
        case = {"case_id": "case-002", "source": {"tags": {}}}
        row = {"voice": "voice-a", "seed": 1, "text": "hello",
               "rir": {"path": "/data/rir.wav"},
               "bg_asset": {"path": "/data/bg.wav"}}
        result = {"candidates": [candidate], "best_id": None, "preview_id": "baseline",
                  "selected_id": "baseline", "selected_qualified": False}
        links = {name: name + ".wav" for name in
                 ("original", "dry", "baseline", "selected")}
        html, md = render_case(case, row, result, [], links)
        self.assertIn("未达硬门槛 · 试听候选", html)
        self.assertIn("未达硬门槛 · 试听候选", md)


class SyncWebTest(unittest.TestCase):
    def test_install_idempotent_and_replaces(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            run_dir = root / "run"
            web_dir = root / "web"
            (run_dir / "review").mkdir(parents=True)
            web_dir.mkdir()
            index_path = web_dir / "index.html"
            index_path.write_text("<html><body><header>demo</header><p>existing</p><footer>old</footer></body></html>", encoding="utf-8")
            report_path = web_dir / "REPORT.md"
            report_path.write_text("unrelated content", encoding="utf-8")
            first_pairs = [("<p>test</p>", "test md")]
            install(run_dir, web_dir, "review", first_pairs)
            install(run_dir, web_dir, "review", first_pairs)
            html = index_path.read_text(encoding="utf-8")
            self.assertEqual(html.count('id="replica"'), 1)
            self.assertEqual(html.count("<!-- REPLICA:START -->"), 1)
            self.assertEqual(html.count("<!-- REPLICA:END -->"), 1)
            self.assertIn("<header>demo", html)
            self.assertIn("<footer>old</footer>", html)
            self.assertEqual(report_path.read_text(encoding="utf-8"), "unrelated content")
            self.assertIn("test md", (web_dir / "REPLICA_REPORT.md").read_text(encoding="utf-8"))
            self.assertIn("test md", (run_dir / "REPLICA_REPORT.md").read_text(encoding="utf-8"))
            install(run_dir, web_dir, "review", [("<p>next</p>", "new md")])
            updated_html = index_path.read_text(encoding="utf-8")
            self.assertNotIn("<p>test</p>", updated_html)
            self.assertIn("<p>next</p>", updated_html)
            web_report = (web_dir / "REPLICA_REPORT.md").read_text(encoding="utf-8")
            run_report = (run_dir / "REPLICA_REPORT.md").read_text(encoding="utf-8")
            self.assertNotIn("test md", web_report)
            self.assertIn("new md", web_report)
            self.assertNotIn("test md", run_report)
            self.assertIn("new md", run_report)

    def test_atomic_rejects_symlink_and_parent_traversal(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as outside:
            web_dir = Path(workspace) / "web"
            web_dir.mkdir()
            media_link = web_dir / "media"
            media_link.symlink_to(Path(outside), target_is_directory=True)
            with self.assertRaises(ValueError):
                atomic(web_dir, Path("media/foo.wav"), b"hello")
            self.assertFalse((Path(outside) / "foo.wav").exists())
            media_link.unlink()
            with self.assertRaises(ValueError):
                atomic(web_dir, Path("../escape.txt"), b"hello")
            self.assertFalse((Path(workspace) / "escape.txt").exists())
