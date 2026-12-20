#!/usr/bin/env bash
set -euo pipefail
tagger_root=$(dirname "$(dirname "$TAGGER_RUNTIME_ROOT")")
export SURE_TAGGER_REPO="$tagger_root/workspace/runs/openasr_nemotron_asr_20261016/snapshot"
export SURE_TAGGER_MAIN="$SURE_TAGGER_REPO/sure-tagger-main"
model_dir="$tagger_root/sure-tagger-main/models/speaker/speechbrain_ecapa_voxceleb"
cache=$(mktemp -d)
trap 'rm -rf -- "$cache"' EXIT
for asset in "$model_dir"/*; do
    if [[ -f "$asset" ]]; then ln -s "$asset" "$cache/"; fi
done
export TAGGER_ECAPA_MODEL="$cache"
bash "$SURE_TAGGER_REPO/deploy/k100/run_tagger_k100.sh" "$@"
