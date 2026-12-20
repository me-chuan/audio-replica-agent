# audio-replica-agent

See [Agent architecture and action space](docs/AGENT_ARCHITECTURE.md) for the V2 control loop, structured planner actions, deterministic executor, hard gates, singing/background policy, SURE integration boundary, and editable recipe fields.

A Python 3.10+ CLI for reference-guided voice and audio replication. Reference audio is used only to obtain raw SURE tags when `target_tags` is omitted and, under `external_only`, to verify selected assets are not the reference. The reference path is never added to the controller request or renderer input. There are no embeddings, Omni, or captioner components.

## V2 highlights

- **LLM outputs structured JSON actions only; deterministic code executes them.** Planner actions cover external speaker reselection, VoiceDesign (strict local runtime probe), add/remove speakers, dialogue turn orchestration (including text-free `split_turns`), `dots.tts.edit` instruction editing, RIR selection, background category/asset selection, and SNR/device presets. Every candidate records `actions`, per-operation `action_results`, and complete input/output `assets`.
- **Hard acceptance gates cannot be overridden by the LLM and baseline cannot bypass them.** After basic WAV/transcript checks, candidates must match target SURE `speaker_count` and per-speaker `gender` composition (missing labels fail closed), and `candidate duration / original duration` must be within `0.85–1.15`. `duration_ratio_score = max(0, 1 - |ratio - 1|)` is recorded as an optimization score toward 1.
- **Singing policy.** A singing background is allowed only when target SURE labels explicitly contain `singing`; low-interference singing is preferred. Otherwise only pure music/ambient categories are allowed (`speech` and `singing` are rejected).
- **Dry vs mix attribution.** When `dry_tagging` is enabled, dry TTS audio is tagged with the existing SURE wrapper group capability (`TAGGER_ONLY_TAGS`, e.g. `speaker`) and compared with the mix to label `speaker_source` as `tts`, `background`, `tts+background`, `none`, or `unknown`.
- **Multi-round layered edits with rollback.** Default maximum is 5 revisions; operations are layered in order and Planner may use `base_id: "best"` to roll back to the best hard-gate-passing candidate.
- **Explicit configuration and old-case compatibility.** `real_batch` accepts `--config` or `<run>/replica_config.json`; `prepare_live --config` snapshots it. Old runs without a config derive an explicit resolved default from sibling checkouts and snapshot it to `review/replica_config.resolved.json`.

## Setup

Core orchestration uses the standard library. Audio dependencies used by local tools are loaded lazily and must be installed in the environment running those tools.

```bash
python3 -m pip install -e .
export DEEPSEEK_API_KEY=your-key
```

External programs are prerequisites; this repository does not install or start SURE, DeepSeek, TTS, or editing models. Replace the example paths with installed locations.

## K100 live run

This two-stage entry point uses the sibling `tts-asr-data-agent`, `dots-tts` (and optionally `qwen3-tts`) checkouts. It requires a working `vc` account on `pdgpu-k100`, shared storage, SoX, and a local `claude` CLI configured for `deepseek-flash`. Run from this repository on the submission host. The HTTP example and `DEEPSEEK_API_KEY` above are separate from this path.

```bash
set -e
legacy=$(realpath ../tts-asr-data-agent)
run="$PWD/runs/real-$(date +%Y%m%d-%H%M%S)"
raw=/aistor/hpc_stor01/home/tao.liu01/codes/asr/sure-tagger/workspace/runs/openasr_hf_primary_20261016/results/all.jsonl
python3 -m audio_replica.prepare_live "$run" \
  --cases-json "$legacy/outputs/demo_v2_phase1/cases_v21.json" \
  --dots-checkpoint ../dots-tts/models/dots.tts-base
PYTHONPATH="$legacy/outputs/_shared_synth_runtime/py310" OPENBLAS_NUM_THREADS=1 \
  PATH="/hpc_stor01/home/tao.liu01/codes/asr/sure-tagger/workspace/envs/media/exposed:$PATH" \
  LD_LIBRARY_PATH="/opt/dtk/.hyhal/rocm_smi/lib:${LD_LIBRARY_PATH:-}" \
  ../dots-tts/.venv-k100/bin/python -m audio_replica.real_batch "$run" \
  --raw-tags-jsonl "$raw" --max-revisions 5
```

The K100 runtime needs the shared media directory on `PATH` so SoX is found. Confirm it with `sox --version` before starting `real_batch`.

- `prepare_live` submits real compute jobs. Use a new directory and 1–8 prepared cases with absolute asset paths. It snapshots `cases.json` and the resolved `replica_config.json`, checks external assets against all originals, generates fresh Dots speech (10 steps) with a clean device preset, then runs full SURE tagging on the baseline mixes. `--config` is optional for old workflows; without it the derived explicit default config is snapshotted.
- `real_batch` joins the original SURE records by **source sample ID**, not by the order of previous synthesized outputs. The CLI decision input is limited to selected acoustic/speaker labels, hard-gate results, duration-ratio optimization score, speaker-source diagnostics, bounded recipe fields, prior metrics, safe capability summaries and the diagnosis. Transcripts and file paths stay local. The general HTTP `run` command uses a different decision backend.
- Baseline render reuses the prepared mix/dry audio; revisions reuse the dry audio when voice/turn synthesis inputs are unchanged and otherwise synthesize turns with `DotsTtsAdapter` / `VoiceDesignAdapter` (when configured and available). RIR/background/device/SNR changes re-run the synthesis chain. `edit_audio` calls `DotsEditAdapter` (`dots.tts.edit`). All selected assets, hashes, actions, TTS/edit calls and chain artifacts are recorded on the candidate.
- Hard gates are enforced after basic audio/transcript checks. Missing target or candidate speaker/gender labels fail; duration ratio must be `0.85–1.15`; baseline is evaluated by the same path. Duration ratio score guides optimization toward 1.
- Pause soft gate: `profile.normalize` derives `leading_silence_sec`, `trailing_silence_sec`, `internal_silence_sec`, `max_internal_pause_sec` and `internal_pause_count` from SURE `silence_segments`. `gates.evaluate_pause_gate` reports non-hard leading/trailing/internal pause mismatches under `soft_gates.pause`; it never invalidates a candidate or changes hard-gate results. Planner/Reasoner/Revision receive these fields. Actual pause changes use Dots TTS Edit pause controls (`turn.edit` / single-speaker `edit_audio`); nonzero `pause_sec` on the final turn is rejected to prevent trailing-silence padding.
- SURE re-tags edited mixes in batches. Dry tagging uses grouped SURE capability (`TAGGER_ONLY_TAGS`) and is cached per run. Default budget is 5 revisions; raise `--max-revisions` for further iterations. Each stage can submit a job.
- Inspect `review/<case_id>/{trace.json,result.json,best.wav,preview.wav}` and `review/replica_config.resolved.json`. A qualified candidate is saved as `best.wav`. When every candidate fails a hard gate, the closest audible candidate is saved as `preview.wav` and marked as an audition candidate in the report. To reuse the baseline with a new budget, rerun only `real_batch` with a fresh `--review-name`. Keep the snapshot, `fresh/`, baseline manifest/tags and `replica_config.json` together. Check the VC logs for degraded tagger components even when the job succeeds.

## Split CPU/GPU real run

`scripts/run_replica_split.py` keeps the CPU orchestrator on the login host and sends only `dots.tts` / `dots.tts.edit` inference to a VC GPU worker job. The worker loads both models once per job, serves atomic JSON requests through a shared queue, records per-task timings and GPU utilization samples, and stops on request or after an idle timeout (`--idle-timeout`, default 1800 s). SURE tagging still uses the existing VC batch wrappers. A smoke test validates the queue, client, output WAVs and GPU metrics before a full batch:

```bash
python scripts/run_replica_split.py smoke --run runs/<run> --review-name v3-smoke
python scripts/run_replica_split.py run --run runs/<run> --review-name v3-split \
  --raw-tags-jsonl "$RAW" --max-revisions 5 --skip-publish
```

The worker queue, `replica_config.split.json`, `real_batch.log`, `worker.log`, `tasks.jsonl` and smoke summary live under `<run>/<review-name>.gpu/`. The split config sets `tts.command` / `edit.command` to `python -m audio_replica.gpu_client --queue <queue> --op tts|edit`; `real_batch` snapshots the resolved split config into the review directory. Check `vc list` before submitting and use a new review name for every run.

GPU utilization gate: `gpu_inference_worker` samples `torch.cuda.utilization` every 2s and stops gracefully with `stopped.json.reason="gpu_util_gate"` when the worker has been idle for a full `window_sec` and the rolling average utilization is below `min_utilization_pct` (defaults: 50% and 120s). Configure with `--gpu-util-min 50 --gpu-util-window 120`; active requests are not interrupted. The gate snapshot is recorded in `heartbeat.json`, `stopped.json` and `worker.log`.

## 18080 listening page and Markdown report

After a successful `real_batch` run with a positive revision budget, the four demo cases (`urgent2024-01`…`04` mapped to file IDs 394, 645, 669, 280) are published to the existing listening page. This includes named reviews. Use `--skip-publish` for private experiments. Zero-budget checks stay local. The published material includes original and synthesized audio, text, SURE measurements, hard gates, speaker-source diagnostics, planner actions, executed operations, asset hashes and model decisions. Unqualified previews carry an explicit status. Only use the shared demo for these cases.

To republish a completed run, including after rebuilding the legacy homepage:

```bash
python3 -m audio_replica.sync_web --run runs/real-20261218-182535 --review-name review
```

The default web root is `../tts-asr-data-agent/outputs/demo_similar_audio/web`. Use `--web-dir` for a staging copy with its own `index.html`. The `#replica` section and `REPLICA_REPORT.md` show the most recently published review. The previous demo and `REPORT.md` stay intact. Each review keeps a local `<run>/<review-name>/REPLICA_REPORT.md`. For the default review a copy is also available at `<run>/REPLICA_REPORT.md`; optional human-written notes in `reports/<run-name>.md` accompany the default review only. For named reviews use `reports/<run-name>-<review-name>.md`. Fixed listening pages and reports are saved under `replica-<run-name>--<review-name>.html` and `.md` in the web root; the homepage links to other published reviews from the same run.

## Contract

Configuration keys are top level:

- `pool`: entries shaped as `{id, wav, tags, transcript?}`.
- `rir_paths`: absolute RIR WAV paths.
- `backgrounds`: entries shaped as `{path, category}` (optional `id`, `low_interference`, `interference`).
- `tts_command`, `edit_command`: argv arrays. Each command reads one JSON object from stdin, receives an output path in that JSON, writes a WAV, and exits with a checked status. `python3 -m audio_replica.dots_bridge tts MODEL_PATH` and `python3 -m audio_replica.dots_bridge edit MODEL_PATH` are supported bridge invocations when that module is installed (edit supports optional `source_text`, `target_text`, `seed`, `num_steps`).
- `synth_repo`: path passed to the renderer.
- `device_presets`: allowed device preset strings.
- `voice_design`: optional VoiceDesign adapter config (`root`, `model`, `command`, `runtime_python`, `probe_command`, `enabled`, ...). Availability is probed strictly; missing model/runtime fails clearly and is reported as unavailable.
- `deepseek_url`: full chat-completions URL; `model`: model name. Both are passed to `DeepSeek`, which reads `DEEPSEEK_API_KEY` from the environment.
- `tagger_command`: argv for the local SURE wrapper. `SureTagger` appends its manifest, output-jsonl, and work-dir arguments.
- Optional `dry_tagging` (`{enabled, groups}`) enables dry vs mix speaker-source diagnostics.
- Optional top-level boolean `external_only` enables the same check as `--external-only`.

A request contains `text`, `mode` (`instance` or `distribution`), optional `target_tags`, and `recipe`. When `target_tags` is omitted or null, the CLI tags `--reference-audio` to obtain raw SURE tags. A recipe contains `voices` (ranked-pool indices or resolved descriptors), `turns` (`text`, 0-based `speaker` slot, `start_sec`, `gain_db`, `rate`, `pause_sec`, optional `edit`), `rir`, `background`, `snr_db`, `device`, `snr_offset_db`, and optional `audio_edits`. Target tags must include complete `speaker_count` and per-speaker profile `gender` labels for candidates to pass the hard gates.

## Usage

```bash
python3 -m audio_replica run \
  --request examples/request.json \
  --config examples/config.json \
  --output runs/demo \
  --reference-audio /path/to/reference.wav \
  --external-only \
  --max-revisions 5 \
  --max-probes 2
```

`--reference-audio` is required when `target_tags` is omitted and when `--external-only` is active. The output run directory must be new or empty. `external_only` compares selected voices, RIR, and background files against the supplied reference by resolved path, device/inode identity, and SHA-256; every rendered revision is checked. The CLI builds a sanitized request containing only `text`, `mode`, `target_tags`, `recipe`, `original_duration_sec` and safe `decision_context`, ranks voices with `rank_voices`, injects `Renderer`, `SureTagger`, `DeepSeek` and the deterministic action executor into the controller, writes `result.json`, and prints the result.

Inspect one raw SURE JSONL record offline:

```bash
python3 -m audio_replica inspect --tags tags.jsonl --index 0
```

## Failure modes and limitations

- Non-empty output paths, missing references, invalid request modes or recipe indices, missing asset files, and reference-matching assets fail with exit status 2 and an error on stderr.
- Tagger, renderer, DeepSeek, and command exit failures propagate as errors; no model-generated command is executed. Planner schema errors fail decision validation. Unavailable VoiceDesign/edit adapters fail with explicit error messages; VoiceDesign is never reported available without a successful local model/runtime probe.
- The controller enforces budget limits and hard gates for invalid WAV output, major transcript errors, speaker count, per-speaker gender composition, and duration ratio. The LLM cannot override them and baseline cannot bypass them. Missing labels fail closed. The pause gate is a non-hard diagnostic only and missing silence segments leave it unevaluated. Revision/stop reasons are reported in the result, and low DNSMOS is never the sole objective.
- `external_only` checks assets selected by the recipe, not unused entries in the configured pool or arbitrary tool behavior. Hash checks read local files and are not a sandbox. Real batch checks selected voice/RIR/background assets against original hashes.
- Similarity is not guaranteed; controller decisions depend on configured backends and tags. Model runtime availability (GPU/torch/checkpoints) is an external dependency.
