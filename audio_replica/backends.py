import hashlib
import json
import os
import subprocess
import uuid
from pathlib import Path
from urllib import error as urllib_error
from urllib import request as urllib_request
TAGGER_ONLY_TAGS = ("language_deterministic", "audio_probe", "silence", "speaker", "brouhaha", "firered_lid", "deterministic_derived", "dnsmos", "firered_aed", "dass", "recrir")
ALLOWED_GROUPS = frozenset(TAGGER_ONLY_TAGS)
ROLE_PROMPTS = {
    "revision": 'You review a candidate audio replica against the target profile. Reply with exactly one JSON object matching {"accept": boolean, "stop": boolean, "reason": string}. accept means the candidate is good enough; stop means end the search now. Never chase or optimize low DNSMOS scores; ignore DNSMOS unless it exposes an obvious defect.',
    "reasoner": 'You diagnose mismatches between a candidate audio replica and the target profile. Reply with exactly one JSON object matching {"diagnosis": string} containing concrete, actionable causes. Never chase or optimize low DNSMOS scores.',
    "planner": 'You plan the next step for an iterative audio replica. Reply with exactly one JSON object matching {"action": "edit"|"probe"|"stop", "base_id": string (optional; use "best" to roll back), "changes": object (optional legacy device/snr_db/snr_offset_db merge), "operations": array (optional layered structured operations), "groups": string[] (optional tagger groups), "reason": string (optional)}. Only include optional fields that are needed. Structured operations are validated and executed deterministically by code; never emit shell commands, file paths or arbitrary keys. Hard acceptance gates and the singing background policy are enforced by code and cannot be overridden. Never chase or optimize low DNSMOS scores.',
}
def _truthy(value):
    return str(value).strip().lower() in ("true", "1", "yes")
def _parse_json_object(content):
    text = content.strip()
    if text.startswith("```"):
        text = "\n".join(line for line in text.splitlines() if not line.strip().startswith("```")).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start: raise RuntimeError("DeepSeek response was not a JSON object")
        parsed = json.loads(text[start:end + 1])
    if not isinstance(parsed, dict): raise RuntimeError("DeepSeek response must be a JSON object")
    return parsed
def _shape_role_response(role, parsed, allowed_devices=None):
    if role == "revision":
        return {"accept": _truthy(parsed.get("accept")), "stop": _truthy(parsed.get("stop")), "reason": str(parsed.get("reason") or "")}
    if role == "reasoner":
        return {"diagnosis": str(parsed.get("diagnosis") or "")}
    action = parsed.get("action")
    if action not in ("edit", "probe", "stop"): raise RuntimeError(f"Planner returned invalid action: {action!r}")
    planned = {"action": action}
    if isinstance(parsed.get("base_id"), str) and parsed["base_id"]:
        planned["base_id"] = parsed["base_id"]
    if isinstance(parsed.get("changes"), dict):
        planned["changes"] = parsed["changes"]
    operations = parsed.get("operations", parsed.get("actions"))
    if isinstance(operations, list):
        planned["operations"] = operations
    if isinstance(parsed.get("reason"), str) and parsed["reason"].strip():
        planned["reason"] = parsed["reason"]
    if isinstance(parsed.get("groups"), list):
        allowed = [group for group in parsed["groups"] if isinstance(group, str) and group in ALLOWED_GROUPS]
        if allowed:
            planned["groups"] = allowed
    if action == "edit":
        from . import actions
        planned = actions.normalize_planner_decision(
            planned,
            allowed_devices=allowed_devices or actions.DEFAULT_DEVICES,
            allow_probe=False,
        )
    return planned
class DeepSeek:
    def __init__(self, config):
        self.url = str(config["deepseek_url"])
        self.model = str(config["model"])
        self.timeout = float(config.get("deepseek_timeout", config.get("deepseek_timeout_sec", 120)))
        devices = config.get("device_presets") or config.get("allowed_devices")
        self.allowed_devices = tuple(str(item) for item in devices) if isinstance(devices, (list, tuple)) and devices else None
    def __call__(self, role, context):
        prompt = ROLE_PROMPTS.get(role)
        if prompt is None: raise ValueError(f"Unknown DeepSeek role: {role}")
        api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not api_key: raise RuntimeError("DEEPSEEK_API_KEY is required")
        payload = {"model": self.model, "temperature": 0, "response_format": {"type": "json_object"}, "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False, default=str, sort_keys=True)}]}
        request_data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        http_request = urllib_request.Request(self.url, data=request_data, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json", "Authorization": f"Bearer {api_key}"})
        try:
            with urllib_request.urlopen(http_request, timeout=self.timeout) as response:
                response_text = response.read().decode("utf-8")
        except urllib_error.HTTPError as http_error:
            raise RuntimeError(f"DeepSeek HTTP error {http_error.code}: {http_error.read().decode('utf-8', errors='replace')[:500]}") from http_error
        except urllib_error.URLError as url_error:
            raise RuntimeError(f"DeepSeek request failed: {url_error.reason}") from url_error
        try:
            response_data = json.loads(response_text)
            content = response_data["choices"][0]["message"]["content"]
            if not isinstance(content, str): raise RuntimeError("DeepSeek message content must be text")
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as response_error:
            raise RuntimeError("Malformed DeepSeek chat completion response") from response_error
        return _shape_role_response(role, _parse_json_object(content), allowed_devices=getattr(self, "allowed_devices", None) if role == "planner" else None)
class SureTagger:
    def __init__(self, config, run_dir):
        self.command = [str(part) for part in config["tagger_command"]]
        if not self.command: raise ValueError("tagger_command must not be empty")
        self.timeout = float(config.get("tagger_timeout", config.get("tagger_timeout_sec", 1800)))
        self.run_dir = Path(run_dir).resolve()
        self.cache_dir = self.run_dir / "tagger_cache"
    def _select_groups(self, groups):
        if groups is None: return None
        if isinstance(groups, str):
            groups = [groups]
        selected = sorted({group for group in groups if isinstance(group, str) and group in ALLOWED_GROUPS})
        if not selected:
            raise ValueError("No valid SureTagger groups requested")
        return selected
    def _cache_key(self, audio_path, selected_groups):
        digest = hashlib.sha256()
        with audio_path.open("rb") as audio_file:
            for chunk in iter(lambda: audio_file.read(1024 * 1024), b""):
                digest.update(chunk)
        group_key = b"full" if selected_groups is None else json.dumps(selected_groups, separators=(",", ":")).encode("utf-8")
        digest.update(b"\0groups\0" + group_key)
        return digest.hexdigest()
    def _run_tagger(self, audio_path, selected_groups, cache_path):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        work_dir = (self.run_dir / "tagger_work" / uuid.uuid4().hex).resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = (work_dir / "manifest.jsonl").resolve()
        output_path = (work_dir / "output.jsonl").resolve()
        manifest_row = {
            "corpus": {"dataset_name": "", "native_metadata": {}, "source_urls": {"article": [], "dataset_card": [], "github": [], "huggingface": []}},
            "sample": {"sample_id": audio_path.stem or "urgent2024-01", "audio": {"path": str(audio_path)}, "text": {"transcript": ""}, "native_metadata": {}}}
        manifest_path.write_text(json.dumps(manifest_row, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        command = self.command + ["--manifest", str(manifest_path), "--output-jsonl", str(output_path), "--work-dir", str(work_dir)]
        environment = os.environ.copy()
        environment.pop("DEEPSEEK_API_KEY", None)
        environment.pop("TAGGER_ONLY_TAGS", None)
        if selected_groups is not None:
            environment["TAGGER_ONLY_TAGS"] = ",".join(selected_groups)
        try:
            completed = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=self.timeout, check=False)
        except subprocess.TimeoutExpired as timeout_error:
            raise RuntimeError(f"SureTagger timed out after {self.timeout} seconds") from timeout_error
        except OSError as os_error:
            raise RuntimeError(f"Unable to start SureTagger: {os_error}") from os_error
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[:4000]
            raise RuntimeError(f"SureTagger failed with exit code {completed.returncode}: {detail}")
        if not output_path.is_file():
            raise RuntimeError("SureTagger produced no output JSONL")
        raw_lines = [line for line in output_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if len(raw_lines) != 1:
            raise RuntimeError(f"SureTagger must produce exactly one JSONL row, got {len(raw_lines)}")
        try:
            parsed = json.loads(raw_lines[0])
        except json.JSONDecodeError as parse_error:
            raise RuntimeError("SureTagger output JSONL row is invalid JSON") from parse_error
        if not isinstance(parsed, dict):
            raise RuntimeError("SureTagger output JSONL row must be an object")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        temporary = cache_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
        temporary.replace(cache_path)
        return parsed
    def __call__(self, path, *, groups=None):
        audio_path = Path(path).resolve()
        if not audio_path.is_file():
            raise FileNotFoundError(str(audio_path))
        selected_groups = self._select_groups(groups)
        cache_key = self._cache_key(audio_path, selected_groups)
        cache_path = self.cache_dir / f"{cache_key}.json"
        if cache_path.is_file():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(cached, dict):
                    return cached
            except (OSError, json.JSONDecodeError):
                pass
        return self._run_tagger(audio_path, selected_groups, cache_path)
