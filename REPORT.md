# 相似语音生成 Demo 报告

- 目标切片：`urgent2024` / cluster 2（功能词删除主导）
- 样本数：4；每条 5 个版本：原音 / 默认音色 clean / 默认音色加声学条件 /
  原说话人克隆 clean / 原说话人克隆加声学条件
- 生成链：dots.tts → 16 kHz → tagger 匹配 RIR 卷积 → MUSAN 噪声按目标 SNR 混合
- 回识模型：Qwen3-ASR-1.7B base（与产生原始误差的模型一致）

## 1. 典型错误与 SURE tagger 归因

样本来自 Dev 74k 中 WER 最高的 `urgent2024:unknown-unknown:2` 切片。每条样本先用 kaldialign 对齐，
统计被删除的功能词；声学属性取 SURE tagger 投影到 Dev manifest 的 `snr_db` / `rt60_sec` /
`c50_db` / `any_external_noise`（tags 由 Brouhaha/DNSMOS/Rec-RIR/AED 产出）。

| case | source | 时长(s) | SNR(dB) | RT60(s) | C50(dB) | 外部噪声 | 原始删除 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| urgent2024-01 | fileid_394 | 6.7 | -2.5 | 0.67 | 21.0 | no | its, and, its, the |
| urgent2024-02 | fileid_645 | 10.4 | 15.8 | 1.13 | 7.8 | no | it, is, to |
| urgent2024-03 | fileid_669 | 6.5 | 35.4 | 0.92 | 0.9 | no | or, and |
| urgent2024-04 | fileid_280 | 5.9 | -0.5 | 0.51 | 23.7 | no | is, is |

## 2. 生成配方（给定文本 + tagger 声学条件）

RIR 从 RIRS_NOISES 的 real + simulated 子集（777 条候选）按 `(RT60, C50)` 最近邻选择；
噪声从 MUSAN 选择（`music_present=true` 用 music，否则 free-sound noise），按 tagger 的 `snr_db` 混合。
默认音色取 `outputs/round1_refs/refs.json` 的 12 个参考音色之一；克隆版本取原音前 4 秒 + 对应参考文本前缀作为 dots.tts prompt。

| case | 文本 | 音色 | RIR | RIR RT60 | 噪声 | 目标 SNR | 实测 SNR |
| --- | --- | --- | --- | --- | --- | --- | --- |
| urgent2024-01 | These take the shape of a long round arch, with its path high ab | 默认(whApt-7kXIM) | Room070-00073.wav | 0.72 | music-rfm-0114.wav | -2.5 | -2.5 |
| urgent2024-02 | The little we can do to change but never stop trying it yeah yea | 默认(vYprUrW8qG0) | Room176-00097.wav | 1.12 | noise-free-sound-0832.wav | 15.8 | 15.8 |
| urgent2024-03 | Or two and he you know did whatever like science thing that he d | 默认(JLnuVLNhBpy) | Room191-00091.wav | 0.87 | noise-free-sound-0697.wav | 35.4 | 35.4 |
| urgent2024-04 | Oh, dear me, what's this, what's this! | 默认(EHOolNBKItY) | RWCP_type1_rir_circle_ane_imp220.wav | 0.48 | noise-free-sound-0209.wav | -0.5 | -0.5 |

## 3. Qwen3 base 回识验证

`clean` 是未加声学条件的 TTS；`gen` 是按 tagger 条件处理后的音频。
`删除复现` 是原始功能词删除被生成音频复现的比例（按词计数）。

| case | 原音 WER | 原音删除 | clean WER | clean 删除 | gen WER | gen 删除 | 复现 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| urgent2024-01 | 0.500 | its, and, its, the | 0.000 | — | 0.000 | — | 0/4 (0%) |
| urgent2024-02 | 0.217 | it, is, to | 0.000 | — | 0.043 | — | 0/3 (0%) |
| urgent2024-03 | 0.115 | or, and | 0.000 | — | 0.000 | — | 0/2 (0%) |
| urgent2024-04 | 0.222 | is, is | 0.000 | — | 0.000 | — | 0/2 (0%) |

### 3.1 原说话人克隆尝试（不作为结论）

克隆版本取原音前 4 秒作为 dots.tts prompt。低 SNR 样本（case 01/04）的 prompt 本身被音乐/噪声污染，
生成结果退化（如 “A massive explosion.”），不能用于验证；高 SNR 样本（case 02/03）可听懂但仍有明显偏差。

| case | 原音 WER | 克隆 gen WER | 克隆删除 | 备注 |
| --- | --- | --- | --- | --- |
| urgent2024-01 | 0.500 | 1.000 | the, of, a, with, its, and, its, the | prompt SNR < 1 dB，输出退化 |
| urgent2024-02 | 0.217 | 0.652 | the, we, can, do, to, but, it, is | 可用但音色/韵律偏差 |
| urgent2024-03 | 0.115 | 0.192 | and, like, and | 可用但音色/韵律偏差 |
| urgent2024-04 | 0.222 | 0.778 | me, this, is, this | prompt SNR < 1 dB，输出退化 |

## 4. 逐条细节

### urgent2024-01（urgent2024/fileid_394）

- 目标文本：These take the shape of a long round arch, with its path high above, and its two ends apparently beyond the horizon.
- 原音 HYP：These take the shape of a long, round pouch, half high above, two inches apart.
- 默认 clean HYP：These take the shape of a long, round arch, with its path high above and its two ends apparently beyond the horizon.
- 默认 gen HYP：These take the shape of a long, round arch, with its path high above and its two ends apparently beyond the horizon.
- 音频：原音 `outputs/demo_similar_audio/original/urgent2024-01.wav`；默认 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/audio/urgent2024-01.wav`；克隆 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/speaker_gen/audio/urgent2024-01.wav`

### urgent2024-02（urgent2024/fileid_645）

- 目标文本：The little we can do to change but never stop trying it yeah yeah that's great words uh to never stop trying Mike.
- 原音 HYP：The little we can do to change, but never stop trying. Yeah, yeah, just great words. Never stop trying. My.
- 默认 clean HYP：The little we can do to change, but never stop trying. It. Yeah, yeah, that's great words. To never stop trying, Mike.
- 默认 gen HYP：The little we can do to change, but never stop trying it. Yeah, yeah, that's great words. To never stop trying, Mark.
- 音频：原音 `outputs/demo_similar_audio/original/urgent2024-02.wav`；默认 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/audio/urgent2024-02.wav`；克隆 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/speaker_gen/audio/urgent2024-02.wav`

### urgent2024-03（urgent2024/fileid_669）

- 目标文本：Or two and he you know did whatever like science thing that he did and he's like this is like being a wide receiver and.
- 原音 HYP：And he, you know, did whatever like science thing that he did. He's like, this is like being a wide receiver and.
- 默认 clean HYP：Or two, and he, you know, did whatever like science thing that he did, and he's like, this is like being a wide receiver, and.
- 默认 gen HYP：Or two, and he, you know, did whatever like science thing that he did, and he's like, this is like being a wide receiver, and.
- 音频：原音 `outputs/demo_similar_audio/original/urgent2024-03.wav`；默认 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/audio/urgent2024-03.wav`；克隆 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/speaker_gen/audio/urgent2024-03.wav`

### urgent2024-04（urgent2024/fileid_280）

- 目标文本：Oh, dear me, what's this, what's this!
- 原音 HYP：Oh, dear me! What this? What this?
- 默认 clean HYP：Oh dear me! What's this? What's this?
- 默认 gen HYP：Oh dear me! What's this? What's this?
- 音频：原音 `outputs/demo_similar_audio/original/urgent2024-04.wav`；默认 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/audio/urgent2024-04.wav`；克隆 `/aistor/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/speaker_gen/audio/urgent2024-04.wav`

## 5. 复现命令

```bash
# 1) 选择样本 + 匹配 RIR/噪声（CPU，dots.tts venv）
scripts/prepare_demo_cases.py --dev ... --predictions ... --clusters ... \
  --assets-root /hpc_stor01/home/huifei.wang_sx/cwh/assets \
  --refs-manifest outputs/round1_refs/refs.json --output-dir outputs/demo_similar_audio

# 2) 1×K100 合成 + 加声学条件
scripts/wrappers/vc_demo_similar.sh --cases-json .../cases.json \
  --output-dir .../demo_similar_audio --dots-checkpoint .../dots.tts-base --num-steps 10

# 3) 构建评估 manifest，再用 Qwen3 base 回识
scripts/demo_build_eval.py --cases-json ... --generated-jsonl ... --extra-generated-jsonl ...
TEST_METADATA=.../eval_metadata.jsonl EVAL_GPUS_PER_NODE=1 EVAL_CPU_PER_TASK=12 \
  scripts/wrappers/vc_qwen3_eval.sh --checkpoint .../base_checkpoint_shim \
  --manifest .../eval_manifest.jsonl --output-jsonl .../eval_predictions.jsonl
```

## 6. 结论与局限
- 默认音色：0/4 条复现了至少一个原始功能词删除；
- 只匹配 SNR/RT60/C50/噪声类别，并不能稳定复现由说话人发音、语速和口语修复导致的功能词删除；
  这也说明这些错误的主要驱动因素是说话人/发音，而不是单纯的房间或噪声。
- 原说话人克隆在低 SNR prompt 上失败，说明需要干净的原说话人参考音，或先做降噪再克隆。
- tagger 只导出 RT60/C50/SNR/外部噪声布尔值，没有逐样本 RIR 波形；RIR 用最近邻替代。
- Dev manifest 没有逐样本噪声类型标签，MUSAN 噪声类别是近似。
- dots.tts 无法完全复现原说话人的口语瑕疵（重复、修正），文本保持原转写。
- 回识只验证单条样本的现象复现，不等价于统计意义上的 WER 提升。
