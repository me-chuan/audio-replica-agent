# 音频复原 Agent：real-20261218-182535（live-retry）

## 2026-12-19 · 复跑逐条复核

这次复跑与 [首轮报告](replica-real-20261218-182535--review.md) 共用同一套原音标签、外部音色、干声、RIR、背景和初版混音。每条从初版出发独立修订一次。02 采用修订版，01、03、04 保留初版。两次实验分别选优，复跑的选择仅在本次候选中比较。

**听音顺序**：原音 → dots.tts-base 干声 → 卷积房间响应并用 Scaper 加入背景的初版 → 修订版 → 最终选中。初版设备为 `clean`，表示设备效果直通。下文区分 Scaper 混音设置和 SURE 对成品的实测值。评审依据标签和控制器校验结果，模型提出的建议以实际配方为执行依据。SURE 日志记录 ECAPA 缓存权限错误，说话人标签供参考。

### 01 · fileid_394｜重叠仍高，保留初版

1. **初版**：外部男声音色 `vYprUrW8qG0`，干声 6.080 秒。用 `Room070-00073.wav` 卷积，从 `music-jamendo-0140.wav` 的 97.240 秒处引入歌声，得到 7.080 秒成品。
2. **诊断**：目标单男声，初版 SURE 标出两人，重叠约 67.5%。模型建议调整音色和重叠；背景歌声对标签的影响仍待听辨。
3. **执行**：保持 `clean`，仅将混音设置从 −2.475 调至 −5.225 dB，背景相对加重。原有音色、停顿和房间保持原样。
4. **复评**：实测 SNR 从 0.276 降至 −0.789 dB，更接近目标 −2.475；重叠仍为 64.1%，RT60、C50 偏差扩大。转写校验触发 `transcript_mismatch`，评审拒绝并停止。

### 02 · fileid_645｜背景减轻，采用修订版

1. **初版**：外部音色 `EHOolNBKItY`，干声 13.440 秒。用 `Room176-00097.wav` 卷积，从 `noise-free-sound-0145.wav` 的 0.517 秒处取背景，总时长 14.440 秒。
2. **诊断**：实测 SNR 比目标低 4.106 dB。目标两人，初版一人，且非语音占比偏高。模型建议调整背景和房间、补充第二位说话人。
3. **执行**：保持 `clean`，仅将混音偏移设为 +4.10 dB，混音设置由 15.830 升至 19.930 dB。
4. **复评**：实测 SNR 从 11.724 升至 17.505 dB，超过目标 15.830 dB，绝对误差缩小至 1.674 dB。转写通过，评审接受并停止。仍为一人，非语音占比 43.4%，比原音长约 4 秒。首轮修订版在 SNR 上更贴近目标，适合跨实验试听。

### 03 · fileid_669｜评审与声学指标出现分歧，保留初版

1. **初版**：外部音色 `B-0yS3O9xOy`，干声 6.400 秒。用 `Room191-00091.wav` 卷积，从 `noise-free-sound-0110.wav` 的 24.513 秒处取背景，成品 7.400 秒。
2. **诊断**：初版实测 SNR 比目标高约 2.33 dB，RT60 偏短，C50 偏高。模型建议调整房间效果和噪声比例。
3. **执行**：保持原 RIR，改用 `meeting-mic`，依次进行 80 Hz 高通、250 Hz 低架提升 2 dB、3 kHz 衰减 2 dB、−18 dB 阈值的 3:1 压缩和 −1 dB 限幅。混音偏移 −2.30 dB，设置由 35.403 降至 33.103 dB。
4. **复评**：转写通过，模型认为 SNR 下降、整体改进有限，拒绝修订并停止。**复核发现**：目标为 35.403 dB，修订后实测 35.524 dB，误差从 2.326 缩小至 0.120 dB；RT60 和 C50 也略微接近目标。页面保留模型的实际选择，建议对照试听修订版。

### 04 · fileid_280｜电话效果触发转写校验，保留初版

1. **初版**：外部音色 `whApt-7kXIM`，干声 1.920 秒。用 `RWCP_type1_rir_circle_ane_imp220.wav` 卷积，从 `noise-free-sound-0232.wav` 的 21.252 秒处取背景，成品 2.024 秒。
2. **诊断**：原音长 5.904 秒，初版短 3.880 秒。模型指出停顿、背景和清晰度存在偏差。
3. **执行**：混音设置保持 −0.549 dB，设备切至 `phone`，依次执行 300 Hz 高通、3400 Hz 低通、−18 dB 阈值的 3:1 压缩、−2 dB 限幅和 GSM 全速率编码。时长和停顿保持原样。
4. **复评**：实测 SNR 从 0.853 升至 1.117 dB，偏离目标。SURE 将重复问句转写成 “Oh, do you work this much day?”，触发 `transcript_mismatch`。评审拒绝并停止。

## urgent2024-01 · 最终：初版

音色 vYprUrW8qG0 · 种子 42 · RIR Room070-00073.wav · 背景 music-jamendo-0140.wav

合成文本：These take the shape of a long round arch, with its path high above, and its two ends apparently beyond the horizon.

[原音](media/replica/real-20261218-182535/live-retry/urgent2024-01/original.wav) | [TTS 干声](media/replica/real-20261218-182535/live-retry/urgent2024-01/dry.wav) | [初版](media/replica/real-20261218-182535/live-retry/urgent2024-01/baseline.wav) | [修订 1](media/replica/real-20261218-182535/live-retry/urgent2024-01/rev_1.wav) | [最终选中](media/replica/real-20261218-182535/live-retry/urgent2024-01/selected.wav)

### 实际配方与校验

- 初版：clean，Scaper 设置 -2.475 dB；实测 SNR 与目标相差 2.751 dB。
  起点 → baseline · 接受 · 校验：通过 · 配方：{"device": "clean", "snr_db": -2.475024, "snr_offset_db": 0.0}
- rev_1：设备 clean → clean，Scaper 设置 -5.225 dB（-2.750 dB）；实测 SNR 与目标的差距 2.751 → 1.686 dB。
  baseline → rev_1 · 拒绝 · 校验：transcript_mismatch · 配方：{"device": "clean", "snr_db": -2.475024, "snr_offset_db": -2.75}

### SURE 指标与转写

| SURE 指标 | 原音目标 | baseline | rev_1 | 最终选中 |
| --- | --- | --- | --- | --- |
| snr_db | -2.475 | 0.276 | -0.789 | 0.276 |
| rt60_sec | 0.671 | 0.815 | 0.841 | 0.815 |
| c50_db | 21.047 | 21.162 | 20.379 | 21.162 |
| duration_sec | 6.704 | 7.080 | 7.080 | 7.080 |
| nonspeech_ratio | 0.325 | 0.000 | 0.000 | 0.000 |
| speaker_count | 1 | 2 | 2 | 2 |
| multi_speaker | False | True | True | True |
| gender | male | female | female | female |
| pitch | low | low | low | low |
| overlap_ratio | 0.000 | 0.675 | 0.641 | 0.675 |
| dnsmos_sig | 1.180 | 1.155 | 1.157 | 1.155 |
| music_present | True | True | True | True |
| speech_rate_wpm | 164.100 | — | — | — |
| speech_rate_band | normal | — | — | — |
| external_noise_type | [] | ['music'] | ['music'] | ['music'] |
| noise_composition | [] | ['music'] | ['music'] | ['music'] |
| speech_music_events | ['music', 'singing'] | ['music', 'singing', 'speech'] | ['music', 'singing', 'speech'] | ['music', 'singing', 'speech'] |
| asr_transcript | we take the shape of a long brown touch and have eyeballs and two extra charges | Please take the shape of a long, round arch, half high above. There's two ends coming beyond the roof. | Let's take the shape of a long ride out. It's too easy to be your whole day watching. | Please take the shape of a long, round arch, half high above. There's two ends coming beyond the roof. |

### 逐轮决策（模型原始输出）

1. revision · deepseek-flash：{"accept": true, "stop": false, "reason": "Valid baseline provisionally accepted, but SNR is 0.28 dB vs target -2.48 dB (2.75 dB gap &gt; 1 dB), and there are actionable label mismatches: speaker_count 2 vs 1, overlap_ratio 0.67 vs 0.0, gender female vs male, and nonspeech_ratio 0.0 vs 0.3252."}
1. reasoner · deepseek-flash：{"diagnosis": "Key mismatches: (1) candidate voice is female vs target male—switch to a low-pitched male voice; (2) candidate has 2 speakers and overlap_ratio 0.675 vs target 1 speaker and 0.0 overlap—remove the second/overlapping speaker and use a single track; (3) candidate SNR is 0.28 dB vs target -2.48 dB (~2.75 dB too clean)—lower SNR/raise noise floor by ~2.75 dB and verify the snr_db=-2.475 recipe is actually applied; (4) RT60 is 0.815 s vs target 0.671 s—reduce reverberation by ~0.14 s; (5) nonspeech_ratio is 0.0 vs target 0.325—include ~32.5% non-speech/music/pause content; (6) duration is 7.08 s vs target 6.70 s—trim ~0.38 s; (7) align speech rate to the target normal band (~164 WPM). The small DNSMOS difference should not be optimized."}
1. planner · deepseek-flash：{"action": "edit", "changes": {"snr_offset_db": -2.75}}
1. revision · deepseek-flash：{"accept": false, "stop": true, "reason": "Candidate is marked invalid and is not an improvement over the best history: SNR moved closer to target but RT60 and C50 regressed, while structural mismatches (2 female speakers vs target 1 male speaker, overlap 0.64 vs target 0.0, no nonspeech) remain unchanged; further revision is unlikely to fix these with the current recipe."}

停止原因：Candidate is marked invalid and is not an improvement over the best history: SNR moved closer to target but RT60 and C50 regressed, while structural mismatches (2 female speakers vs target 1 male speaker, overlap 0.64 vs target 0.0, no nonspeech) remain unchanged; further revision is unlikely to fix these with the current recipe. | transcript_mismatch

## urgent2024-02 · 最终：修订 1

音色 EHOolNBKItY · 种子 43 · RIR Room176-00097.wav · 背景 noise-free-sound-0145.wav

合成文本：The little we can do to change but never stop trying it yeah yeah that's great words uh to never stop trying Mike.

[原音](media/replica/real-20261218-182535/live-retry/urgent2024-02/original.wav) | [TTS 干声](media/replica/real-20261218-182535/live-retry/urgent2024-02/dry.wav) | [初版](media/replica/real-20261218-182535/live-retry/urgent2024-02/baseline.wav) | [修订 1](media/replica/real-20261218-182535/live-retry/urgent2024-02/rev_1.wav) | [最终选中](media/replica/real-20261218-182535/live-retry/urgent2024-02/selected.wav)

### 实际配方与校验

- 初版：clean，Scaper 设置 15.830 dB；实测 SNR 与目标相差 4.106 dB。
  起点 → baseline · 接受 · 校验：通过 · 配方：{"device": "clean", "snr_db": 15.830179, "snr_offset_db": 0.0}
- rev_1：设备 clean → clean，Scaper 设置 19.930 dB（+4.100 dB）；实测 SNR 与目标的差距 4.106 → 1.674 dB。
  baseline → rev_1 · 接受 · 校验：通过 · 配方：{"device": "clean", "snr_db": 15.830179, "snr_offset_db": 4.1}

### SURE 指标与转写

| SURE 指标 | 原音目标 | baseline | rev_1 | 最终选中 |
| --- | --- | --- | --- | --- |
| snr_db | 15.830 | 11.724 | 17.505 | 17.505 |
| rt60_sec | 1.134 | 0.691 | 0.704 | 0.704 |
| c50_db | 7.816 | 8.762 | 8.652 | 8.652 |
| duration_sec | 10.441 | 14.440 | 14.440 | 14.440 |
| nonspeech_ratio | 0.079 | 0.440 | 0.434 | 0.434 |
| speaker_count | 2 | 1 | 1 | 1 |
| multi_speaker | True | False | False | False |
| gender | male | male | male | male |
| pitch | low | low | low | low |
| overlap_ratio | 0.000 | 0.000 | 0.000 | 0.000 |
| dnsmos_sig | 1.266 | 3.325 | 3.294 | 3.294 |
| music_present | False | False | False | False |
| speech_rate_wpm | 155.000 | 189.200 | 189.900 | 189.900 |
| speech_rate_band | normal | fast | fast | fast |
| external_noise_type | [] | [] | [] | [] |
| noise_composition | ['formless'] | [] | [] | [] |
| speech_music_events | ['speech'] | ['speech'] | ['speech'] | ['speech'] |
| asr_transcript | the little we can do to change but never stop trying yeah yeah just great words never stop trying mike | The little we can do, to change, but never stop trying it. Yeah, yeah, that's great words. To never stop trying, Mike. | The little we can do, to change, but never stop trying it. Yeah, yeah, that's great words. To never stop trying, Mike. | The little we can do, to change, but never stop trying it. Yeah, yeah, that's great words. To never stop trying, Mike. |

### 逐轮决策（模型原始输出）

1. revision · deepseek-flash：{"accept": true, "stop": false, "reason": "Provisional acceptance of a valid baseline, but SNR is 11.72 dB vs target 15.83 dB (&gt;1 dB gap) and there are actionable mismatches: speaker_count 1 vs 2, nonspeech_ratio 0.44 vs 0.08, duration 14.44s vs 10.44s, and speech_rate fast vs normal. Continue searching rather than stopping."}
1. reasoner · deepseek-flash：{"diagnosis": "Candidate SNR is ~4.1 dB below target (11.7 vs 15.8 dB) despite the clean recipe targeting 15.8 dB, so reduce noise floor or residual background/gain issues to raise SNR. Candidate reverb is too dry/short (RT60 0.69 s vs 1.13 s; C50 slightly high at 8.8 vs 7.8 dB), so increase room size/reverb wet ratio and late reflections. Candidate has only one speaker vs target two with zero overlap: add a second male/low-pitch speaker in non-overlapping turns. Nonspeech ratio is far too high (0.44 vs 0.08) and duration is ~4 s too long (14.4 vs 10.4 s), while speech rate is too fast (189 vs 155 wpm): trim long gaps/trailing silence and slow articulation with brief pauses rather than long silent stretches. Do not chase the target's low DNSMOS by introducing artifacts."}
1. planner · deepseek-flash：{"action": "edit", "changes": {"snr_offset_db": 4.1}}
1. revision · deepseek-flash：{"accept": true, "stop": true, "reason": "Candidate is valid and the best so far: SNR improves from 11.72 dB to 17.50 dB, close to the 15.83 dB target, while speaker count, overlap, music, and intelligibility remain stable; remaining mismatches (speaker count 1 vs 2, fast speech, nonspeech ratio) were unchanged from history, so further SNR-focused revision is not useful."}

停止原因：Candidate is valid and the best so far: SNR improves from 11.72 dB to 17.50 dB, close to the 15.83 dB target, while speaker count, overlap, music, and intelligibility remain stable; remaining mismatches (speaker count 1 vs 2, fast speech, nonspeech ratio) were unchanged from history, so further SNR-focused revision is not useful.

## urgent2024-03 · 最终：初版

音色 B-0yS3O9xOy · 种子 44 · RIR Room191-00091.wav · 背景 noise-free-sound-0110.wav

合成文本：Or two and he you know did whatever like science thing that he did and he's like this is like being a wide receiver and.

[原音](media/replica/real-20261218-182535/live-retry/urgent2024-03/original.wav) | [TTS 干声](media/replica/real-20261218-182535/live-retry/urgent2024-03/dry.wav) | [初版](media/replica/real-20261218-182535/live-retry/urgent2024-03/baseline.wav) | [修订 1](media/replica/real-20261218-182535/live-retry/urgent2024-03/rev_1.wav) | [最终选中](media/replica/real-20261218-182535/live-retry/urgent2024-03/selected.wav)

### 实际配方与校验

- 初版：clean，Scaper 设置 35.403 dB；实测 SNR 与目标相差 2.326 dB。
  起点 → baseline · 接受 · 校验：通过 · 配方：{"device": "clean", "snr_db": 35.403491, "snr_offset_db": 0.0}
- rev_1：设备 clean → meeting-mic，Scaper 设置 33.103 dB（-2.300 dB）；实测 SNR 与目标的差距 2.326 → 0.120 dB。
  baseline → rev_1 · 拒绝 · 校验：通过 · 配方：{"device": "meeting-mic", "snr_db": 35.403491, "snr_offset_db": -2.3}

### SURE 指标与转写

| SURE 指标 | 原音目标 | baseline | rev_1 | 最终选中 |
| --- | --- | --- | --- | --- |
| snr_db | 35.403 | 37.729 | 35.524 | 37.729 |
| rt60_sec | 0.920 | 0.833 | 0.837 | 0.833 |
| c50_db | 0.870 | 3.675 | 3.590 | 3.675 |
| duration_sec | 6.520 | 7.400 | 7.400 | 7.400 |
| nonspeech_ratio | 0.000 | 0.103 | 0.101 | 0.103 |
| speaker_count | 1 | 1 | 1 | 1 |
| multi_speaker | False | False | False | False |
| gender | male | male | male | male |
| pitch | low | low | low | low |
| overlap_ratio | 0.000 | 0.000 | 0.000 | 0.000 |
| dnsmos_sig | 1.199 | 2.451 | 2.755 | 2.451 |
| music_present | False | False | False | False |
| speech_rate_wpm | 209.500 | 258.800 | 258.800 | 258.800 |
| speech_rate_band | fast | fast | fast | fast |
| external_noise_type | [] | [] | [] | [] |
| noise_composition | [] | [] | [] | [] |
| speech_music_events | ['speech'] | ['singing', 'speech'] | ['singing', 'speech'] | ['singing', 'speech'] |
| asr_transcript | and he you know did whatever like science technically did he's like this is like being a wide receiver | or two and he you know did whatever like science thing that he did and he's like this is like being a wide receiver and | or two and he you know did whatever like science thing that he did and he's like this is like being a wide receiver and | or two and he you know did whatever like science thing that he did and he's like this is like being a wide receiver and |

### 逐轮决策（模型原始输出）

1. revision · deepseek-flash：{"accept": true, "stop": false, "reason": "Valid baseline with preserved single male low-pitch speaker, no overlap or music; SNR is 37.73 dB versus target 35.40 dB (+2.33 dB, exceeding the 1 dB tolerance), so continue to refine SNR while avoiding DNSMOS chasing."}
1. reasoner · deepseek-flash：{"diagnosis": "Controllable mismatches: (1) The bounded recipe uses device=clean, producing an over-clean, over-dry candidate: SNR 37.73 dB vs target 35.40 dB (~2.3 dB too high), RT60 0.833 s vs 0.920 s (too short), and C50 3.68 dB vs 0.87 dB (too clear). Use the room/reverb device path and lower the effective SNR via the bounded SNR offset/noise floor rather than chasing the target DNSMOS. (2) Duration is 7.40 s vs 6.52 s, with nonspeech_ratio 10.3% vs 0%: trim leading, trailing, and internal non-speech/silence and shorten content by roughly 20%. (3) Speech rate is 258.8 wpm vs 209.5 wpm (~23% too fast): slow TTS or time-stretch toward ~210 wpm while keeping the fast-band style. (4) DNSMOS_sig is 2.45 vs 1.20, but this gap should not be optimized or deliberately degraded."}
1. planner · deepseek-flash：{"action": "edit", "changes": {"device": "meeting-mic", "snr_offset_db": -2.3}}
1. revision · deepseek-flash：{"accept": false, "stop": true, "reason": "Candidate is valid and matches the best history on all key labels (1 male low-pitch speaker, no overlap/music), but it is not an improvement: SNR is ~2.2 dB lower (35.52 vs 37.73 dB) while only DNSMOS is higher, which should not be optimized. No meaningful gain from further revision, so stop."}

停止原因：Candidate is valid and matches the best history on all key labels (1 male low-pitch speaker, no overlap/music), but it is not an improvement: SNR is ~2.2 dB lower (35.52 vs 37.73 dB) while only DNSMOS is higher, which should not be optimized. No meaningful gain from further revision, so stop.

## urgent2024-04 · 最终：初版

音色 whApt-7kXIM · 种子 45 · RIR RWCP_type1_rir_circle_ane_imp220.wav · 背景 noise-free-sound-0232.wav

合成文本：Oh, dear me, what's this, what's this!

[原音](media/replica/real-20261218-182535/live-retry/urgent2024-04/original.wav) | [TTS 干声](media/replica/real-20261218-182535/live-retry/urgent2024-04/dry.wav) | [初版](media/replica/real-20261218-182535/live-retry/urgent2024-04/baseline.wav) | [修订 1](media/replica/real-20261218-182535/live-retry/urgent2024-04/rev_1.wav) | [最终选中](media/replica/real-20261218-182535/live-retry/urgent2024-04/selected.wav)

### 实际配方与校验

- 初版：clean，Scaper 设置 -0.549 dB；实测 SNR 与目标相差 1.402 dB。
  起点 → baseline · 接受 · 校验：通过 · 配方：{"device": "clean", "snr_db": -0.549004, "snr_offset_db": 0.0}
- rev_1：设备 clean → phone，Scaper 设置 -0.549 dB（+0.000 dB）；实测 SNR 与目标的差距 1.402 → 1.666 dB。
  baseline → rev_1 · 拒绝 · 校验：transcript_mismatch · 配方：{"device": "phone", "snr_db": -0.549004, "snr_offset_db": 0.0}

### SURE 指标与转写

| SURE 指标 | 原音目标 | baseline | rev_1 | 最终选中 |
| --- | --- | --- | --- | --- |
| snr_db | -0.549 | 0.853 | 1.117 | 0.853 |
| rt60_sec | 0.509 | 0.536 | 0.683 | 0.536 |
| c50_db | 23.655 | 18.636 | 18.443 | 18.636 |
| duration_sec | 5.904 | 2.024 | 2.024 | 2.024 |
| nonspeech_ratio | 0.480 | 0.224 | 0.244 | 0.224 |
| speaker_count | 1 | 1 | 1 | 1 |
| multi_speaker | False | False | False | False |
| gender | female | female | female | female |
| pitch | low | low | low | low |
| overlap_ratio | 0.000 | 0.000 | 0.000 | 0.000 |
| dnsmos_sig | 1.178 | 1.736 | 1.764 | 1.736 |
| music_present | False | False | False | False |
| speech_rate_wpm | — | — | — | — |
| speech_rate_band | — | — | — | — |
| external_noise_type | [] | ['channel_environment'] | [] | ['channel_environment'] |
| noise_composition | [] | ['channel_environment'] | [] | ['channel_environment'] |
| speech_music_events | ['speech'] | ['speech'] | ['speech'] | ['speech'] |
| asr_transcript | oh天 what's this what's this | oh damn what's this what's this | Oh, do you work this much day? | oh damn what's this what's this |

### 逐轮决策（模型原始输出）

1. revision · deepseek-flash：{"accept": true, "stop": false, "reason": "Valid baseline matching speaker count, gender, pitch, overlap, and music flags, so provisionally accepted. However, measured SNR (0.85 dB) is 1.40 dB above target (-0.55 dB), exceeding the 1 dB tolerance, and duration/nonspeech ratio differ notably; continue searching for a closer match."}
1. reasoner · deepseek-flash：{"diagnosis": "Mismatches are duration, noise/SNR, clarity, and non-speech content, not speaker identity. The candidate is 2.024 s vs target 5.904 s, so the source/segment selection is truncating or sampling far too little audio; extend to a ~5.9 s single-speaker female-low segment with comparable pause structure. Non-speech ratio is 0.224 vs 0.480, so add/retain more silence and pauses rather than filling with speech or noise. SNR is 0.853 dB vs target -0.549 dB, but the recipe already requests snr_db=-0.549 with snr_offset_db=0.0 and device=clean; the clean path is likely bypassing noise injection or the noise bed is too weak, so realize the requested SNR with actual background noise instead of a clean device. C50 is 18.64 dB vs 23.65 dB while RT60 is only slightly high at 0.536 s vs 0.509 s, indicating too much early reflection/diffuse energy or an over-distant/wrong RIR profile; use a closer/drier RIR with stronger direct sound and slightly shorter RT60. Do not target DNSMOS directly."}
1. planner · deepseek-flash：{"action": "edit", "changes": {"device": "phone"}}
1. revision · deepseek-flash：{"accept": false, "stop": true, "reason": "Candidate is marked invalid, so it cannot be accepted despite being slightly higher in SNR; the prior best remains preferable and further revision is not useful without a diagnosis."}

停止原因：Candidate is marked invalid, so it cannot be accepted despite being slightly higher in SNR; the prior best remains preferable and further revision is not useful without a diagnosis. | transcript_mismatch
