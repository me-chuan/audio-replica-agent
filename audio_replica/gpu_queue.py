"""Filesystem request queue and VC job launcher for split CPU/GPU execution.

The CPU orchestrator (real_batch) runs on the login host and talks to a GPU
inference worker job through atomic JSON request/response files.  The worker
loads dots.tts / dots.tts.edit once per job and exits after an idle timeout so
GPU allocations are only held around bursts of model inference.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

DEFAULT_IMAGE = "docker.v2.aispeech.com/hpc/ai_asr-fireredaudio-torch211-py310:v1"
DEFAULT_PARTITION = "pdgpu-k100"
DEFAULT_PROJECT = "english-curation"
SUBDIRS = ("requests", "processing", "responses")


def atomic_write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )
    os.replace(temporary, path)
    return path


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def init_queue(queue_dir, meta=None):
    queue_dir = Path(queue_dir).resolve()
    queue_dir.mkdir(parents=True, exist_ok=True)
    for name in SUBDIRS:
        (queue_dir / name).mkdir(exist_ok=True)
    (queue_dir / "jobs").mkdir(exist_ok=True)
    if meta is not None:
        atomic_write_json(queue_dir / "meta.json", meta)
    return queue_dir


def load_meta(queue_dir):
    meta = read_json(Path(queue_dir) / "meta.json")
    if not isinstance(meta, dict):
        raise RuntimeError(f"GPU queue meta.json is missing: {queue_dir}")
    return meta


def _heartbeat_fresh(queue_dir, token=None, max_age=None):
    queue_dir = Path(queue_dir)
    meta = load_meta(queue_dir)
    if max_age is None:
        max_age = float(meta.get("heartbeat_timeout_sec", 300))
    heartbeat = read_json(queue_dir / "heartbeat.json")
    if not isinstance(heartbeat, dict):
        return False, None
    if token is not None and heartbeat.get("token") != token:
        return False, heartbeat
    try:
        age = time.time() - (queue_dir / "heartbeat.json").stat().st_mtime
    except OSError:
        return False, heartbeat
    return age <= max_age, heartbeat


def _active_token(queue_dir, meta=None):
    queue_dir = Path(queue_dir)
    if meta is None:
        meta = load_meta(queue_dir)
    launch = read_json(queue_dir / "active_worker.json")
    if isinstance(launch, dict) and isinstance(launch.get("token"), str):
        token = launch["token"]
        fresh, heartbeat = _heartbeat_fresh(queue_dir, token=token, max_age=float(meta.get("heartbeat_timeout_sec", 300)))
        if fresh and isinstance(heartbeat, dict) and heartbeat.get("token") == token:
            return token
    fresh, heartbeat = _heartbeat_fresh(queue_dir, max_age=float(meta.get("heartbeat_timeout_sec", 300)))
    if fresh and isinstance(heartbeat, dict) and isinstance(heartbeat.get("token"), str):
        return heartbeat["token"]
    return None


def _vc_env():
    env = os.environ.copy()
    for key in (
        "http_proxy",
        "https_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "all_proxy",
        "ALL_PROXY",
    ):
        env.pop(key, None)
    return env


def _volume_args():
    roots = [
        "/hpc_stor01/home/huifei.wang_sx",
        "/hpc_stor01/home/tao.liu01",
        "/hpc_stor01/home/jiaqi.guo",
        "/hpc_stor01/project/ezkws",
    ]
    if Path("/hpc_stor08").is_dir():
        roots.append("/hpc_stor08")
    args = []
    for src in roots:
        mode = "" if src == "/hpc_stor01/home/huifei.wang_sx" else ":ro"
        for dest in (src, "/aistor" + src):
            args.extend(["--volume", f"/aistor{src}:{dest}{mode}"])
    return args


def _write_payload(queue_dir, meta, token, job_dir):
    queue_dir = Path(queue_dir).resolve()
    worker_script = Path(__file__).resolve().parents[1] / "scripts" / "gpu_inference_worker.py"
    python = meta.get("python") or "/hpc_stor01/home/huifei.wang_sx/cwh/dots-tts/.venv-k100/bin/python"
    repo = str(Path(__file__).resolve().parents[1])
    legacy = meta.get("legacy") or str(Path(repo).parent / "tts-asr-data-agent")
    dots_src = meta.get("dots_src") or str(Path(repo).parent / "dots-tts" / "src")
    media = meta.get("media_env") or "/aistor/hpc_stor01/home/tao.liu01/codes/asr/sure-tagger/workspace/envs/media/exposed"
    payload_path = job_dir / "payload.sh"
    text = f"""#!/usr/bin/env bash
set -euo pipefail
export HOME=/hpc_stor01/home/huifei.wang_sx
export LD_LIBRARY_PATH="/opt/dtk/.hyhal/rocm_smi/lib:${{LD_LIBRARY_PATH:-}}"
export PATH="{media}:$PATH"
export PYTHONPATH="{dots_src}:{repo}:{legacy}/outputs/_shared_synth_runtime/py310:${{PYTHONPATH:-}}"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export HF_DATASETS_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
export OPENBLAS_NUM_THREADS=1
export OMP_NUM_THREADS=1
export PYTHONUNBUFFERED=1
exec "{python}" "{worker_script}" --queue-dir "{queue_dir}" --token "{token}"
"""
    payload_path.write_text(text, encoding="utf-8")
    payload_path.chmod(0o755)
    return payload_path


def submit_worker_job(queue_dir, meta, token, job_name=None):
    queue_dir = Path(queue_dir).resolve()
    job_name = job_name or ("replica-gpu-" + token[:10])
    job_dir = queue_dir / "jobs" / token
    job_dir.mkdir(parents=True, exist_ok=True)
    payload_path = _write_payload(queue_dir, meta, token, job_dir)
    image = meta.get("image") or DEFAULT_IMAGE
    partition = meta.get("partition") or DEFAULT_PARTITION
    project = meta.get("project") or DEFAULT_PROJECT
    args = [
        "vc",
        "submit",
        "--type",
        "pytorch",
        "--partition",
        partition,
        "--project",
        project,
        "--image",
        image,
        "--job",
        job_name,
        "--num-task",
        "1",
        "--gpu-per-task",
        "1",
        "--cpu-per-task",
        str(meta.get("cpus", 12)),
        "--mem-per-task",
        str(meta.get("mem", "64G")),
        "--enable-rdma",
        "0",
        "--dir",
        str(job_dir),
        *_volume_args(),
        "--nopassenv",
        "--cmd",
        f"bash {payload_path}",
    ]
    (job_dir / "vc_submit_cmd.txt").write_text(
        " ".join(args) + "\n", encoding="utf-8"
    )
    completed = subprocess.run(
        args,
        env=_vc_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    log = (completed.stdout or "") + (completed.stderr or "")
    (job_dir / "vc_submit.log").write_text(log, encoding="utf-8")
    if completed.returncode != 0:
        raise RuntimeError(
            f"vc submit failed for {job_name} (exit {completed.returncode}): {log.strip()[-800:]}"
        )
    launch = {
        "token": token,
        "job_name": job_name,
        "job_dir": str(job_dir),
        "submitted_at": time.time(),
    }
    atomic_write_json(queue_dir / "active_worker.json", launch)
    return launch


def wait_ready(queue_dir, token, timeout=None):
    queue_dir = Path(queue_dir)
    meta = load_meta(queue_dir)
    if timeout is None:
        timeout = float(meta.get("startup_timeout_sec", 900))
    deadline = time.time() + timeout
    while time.time() < deadline:
        ready = read_json(queue_dir / "ready.json")
        if isinstance(ready, dict) and ready.get("token") == token:
            fresh, _ = _heartbeat_fresh(
                queue_dir,
                token=token,
                max_age=float(meta.get("heartbeat_timeout_sec", 300)),
            )
            if fresh:
                return ready
        stopped = read_json(queue_dir / "stopped.json")
        if isinstance(stopped, dict) and stopped.get("token") == token:
            raise RuntimeError(
                f"GPU worker exited before ready: {stopped.get('reason')}: {stopped.get('error', '')}"
            )
        time.sleep(0.5)
    launch = read_json(queue_dir / "active_worker.json") or {}
    raise RuntimeError(
        f"GPU worker did not become ready within {timeout:.0f}s "
        f"(job {launch.get('job_name')}, see {launch.get('job_dir')}/vc_submit.log and `vc logs`)"
    )


def ensure_worker(queue_dir, token=None):
    queue_dir = Path(queue_dir).resolve()
    meta = load_meta(queue_dir)
    lock_path = queue_dir / "launch.lock"
    with lock_path.open("w") as lock_handle:
        fcntl.flock(lock_handle, fcntl.LOCK_EX)
        existing = _active_token(queue_dir, meta)
        if existing:
            return existing
        token = token or uuid.uuid4().hex
        # Clear stale markers so wait_ready only sees the new worker.
        for name in ("ready.json", "stopped.json", "heartbeat.json"):
            (queue_dir / name).unlink(missing_ok=True)
        (queue_dir / f"stop-{token}").unlink(missing_ok=True)
        time.sleep(0.05)
        submit_worker_job(queue_dir, meta, token)
        wait_ready(queue_dir, token, timeout=float(meta.get("startup_timeout_sec", 900)))
        return token


def stop_worker(queue_dir, token=None, timeout=120):
    queue_dir = Path(queue_dir).resolve()
    meta = load_meta(queue_dir)
    token = token or _active_token(queue_dir, meta)
    if not token:
        launch = read_json(queue_dir / "active_worker.json") or {}
        token = launch.get("token") if isinstance(launch, dict) else None
    if not token:
        return None
    (queue_dir / f"stop-{token}").write_text("stop\n", encoding="utf-8")
    deadline = time.time() + float(timeout)
    while time.time() < deadline:
        stopped = read_json(queue_dir / "stopped.json")
        if isinstance(stopped, dict) and stopped.get("token") == token:
            return stopped
        time.sleep(0.5)
    launch = read_json(queue_dir / "active_worker.json") or {}
    job_name = launch.get("job_name")
    if job_name:
        subprocess.run(
            ["vc", "delete", "--job", str(job_name)],
            env=_vc_env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    return None
