"""Command adapter that forwards dots.tts / dots.tts.edit payloads to the GPU queue.

Configured through ``tts.command`` / ``edit.command``:

    python -m audio_replica.gpu_client --queue <dir> --op tts|edit

The adapter protocol reads one JSON object from stdin and expects the output
WAV at the requested ``output`` path.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

from . import gpu_queue


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", required=True)
    parser.add_argument("--op", choices=("tts", "edit"), required=True)
    parser.add_argument("--timeout", type=float, default=780.0)
    parser.add_argument("--no-launch", action="store_true")
    args = parser.parse_args(argv)

    try:
        payload = json.loads(sys.stdin.read())
    except json.JSONDecodeError as error:
        print(f"gpu_client: invalid JSON payload: {error}", file=sys.stderr)
        return 2
    if not isinstance(payload, dict):
        print("gpu_client: payload must be a JSON object", file=sys.stderr)
        return 2
    queue_dir = Path(args.queue).resolve()
    try:
        meta = gpu_queue.load_meta(queue_dir)
        if args.no_launch:
            token = gpu_queue._active_token(queue_dir, meta)
            if not token:
                raise RuntimeError("no active GPU worker")
        else:
            token = gpu_queue.ensure_worker(queue_dir)
    except Exception as error:
        print(f"gpu_client: unable to start GPU worker: {error}", file=sys.stderr)
        return 3

    request_id = uuid.uuid4().hex
    request = {
        "id": request_id,
        "op": args.op,
        "payload": payload,
        "worker_token": token,
        "created_at": time.time(),
        "client_pid": __import__("os").getpid(),
    }
    gpu_queue.atomic_write_json(queue_dir / "requests" / f"{request_id}.json", request)
    response_path = queue_dir / "responses" / f"{request_id}.json"
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        response = gpu_queue.read_json(response_path)
        if isinstance(response, dict):
            if response.get("ok"):
                output = payload.get("output")
                if isinstance(output, str) and Path(output).is_file() and Path(output).stat().st_size > 0:
                    return 0
                print(
                    "gpu_client: GPU worker reported success but output WAV is missing",
                    file=sys.stderr,
                )
                return 4
            print(
                "gpu_client: GPU worker failed: " + str(response.get("error", "unknown error")),
                file=sys.stderr,
            )
            return 5
        stopped = gpu_queue.read_json(queue_dir / "stopped.json")
        if isinstance(stopped, dict) and stopped.get("token") == token:
            print(
                "gpu_client: GPU worker stopped before completing request: "
                + str(stopped.get("reason", "")),
                file=sys.stderr,
            )
            return 6
        time.sleep(0.15)
    print(f"gpu_client: timed out after {args.timeout:.0f}s waiting for GPU worker", file=sys.stderr)
    return 7


if __name__ == "__main__":
    raise SystemExit(main())
