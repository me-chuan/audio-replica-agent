import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from audio_replica import gpu_queue


class GpuQueueTests(unittest.TestCase):
    def test_init_queue_and_heartbeat_freshness(self):
        with tempfile.TemporaryDirectory() as td:
            queue = gpu_queue.init_queue(
                Path(td) / "q", {"heartbeat_timeout_sec": 5}
            )
            for name in ("requests", "processing", "responses", "jobs"):
                self.assertTrue((queue / name).is_dir())
            self.assertEqual(gpu_queue.load_meta(queue)["heartbeat_timeout_sec"], 5)
            self.assertFalse(
                gpu_queue._heartbeat_fresh(queue, token="t")[0]
            )
            gpu_queue.atomic_write_json(
                queue / "heartbeat.json", {"token": "t", "ts": time.time()}
            )
            fresh, heartbeat = gpu_queue._heartbeat_fresh(queue, token="t")
            self.assertTrue(fresh)
            self.assertEqual(heartbeat["token"], "t")
            gpu_queue.atomic_write_json(
                queue / "heartbeat.json", {"token": "other", "ts": time.time()}
            )
            fresh, heartbeat = gpu_queue._heartbeat_fresh(queue, token="t")
            self.assertFalse(fresh)
            self.assertEqual(heartbeat["token"], "other")
            # Stale mtime is rejected even if content claims a recent timestamp.
            old = time.time() - 60
            os.utime(queue / "heartbeat.json", (old, old))
            gpu_queue.atomic_write_json(
                queue / "heartbeat.json", {"token": "t", "ts": time.time()}
            )
            os.utime(queue / "heartbeat.json", (old, old))
            fresh, _ = gpu_queue._heartbeat_fresh(queue, token="t")
            self.assertFalse(fresh)

    def test_active_token_uses_fresh_heartbeat_only(self):
        with tempfile.TemporaryDirectory() as td:
            queue = gpu_queue.init_queue(Path(td) / "q", {"heartbeat_timeout_sec": 5})
            gpu_queue.atomic_write_json(
                queue / "active_worker.json", {"token": "old", "job_name": "job"}
            )
            self.assertIsNone(gpu_queue._active_token(queue))
            gpu_queue.atomic_write_json(
                queue / "heartbeat.json", {"token": "old", "ts": time.time()}
            )
            self.assertEqual(gpu_queue._active_token(queue), "old")


if __name__ == "__main__":
    unittest.main()
