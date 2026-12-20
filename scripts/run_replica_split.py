#!/usr/bin/env python3
"""Split CPU/GPU driver for audio_replica real runs.

The CPU orchestrator (real_batch) runs on the login host.  Dots TTS and
dots.tts.edit calls are forwarded through audio_replica.gpu_client to a VC GPU
worker job that loads models once per burst.  SURE tagging continues to use its
existing VC batch wrapper.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from audio_replica import actions, gpu_queue, replica_config  # noqa: E402
from audio_replica.prepare_live import read_cases  # noqa: E402

LEGACY = REPO.parent / "tts-asr-data-agent"
MEDIA_ENV = "/aistor/hpc_stor01/home/tao.liu01/codes/asr/sure-tagger/workspace/envs/media/exposed"
DEFAULT_RAW_TAGS = (
    "/aistor/hpc_stor01/home/tao.liu01/codes/asr/sure-tagger/workspace/runs/"
    "openasr_hf_primary_20261016/results/all.jsonl"
)


def _base_config(run_dir, config_path):
    if config_path is not None:
        config = replica_config.load_replica_config(run_dir, Path(config_path))
    else:
        config = replica_config.derive_default_config()
    return replica_config.snapshot_config(config)


def _build_meta(queue_dir, config, args):
    tts = config.get("tts") or {}
    edit = config.get("edit") or {}
    return {
        "queue_dir": str(queue_dir),
        "repo": str(REPO),
        "legacy": str(LEGACY),
        "dots_src": tts.get("dots_tts_src"),
        "python": tts.get("python") or "/hpc_stor01/home/huifei.wang_sx/cwh/dots-tts/.venv-k100/bin/python",
        "tts_model": tts.get("model"),
        "edit_model": edit.get("model"),
        "precision": tts.get("precision", "bfloat16"),
        "num_steps": tts.get("num_steps", 10),
        "edit_num_steps": edit.get("num_steps", 10),
        "max_generate_length": tts.get("max_generate_length", 500),
        "max_sequence_length": 2048,
        "speaker_scale": 1.5,
        "use_xvector": "auto",
        "edit_seed": 20260414,
        "idle_timeout_sec": args.idle_timeout,
        "gpu_util_gate": {
            "enabled": True,
            "min_utilization_pct": float(args.gpu_util_min),
            "window_sec": float(args.gpu_util_window),
            "sample_interval_sec": 2.0,
        },
        "heartbeat_timeout_sec": 300,
        "heartbeat_interval_sec": 2,
        "startup_timeout_sec": args.startup_timeout,
        "partition": "pdgpu-k100",
        "project": "english-curation",
        "image": gpu_queue.DEFAULT_IMAGE,
        "cpus": 12,
        "mem": "64G",
        "media_env": MEDIA_ENV,
    }


def _client_config(config, queue_dir):
    split = copy.deepcopy(config)
    repo_paths = f"{REPO}:{LEGACY / 'outputs/_shared_synth_runtime/py310'}:{LEGACY}"
    env = {"PYTHONPATH": repo_paths}
    python = (split.get("tts") or {}).get("python") or sys.executable
    for section, op in (("tts", "tts"), ("edit", "edit")):
        block = split.get(section)
        if not isinstance(block, dict):
            block = {}
            split[section] = block
        block["command"] = [
            str(python),
            "-m",
            "audio_replica.gpu_client",
            "--queue",
            str(queue_dir),
            "--op",
            op,
        ]
        block["env"] = dict(env)
    return split


def _merge_env(extra=None):
    env = os.environ.copy()
    env["HOME"] = "/hpc_stor01/home/huifei.wang_sx"
    env["PATH"] = (
        f"{REPO}:{Path.home() / 'bin'}:{MEDIA_ENV}:{env.get('PATH', '')}"
    )
    env["LD_LIBRARY_PATH"] = (
        "/opt/dtk/.hyhal/rocm_smi/lib:" + env.get("LD_LIBRARY_PATH", "")
    )
    legacy_paths = f"{REPO}:{LEGACY / 'outputs/_shared_synth_runtime/py310'}:{LEGACY}"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = legacy_paths + (":" + existing if existing else "")
    env["OPENBLAS_NUM_THREADS"] = "1"
    env["OMP_NUM_THREADS"] = "1"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    if isinstance(extra, dict):
        for key, value in extra.items():
            env[str(key)] = str(value)
    return env


def _run_client(queue_dir, op, payload, env, timeout=780):
    python = "/hpc_stor01/home/huifei.wang_sx/cwh/dots-tts/.venv-k100/bin/python"
    cmd = [
        python,
        "-m",
        "audio_replica.gpu_client",
        "--queue",
        str(queue_dir),
        "--op",
        op,
        "--timeout",
        str(timeout),
    ]
    started = time.time()
    completed = subprocess.run(
        cmd,
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        env=env,
        timeout=timeout + 60,
        check=False,
    )
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "wall_sec": time.time() - started,
    }


def _smoke_payloads(run_dir, config, smoke_dir):
    cases_json = run_dir / "cases.json"
    cases = read_cases(cases_json) if cases_json.is_file() else {}
    rows = []
    generated = run_dir / "fresh" / "generated.jsonl"
    if generated.is_file():
        rows = [
            json.loads(line)
            for line in generated.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    voices = replica_config.VoiceCatalog(config.get("external_voices") or [])
    payloads = []
    voice_ids = ["whApt-7kXIM", "B-0yS3O9xOy", "EHOolNBKItY"]
    texts = [
        "Oh, dear me, what's this, what's this!",
        "Or two and he you know did whatever like science thing that he did.",
    ]
    for index, (voice_id, text) in enumerate(zip(voice_ids, texts)):
        try:
            voice = voices.resolve({"voice_id": voice_id})
        except Exception:
            entries = voices.entries
            if index >= len(entries):
                continue
            voice = replica_config.VoiceCatalog(entries[index:index + 1]).entries[0]
        payloads.append(
            (
                "tts",
                {
                    "text": text,
                    "output": str(smoke_dir / f"smoke_tts_{index + 1}.wav"),
                    "seed": 45 + index,
                    "num_steps": int(config.get("tts", {}).get("num_steps", 10)),
                    "prompt_audio": voice["wav"],
                    "prompt_text": voice.get("transcript") or "",
                },
            )
        )
    dry_candidates = []
    for pattern in (
        "v2-voices/*/candidates/*/dry.wav",
        "v2-listen-r2/*/candidates/*/dry.wav",
        "review/*/candidates/*/dry.wav",
        "review/*/candidates/*/timed.wav",
    ):
        dry_candidates.extend(sorted(run_dir.glob(pattern)))
    if dry_candidates:
        source = dry_candidates[0]
        text = rows[0]["text"] if rows else "hello world"
        instruction = actions.compile_edit_instruction("rate:1.05", text)
        payloads.append(
            (
                "edit",
                {
                    "input": str(source),
                    "output": str(smoke_dir / "smoke_edit_1.wav"),
                    "instruction": instruction,
                    "source_text": text,
                    "target_text": text,
                    "seed": 20260414,
                    "num_steps": int(config.get("edit", {}).get("num_steps", 10)),
                },
            )
        )
    return payloads


def smoke(args):
    run_dir = Path(args.run).resolve()
    config = _base_config(run_dir, args.config)
    queue_dir = Path(args.queue_dir).resolve() if args.queue_dir else run_dir / f"{args.review_name}.gpu"
    if queue_dir.exists():
        raise FileExistsError(f"queue directory already exists: {queue_dir}")
    gpu_queue.init_queue(queue_dir, _build_meta(queue_dir, config, args))
    smoke_dir = queue_dir / "smoke"
    smoke_dir.mkdir()
    env = _merge_env()
    started = time.time()
    token = gpu_queue.ensure_worker(queue_dir)
    ready = gpu_queue.read_json(queue_dir / "ready.json") or {}
    print(
        f"worker ready token={token} in {time.time() - started:.1f}s "
        f"device={ready.get('device')} host={ready.get('host')}",
        flush=True,
    )
    try:
        payloads = _smoke_payloads(run_dir, config, smoke_dir)
        results = []
        for op, payload in payloads:
            print(f"smoke {op} -> {payload['output']}", flush=True)
            result = _run_client(queue_dir, op, payload, env, args.request_timeout)
            output = Path(payload["output"])
            result.update(
                {
                    "op": op,
                    "output": str(output),
                    "output_exists": output.is_file(),
                    "output_bytes": output.stat().st_size if output.is_file() else 0,
                }
            )
            results.append(result)
            print(
                f"  rc={result['returncode']} wall={result['wall_sec']:.1f}s "
                f"exists={result['output_exists']} bytes={result['output_bytes']} "
                f"stderr={result['stderr'].strip()[-200:]}",
                flush=True,
            )
        tasks = []
        tasks_path = queue_dir / "tasks.jsonl"
        if tasks_path.is_file():
            tasks = [
                json.loads(line)
                for line in tasks_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        summary = {
            "queue_dir": str(queue_dir),
            "ready": ready,
            "results": results,
            "tasks": tasks,
            "stopped": gpu_queue.stop_worker(queue_dir, token) if not args.keep_worker else None,
        }
        (queue_dir / "smoke_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if any(item["returncode"] != 0 or not item["output_exists"] for item in results):
            return 1
        return 0
    finally:
        if not args.keep_worker:
            gpu_queue.stop_worker(queue_dir, token)


def run(args):
    run_dir = Path(args.run).resolve()
    review_dir = run_dir / args.review_name
    if review_dir.exists():
        raise FileExistsError(f"review directory already exists: {review_dir}")
    config = _base_config(run_dir, args.config)
    queue_dir = Path(args.queue_dir).resolve() if args.queue_dir else run_dir / f"{args.review_name}.gpu"
    if queue_dir.exists():
        raise FileExistsError(f"queue directory already exists: {queue_dir}")
    gpu_queue.init_queue(queue_dir, _build_meta(queue_dir, config, args))
    split_config = _client_config(config, queue_dir)
    split_path = queue_dir / "replica_config.split.json"
    split_path.write_text(
        json.dumps(split_config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    python = (config.get("tts") or {}).get("python") or sys.executable
    command = [
        str(python),
        "-m",
        "audio_replica.real_batch",
        str(run_dir),
        "--raw-tags-jsonl",
        args.raw_tags_jsonl,
        "--review-name",
        args.review_name,
        "--config",
        str(split_path),
    ]
    if args.max_revisions is not None:
        command.extend(["--max-revisions", str(args.max_revisions)])
    if args.skip_publish:
        command.append("--skip-publish")
    if args.voice_trials:
        command.extend(["--voice-trials", str(Path(args.voice_trials).resolve())])
    log_path = queue_dir / "real_batch.log"
    env = _merge_env()
    print(f"running: {' '.join(command)}", flush=True)
    print(f"CPU log: {log_path}", flush=True)
    started = time.time()
    exit_code = None
    try:
        with log_path.open("w", encoding="utf-8") as log_handle:
            process = subprocess.Popen(
                command,
                env=env,
                cwd=str(REPO),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            assert process.stdout is not None
            for line in process.stdout:
                print(line, end="", flush=True)
                log_handle.write(line)
                log_handle.flush()
            exit_code = process.wait()
    finally:
        stopped = gpu_queue.stop_worker(queue_dir)
        print(f"real_batch exit={exit_code} elapsed={time.time() - started:.1f}s worker={stopped}", flush=True)
    return int(exit_code or 0)


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("smoke", "run"):
        child = sub.add_parser(name)
        child.add_argument("--run", required=True)
        child.add_argument("--review-name", required=True)
        child.add_argument("--queue-dir")
        child.add_argument("--config", type=Path)
        child.add_argument("--idle-timeout", type=float, default=1800.0)
        child.add_argument("--gpu-util-min", type=float, default=50.0)
        child.add_argument("--gpu-util-window", type=float, default=120.0)
        child.add_argument("--startup-timeout", type=float, default=900.0)
        child.add_argument("--request-timeout", type=float, default=780.0)
        if name == "smoke":
            child.add_argument("--keep-worker", action="store_true")
        else:
            child.add_argument("--raw-tags-jsonl", default=DEFAULT_RAW_TAGS)
            child.add_argument("--max-revisions", type=int)
            child.add_argument("--skip-publish", action="store_true")
            child.add_argument("--voice-trials", type=Path)
    args = parser.parse_args(argv)
    if args.command == "smoke":
        return smoke(args)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
