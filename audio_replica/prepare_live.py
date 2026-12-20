import argparse, hashlib, json, os, re, subprocess
from pathlib import Path

legacy = Path(__file__).resolve().parents[2] / "tts-asr-data-agent"
SAFE_CASE_ID = re.compile(r"^[A-Za-z0-9._-]+$")

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def read_cases(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    case_list = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(case_list, list) or not case_list: raise ValueError("cases must be a nonempty list")
    if len(case_list) > 8: raise ValueError("at most 8 cases allowed")
    cases = {}
    for case in case_list:
        if not isinstance(case, dict): raise ValueError("case must be an object")
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or case_id in (".", "..") or case_id == "sure-revision" or not SAFE_CASE_ID.fullmatch(case_id) or case_id in cases: raise ValueError("invalid or duplicate case_id")
        source, voice, rir, background = case.get("source"), case.get("voice"), case.get("rir"), case.get("bg_asset")
        if not all(isinstance(group, dict) for group in (source, voice, rir, background)): raise ValueError("missing asset group")
        assets = (source.get("audio"), voice.get("wav"), rir.get("path"), background.get("path"))
        if any(not isinstance(asset, str) or not Path(asset).is_absolute() for asset in assets): raise ValueError("asset paths must be absolute")
        if not isinstance(source.get("sample_id"), str) or not source.get("sample_id") or not isinstance(voice.get("speaker_id"), str) or not voice.get("speaker_id"): raise ValueError("invalid sample or speaker id")
        cases[case_id] = case
    return cases

def check_assets(cases: dict) -> set:
    originals = {sha256(Path(case["source"]["audio"])) for case in cases.values()}
    for case in cases.values():
        for asset in (case["voice"]["wav"], case["rir"]["path"], case["bg_asset"]["path"]):
            if sha256(Path(asset)) in originals: raise ValueError("asset collides with original audio")
    return originals

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path); parser.add_argument("--cases-json", type=Path, required=True); parser.add_argument("--dots-checkpoint", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    if os.environ.get("VC_DRY_RUN") == "1": raise RuntimeError("VC_DRY_RUN=1")
    run_dir, cases_json, checkpoint = args.run.resolve(), args.cases_json.resolve(), args.dots_checkpoint.resolve()
    if run_dir.exists(): raise FileExistsError("run directory already exists")
    raw_cases = cases_json.read_bytes()
    run_dir.mkdir(parents=True, exist_ok=False)
    snapshot = run_dir / "cases.json"
    snapshot.write_bytes(raw_cases)
    from .replica_config import load_replica_config, snapshot_config
    config = load_replica_config(run_dir, args.config)
    (run_dir / "replica_config.json").write_text(
        json.dumps(snapshot_config(config), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    cases = read_cases(snapshot)
    originals = check_assets(cases)
    fresh_dir = run_dir / "fresh"
    env = os.environ.copy()
    env["DEMO_PRESET_OVERRIDE"] = "clean"
    for variable in ("DEMO_SNR_OFFSET_DB", "DEMO_SYNTH_CONFIG", "TAGGER_ONLY_TAGS", "DEEPSEEK_API_KEY"):
        env.pop(variable, None)
    subprocess.run([
        "bash", str(legacy / "scripts" / "wrappers" / "vc_demo_similar.sh"),
        "--cases-json", str(snapshot), "--output-dir", str(fresh_dir),
        "--dots-checkpoint", str(checkpoint), "--num-steps", "10",
    ], env=env, check=True)
    generated_path = fresh_dir / "generated.jsonl"
    lines = generated_path.read_text(encoding="utf-8").splitlines()
    if len(lines) != len(cases) or not all(line.strip() for line in lines): raise ValueError("generated row count mismatch")
    seen = set()
    records = []
    for line in lines:
        row = json.loads(line)
        if not isinstance(row, dict): raise ValueError("generated row must be an object")
        case_id = row.get("case_id")
        if not isinstance(case_id, str) or case_id not in cases or case_id in seen: raise ValueError("invalid generated case_id")
        seen.add(case_id)
        case = cases[case_id]
        audio_value = row.get("audio")
        if not isinstance(audio_value, str): raise ValueError("invalid generated audio path")
        audio_path = Path(audio_value).resolve()
        audio_hash = sha256(audio_path)
        if row.get("audio_sha256") != audio_hash: raise ValueError("generated audio hash mismatch")
        if audio_hash in originals: raise ValueError("generated audio collides with original")
        if sha256(Path(row["clean_audio"]).resolve()) in originals: raise ValueError("generated clean audio collides with original")
        voice, source = row.get("voice"), row.get("source")
        if not isinstance(voice, str) or voice != case["voice"]["speaker_id"]: raise ValueError("generated voice mismatch")
        if not isinstance(source, str) or source != case["source"]["sample_id"]: raise ValueError("generated source mismatch")
        records.append((case_id, audio_path))
    if seen != set(cases): raise ValueError("generated case membership mismatch")
    manifest_path = run_dir / "sure_baseline_manifest.jsonl"
    corpus = {"dataset_name": "replica", "native_metadata": {}, "source_urls": {"article": [], "github": [], "dataset_card": [], "huggingface": []}}
    with manifest_path.open("w", encoding="utf-8") as handle:
        for case_id, audio_path in records:
            sample = {"sample_id": case_id, "audio": {"path": str(audio_path)}, "text": {"transcript": ""}, "native_metadata": {}}
            handle.write(json.dumps({"corpus": corpus, "sample": sample}, ensure_ascii=False) + "\n")
    subprocess.run([
        "bash", str(legacy / "scripts" / "wrappers" / "vc_sure_tagger.sh"),
        "--manifest", str(manifest_path),
        "--output-jsonl", str(run_dir / "sure_baseline_tags.jsonl"),
        "--work-dir", str(run_dir),
    ], env=env, check=True)

if __name__ == "__main__":
    main()
