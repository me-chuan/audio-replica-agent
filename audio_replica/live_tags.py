import hashlib
import json
import math
import os
import subprocess
import threading
import wave
from pathlib import Path

from .backends import ALLOWED_GROUPS


def tagger_environment():
    environment = os.environ.copy()
    environment.pop("DEEPSEEK_API_KEY", None)
    environment.pop("TAGGER_ONLY_TAGS", None)
    if not environment.get("TAGGER_RUNTIME_ROOT"):
        environment.setdefault("TAGGER_SNAPSHOT", str(Path(__file__).resolve().parents[1] / "scripts/sure_snapshot"))
    return environment


class BatchedSure:
    def __init__(self, legacy, run_dir, count):
        self._legacy = Path(legacy).expanduser().resolve()
        self._run_dir = Path(run_dir).expanduser().resolve()
        self._run_dir.mkdir(parents=True, exist_ok=True)
        self._active = int(count)
        if self._active <= 0:
            raise ValueError("count must be positive")
        self._pending = []
        self._condition = threading.Condition()
        self._stage_index = 0
        self._group_lock = threading.Lock()

    def _take_batch_locked(self):
        batch = self._pending
        self._pending = []
        return batch

    def _row(self, path):
        return {
            "corpus": {
                "dataset_name": "",
                "native_metadata": {},
                "source_urls": {
                    "article": [],
                    "dataset_card": [],
                    "github": [],
                    "huggingface": [],
                },
            },
            "sample": {
                "sample_id": hashlib.sha256(path.encode("utf-8")).hexdigest(),
                "audio": {"path": path},
                "text": {"transcript": ""},
                "native_metadata": {},
            },
        }

    def _allocate_stage(self, prefix="stage"):
        with self._condition:
            while True:
                self._stage_index += 1
                stage = self._run_dir / f"{prefix}_{self._stage_index}"
                try:
                    stage.mkdir(parents=True)
                    return stage
                except FileExistsError:
                    continue

    def _verify_records(self, batch, output, *, require_duration=True):
        lines = output.read_text(encoding="utf-8").splitlines()
        if len(lines) != len(batch):
            raise ValueError(f"SURE output row count {len(lines)} != {len(batch)}")
        records = []
        for request, line in zip(batch, lines):
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("SURE output row is not an object")
            if require_duration:
                with wave.open(request["path"], "rb") as audio:
                    expected = audio.getnframes() / float(audio.getframerate())
                basic = record.get("basic_acoustic")
                actual = (
                    basic.get("duration_sec")
                    if isinstance(basic, dict)
                    else record.get("basic_acoustic.duration_sec")
                )
                if (
                    isinstance(actual, bool)
                    or not isinstance(actual, (int, float))
                    or not math.isfinite(actual)
                ):
                    raise ValueError("SURE duration missing")
                if abs(float(actual) - expected) > 0.1:
                    raise ValueError(f"SURE duration mismatch: {actual} vs {expected}")
            records.append(record)
        return records

    def _verify(self, batch, output):
        return self._verify_records(batch, output, require_duration=True)

    def _run_batch(self, batch):
        stage = self._allocate_stage("stage")
        manifest = stage / "manifest.jsonl"
        output = stage / "output.jsonl"
        rows = [
            json.dumps(self._row(request["path"]), ensure_ascii=False)
            for request in batch
        ]
        manifest.write_text("\n".join(rows) + "\n", encoding="utf-8")
        environment = tagger_environment()
        command = [
            "bash",
            str(self._legacy / "scripts/wrappers/vc_sure_tagger.sh"),
            "--manifest",
            str(manifest),
            "--output-jsonl",
            str(output),
            "--work-dir",
            str(stage),
        ]
        with open(stage / "tagger.log", "wb") as log_file:
            subprocess.run(
                command,
                check=True,
                timeout=2700,
                env=environment,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        return self._verify(batch, output)

    def _execute(self, batch):
        error = None
        results = None
        try:
            results = self._run_batch(batch)
        except BaseException as caught:
            error = caught
        with self._condition:
            for index, request in enumerate(batch):
                request["done"] = True
                request["error"] = error
                if error is None:
                    request["result"] = results[index]
            self._condition.notify_all()
        if error is not None:
            raise error

    def _select_groups(self, groups):
        if isinstance(groups, str):
            groups = [groups]
        if not isinstance(groups, (list, tuple, set)):
            raise ValueError("No valid SureTagger groups requested")
        selected = sorted(
            {
                group
                for group in groups
                if isinstance(group, str) and group in ALLOWED_GROUPS
            }
        )
        if not selected:
            raise ValueError("No valid SureTagger groups requested")
        return selected

    def _tag_groups(self, path, groups):
        selected = self._select_groups(groups)
        absolute = str(Path(path).expanduser().resolve())
        file_path = Path(absolute)
        digest = hashlib.sha256()
        digest.update(absolute.encode("utf-8"))
        digest.update(b"\0groups-mono16k-v1\0")
        digest.update(json.dumps(selected, separators=(",", ":")).encode("utf-8"))
        if file_path.is_file():
            with file_path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
        cache_dir = self._run_dir / "group_cache"
        cache_path = cache_dir / f"{digest.hexdigest()}.json"
        with self._group_lock:
            if cache_path.is_file():
                try:
                    cached = json.loads(cache_path.read_text(encoding="utf-8"))
                    if isinstance(cached, dict):
                        return cached
                except (OSError, json.JSONDecodeError):
                    pass
        if os.environ.get("VC_DRY_RUN") == "1":
            raise ValueError("VC_DRY_RUN is not supported")
        stage = self._allocate_stage("group")
        manifest = stage / "manifest.jsonl"
        output = stage / "output.jsonl"
        tag_path = absolute
        if "speaker" in selected:
            tag_path = str(stage / "speaker_16k.wav")
            subprocess.run(["sox", absolute, "-b", "16", "-r", "16000", "-c", "1", tag_path], check=True, timeout=60)
        manifest.write_text(
            json.dumps(self._row(tag_path), ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        environment = tagger_environment()
        environment["TAGGER_ONLY_TAGS"] = ",".join(selected)
        command = [
            "bash",
            str(self._legacy / "scripts/wrappers/vc_sure_tagger.sh"),
            "--manifest",
            str(manifest),
            "--output-jsonl",
            str(output),
            "--work-dir",
            str(stage),
        ]
        with open(stage / "tagger.log", "wb") as log_file:
            completed = subprocess.run(
                command,
                check=False,
                timeout=2700,
                env=environment,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        if completed.returncode != 0:
            detail = ""
            log_path = stage / "tagger.log"
            if log_path.is_file():
                detail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            raise RuntimeError(
                f"Grouped SureTagger failed with exit code {completed.returncode}: {detail}"
            )
        records = self._verify_records(
            [{"path": absolute}], output, require_duration=False
        )
        parsed = records[0]
        cache_dir.mkdir(parents=True, exist_ok=True)
        temporary = cache_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(parsed, ensure_ascii=False), encoding="utf-8"
        )
        temporary.replace(cache_path)
        return parsed

    def tagger(self, path, groups=None):
        if os.environ.get("VC_DRY_RUN") == "1":
            raise ValueError("VC_DRY_RUN is not supported")
        if groups is not None:
            return self._tag_groups(path, groups)
        absolute = str(Path(path).expanduser().resolve())
        with self._condition:
            request = {
                "path": absolute,
                "result": None,
                "error": None,
                "done": False,
            }
            self._pending.append(request)
            batch = None
            if self._pending and len(self._pending) == self._active:
                batch = self._take_batch_locked()
            if batch is None:
                while not request["done"]:
                    self._condition.wait()
                if request["error"] is not None:
                    raise request["error"]
                return request["result"]
        self._execute(batch)
        return request["result"]

    def finish(self):
        batch = None
        with self._condition:
            if self._active <= 0:
                raise RuntimeError("finish called too many times")
            self._active -= 1
            if self._pending and len(self._pending) == self._active:
                batch = self._take_batch_locked()
        if batch is not None:
            self._execute(batch)
