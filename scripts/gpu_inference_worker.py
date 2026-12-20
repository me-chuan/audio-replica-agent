#!/usr/bin/env python3
"""GPU-side inference worker for split CPU/GPU replica runs.

Runs as a VC GPU job.  Loads dots.tts and dots.tts.edit lazily once per job,
serves JSON requests from the shared filesystem queue, records timings and GPU
utilization samples, and exits when asked to stop or after an idle timeout.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )
    os.replace(temp, path)


def _tail(path, limit=4000):
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue-dir", required=True)
    parser.add_argument("--token", required=True)
    args = parser.parse_args(argv)
    queue_dir = Path(args.queue_dir).resolve()
    token = args.token
    meta = json.loads((queue_dir / "meta.json").read_text(encoding="utf-8"))
    log_path = queue_dir / "worker.log"
    tasks_path = queue_dir / "tasks.jsonl"

    def log(message):
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}"
        print(line, flush=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    dots_src = meta.get("dots_src")
    if dots_src:
        sys.path.insert(0, str(dots_src))
    repo_root = str(Path(__file__).resolve().parents[1])
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from audio_replica.gpu_gate import UtilizationGate

    gate_cfg = meta.get("gpu_util_gate") if isinstance(meta.get("gpu_util_gate"), dict) else {}
    util_gate = UtilizationGate(
        enabled=bool(gate_cfg.get("enabled", True)),
        min_utilization_pct=float(gate_cfg.get("min_utilization_pct", 50.0)),
        window_sec=float(gate_cfg.get("window_sec", 120.0)),
    )
    gate_sample_interval = float(gate_cfg.get("sample_interval_sec", 2.0))
    log(
        f"worker starting token={token} host={socket.gethostname()} pid={os.getpid()} "
        f"gpu_util_gate=enabled:{util_gate.enabled},min:{util_gate.min_utilization_pct}%,window:{util_gate.window_sec}s"
    )

    try:
        import torch
        import soundfile as sf

        if not torch.cuda.is_available():
            raise RuntimeError("torch reports CUDA unavailable")
        device_name = torch.cuda.get_device_name(0)
        device_count = torch.cuda.device_count()
        log(f"torch={torch.__version__} cuda_devices={device_count} device0={device_name}")
        from dots_tts.runtime import DotsTtsRuntime
        from dots_tts.edit_runtime import DotsTtsEditRuntime
        from dots_tts.utils.util import seed_everything
    except Exception as error:
        _atomic_json(
            queue_dir / "stopped.json",
            {
                "token": token,
                "reason": "startup_error",
                "error": f"{type(error).__name__}: {error}",
                "log": _tail(log_path),
                "finished_at": time.time(),
            },
        )
        log("startup failed: " + traceback.format_exc())
        return 1

    state = {
        "token": token,
        "status": "starting",
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "device": device_name,
        "loaded": {},
        "current_request": None,
        "last_task_summary": None,
        "gpu_util_gate": util_gate.snapshot(),
        "started_at": time.time(),
    }
    state_lock = threading.Lock()
    stop_heartbeat = threading.Event()

    def heartbeat_loop():
        while not stop_heartbeat.is_set():
            with state_lock:
                snapshot = dict(state)
            snapshot["ts"] = time.time()
            try:
                _atomic_json(queue_dir / "heartbeat.json", snapshot)
            except OSError:
                pass
            stop_heartbeat.wait(float(meta.get("heartbeat_interval_sec", 2.0)))

    heartbeat_thread = threading.Thread(target=heartbeat_loop, daemon=True)
    heartbeat_thread.start()

    def gpu_util():
        fn = getattr(torch.cuda, "utilization", None)
        if callable(fn):
            try:
                return float(fn(device=0))
            except Exception:
                return None
        return None

    stop_gate_sampler = threading.Event()

    def gate_sample_loop():
        while not stop_gate_sampler.is_set():
            now = time.time()
            util_gate.observe(gpu_util(), now)
            with state_lock:
                state["gpu_util_gate"] = util_gate.snapshot(now)
            stop_gate_sampler.wait(gate_sample_interval)

    gate_thread = threading.Thread(target=gate_sample_loop, daemon=True)
    gate_thread.start()

    models = {}

    def get_runtime(kind):
        if kind in models:
            return models[kind]
        started = time.time()
        with state_lock:
            state["status"] = f"loading_{kind}"
        log(f"loading {kind} model ...")
        if kind == "tts":
            runtime = DotsTtsRuntime.from_pretrained(
                meta["tts_model"],
                precision=meta.get("precision", "bfloat16"),
                max_generate_length=int(meta.get("max_generate_length", 500)),
            )
        else:
            runtime = DotsTtsEditRuntime.from_pretrained(
                meta["edit_model"],
                precision=meta.get("precision", "bfloat16"),
                max_generate_length=int(meta.get("max_generate_length", 500)),
                max_sequence_length=int(meta.get("max_sequence_length", 2048)),
            )
        elapsed = time.time() - started
        models[kind] = runtime
        with state_lock:
            state["loaded"][kind] = {
                "load_sec": elapsed,
                "device": str(getattr(runtime, "device", "")),
                "max_memory_allocated": int(torch.cuda.max_memory_allocated(0)),
                "allocated": int(torch.cuda.memory_allocated(0)),
            }
            state["status"] = "running"
        log(
            f"loaded {kind} in {elapsed:.2f}s device={getattr(runtime, 'device', '')} "
            f"mem_allocated={torch.cuda.memory_allocated(0) / (1024 ** 3):.2f}GiB "
            f"max_allocated={torch.cuda.max_memory_allocated(0) / (1024 ** 3):.2f}GiB"
        )
        return runtime

    def run_tts(runtime, request):
        payload = request["payload"]
        seed = int(payload.get("seed", 42))
        steps = payload.get("num_steps")
        if steps is None:
            steps = meta.get("num_steps", 10)
        seed_everything(seed)
        result = runtime.generate(
            text=payload["text"],
            prompt_audio_path=payload.get("prompt_audio"),
            prompt_text=payload.get("prompt_text"),
            language=payload.get("language"),
            num_steps=int(steps),
            speaker_scale=float(meta.get("speaker_scale", 1.5)),
        )
        output = Path(payload["output"]).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.name}.{uuid.uuid4().hex}.wav")
        sf.write(
            temporary,
            result["audio"].float().cpu().squeeze().numpy(),
            result["sample_rate"],
        )
        os.replace(temporary, output)
        return {
            "output": str(output),
            "sample_rate": int(result["sample_rate"]),
            "samples": int(result["audio"].shape[-1]),
            "num_steps": int(steps),
            "seed": seed,
        }

    def run_edit(runtime, request):
        payload = request["payload"]
        seed = payload.get("seed")
        seed = int(seed) if seed is not None else int(meta.get("edit_seed", 20260414))
        steps = payload.get("num_steps")
        if steps is None:
            steps = meta.get("edit_num_steps", meta.get("num_steps", 10))
        seed_everything(seed)
        result = runtime.generate_edit(
            source_audio_path=payload["input"],
            instruction=payload["instruction"],
            source_text=payload.get("source_text"),
            target_text=payload.get("target_text"),
            use_xvector=meta.get("use_xvector", "auto"),
            speaker_scale=float(meta.get("speaker_scale", 1.5)),
            num_steps=int(steps),
        )
        output = Path(payload["output"]).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.name}.{uuid.uuid4().hex}.wav")
        sf.write(
            temporary,
            result["audio"].detach().cpu().squeeze().float().numpy(),
            result["sample_rate"],
        )
        os.replace(temporary, output)
        return {
            "output": str(output),
            "sample_rate": int(result["sample_rate"]),
            "samples": int(result["audio"].shape[-1]),
            "num_steps": int(steps),
            "seed": seed,
        }

    with state_lock:
        state["status"] = "running"
    _atomic_json(queue_dir / "heartbeat.json", {**state, "ts": time.time()})
    _atomic_json(
        queue_dir / "ready.json",
        {
            "token": token,
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "device": device_name,
            "torch": torch.__version__,
            "ready_at": time.time(),
        },
    )
    log("worker ready")

    handlers = {"tts": run_tts, "edit": run_edit}
    idle_timeout = float(meta.get("idle_timeout_sec", 120))
    last_activity = time.time()
    reason = "idle_timeout"
    processed = 0
    exit_error = None
    gate_detail = None
    while True:
        if (queue_dir / f"stop-{token}").exists():
            reason = "stop_requested"
            break
        requests = sorted(
            (queue_dir / "requests").glob("*.json"),
            key=lambda path: path.stat().st_mtime if path.exists() else 0,
        )
        if not requests:
            now = time.time()
            idle_sec = now - last_activity
            if util_gate.should_stop(now=now, idle_sec=idle_sec):
                reason = "gpu_util_gate"
                gate_detail = util_gate.snapshot(now)
                gate_detail["idle_sec"] = round(idle_sec, 3)
                log(
                    "GPU utilization gate triggered: "
                    f"rolling_avg_pct={gate_detail.get('rolling_avg_pct')} "
                    f"< min={util_gate.min_utilization_pct}% after idle={idle_sec:.1f}s "
                    f"(window={util_gate.window_sec}s); stopping worker"
                )
                break
            if idle_timeout > 0 and idle_sec > idle_timeout:
                reason = "idle_timeout"
                break
            time.sleep(0.2)
            continue
        request_path = requests[0]
        claimed = queue_dir / "processing" / request_path.name
        try:
            os.replace(request_path, claimed)
        except FileNotFoundError:
            continue
        request = None
        started = time.time()
        samples = []
        stop_sample = threading.Event()

        def sample_loop():
            while not stop_sample.is_set():
                util = gpu_util()
                if util is not None:
                    samples.append(util)
                stop_sample.wait(1.0)

        sampler = threading.Thread(target=sample_loop, daemon=True)
        try:
            request = json.loads(claimed.read_text(encoding="utf-8"))
            request_id = request.get("id", request_path.stem)
            op = request.get("op")
            with state_lock:
                state["status"] = f"busy:{op}"
                state["current_request"] = request_id
            log(f"task start id={request_id} op={op}")
            if op not in handlers:
                raise ValueError(f"unsupported op: {op!r}")
            load_started = time.time()
            runtime = get_runtime(op)
            load_elapsed = time.time() - load_started
            with state_lock:
                state["status"] = f"busy:{op}"
            generation_started = time.time()
            sampler.start()
            info = handlers[op](runtime, request)
            stop_sample.set()
            sampler.join(timeout=2)
            generation_elapsed = time.time() - generation_started
            elapsed = time.time() - started
            response = {
                "ok": True,
                "id": request_id,
                "op": op,
                "elapsed_sec": elapsed,
                "load_sec": load_elapsed,
                "generation_sec": generation_elapsed,
                "result": info,
                "gpu_util_samples": samples,
                "gpu_util_max": max(samples) if samples else None,
                "finished_at": time.time(),
            }
            summary = {
                "id": request_id,
                "op": op,
                "ok": True,
                "elapsed_sec": elapsed,
                "load_sec": load_elapsed,
                "generation_sec": generation_elapsed,
                "gpu_util_max": max(samples) if samples else None,
                "gpu_util_avg": (sum(samples) / len(samples)) if samples else None,
                "samples": len(samples),
                "finished_at": time.time(),
            }
        except Exception as error:
            stop_sample.set()
            sampler.join(timeout=2)
            request_id = (request or {}).get("id", request_path.stem)
            op = (request or {}).get("op")
            elapsed = time.time() - started
            response = {
                "ok": False,
                "id": request_id,
                "op": op,
                "error": f"{type(error).__name__}: {error}",
                "elapsed_sec": elapsed,
                "finished_at": time.time(),
            }
            summary = {
                "id": request_id,
                "op": op,
                "ok": False,
                "error": f"{type(error).__name__}: {error}",
                "elapsed_sec": elapsed,
                "finished_at": time.time(),
            }
            log(f"task failed id={request_id} error={error}\n{traceback.format_exc()}")
        processed += 1
        with tasks_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({**summary, "gpu_util_samples": samples}, ensure_ascii=False) + "\n")
        _atomic_json(queue_dir / "responses" / f"{request_path.name}", response)
        claimed.unlink(missing_ok=True)
        log(
            f"task done id={summary['id']} op={summary.get('op')} ok={summary['ok']} "
            f"elapsed={summary['elapsed_sec']:.2f}s load={summary.get('load_sec', 0):.2f}s "
            f"gen={summary.get('generation_sec', 0):.2f}s gpu_util_max={summary.get('gpu_util_max')} "
            f"avg={summary.get('gpu_util_avg')}"
        )
        with state_lock:
            state["status"] = "running"
            state["current_request"] = None
            state["last_task_summary"] = summary
        last_activity = time.time()

    stop_gate_sampler.set()
    gate_thread.join(timeout=2)
    final_gate = gate_detail or util_gate.snapshot()
    _atomic_json(
        queue_dir / "stopped.json",
        {
            "token": token,
            "reason": reason,
            "processed": processed,
            "error": exit_error,
            "loaded": state.get("loaded", {}),
            "gpu_util_gate": final_gate,
            "finished_at": time.time(),
        },
    )
    log(
        f"worker exiting token={token} reason={reason} processed={processed} "
        f"gpu_util_gate={final_gate}"
    )
    stop_heartbeat.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
