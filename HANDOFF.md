# Audio Replica Agent 交接文档

更新时间：2026-12-19

## 1. 项目目标

本项目实现单样本细粒度原音频复原 Agent：输入原音频的 SURE tagger 标签和文本，经过多轮 `Perception → Reasoner → Planner → Executor → Revision`，逐层调整说话人、TTS、对话编排、语速停顿、RIR、背景和设备链，生成听感接近原音频的候选。

最终验收标准：四条目标音频全部通过用户听检。SURE 指标和硬门禁用于筛选候选，不能替代用户听检。

## 2. 仓库与边界

- 当前仓库：`/hpc_stor01/home/huifei.wang_sx/cwh/audio-replica-agent`
- 兄弟仓库：`tts-asr-data-agent`、`X-EDIT`、`dots-tts`、`qwen3-tts`
- Web 根目录：`/hpc_stor01/home/huifei.wang_sx/cwh/tts-asr-data-agent/outputs/demo_similar_audio/web`
- 目标网页：`http://10.8.161.5:18080/#replica`
- 报告入口：`http://10.8.161.5:18080/REPLICA_REPORT.md`
- 真实运行目录：`audio-replica-agent/runs/real-20261218-182535`

项目保持独立仓库，后续定型配方再同步到 `tts-asr-data-agent` 的批量产线。

## 3. 已确认的设计决策

- 第一版使用纯文本 DeepSeek 作为 Reasoner、Planner、Judge。
- 第一版暂不加入 Qwen3-Omni 和 captioner。
- 客观感知以 SURE tagger 为主，第一版优先使用说话人数和性别标签。
- 输入支持原音频标签，以及 captioner 或 SURE 标签格式的扩展入口；当前真实运行采用 SURE 标签。
- 合成使用外部素材生成，暂未采用原音频局部复用作为默认路径。
- 目标兼容两方面：尽量保留原音频声学特征，同时保持合成音频自然、可懂、无明显过处理。
- 说话人数和性别组合属于硬门禁。
- 最终时长比例硬门禁为 `0.85–1.15`，优化目标接近 `1.0`，优先控制在 ±5%。
- 背景音乐优先使用纯音乐或环境声；带 singing 的素材仅在原音频 SURE 明确标记 singing 时允许进入候选。
- 任何候选都需要保留完整转录词序；结构调整不能静默丢词。

## 4. 当前动作空间

Planner 已支持以下结构化动作：

- `reselect_speaker`：从外部 speaker pool 重选说话人。
- `voice_design`：调用 Qwen3-TTS VoiceDesign 设计新音色。
- `add_speaker` / `remove_speaker`：增加或移除说话人。
- `arrange_turns`：切分、合并、重排和更新对话 turn，设置 speaker、rate、pause。
- `edit_audio`：调用 Dots TTS Editor，支持受控的 rate、pitch、emotion、pause 标签。
- `select_rir`：切换 RIR。
- `select_background`：切换背景类别或具体素材。
- `set_audio`：调整设备链和 SNR。
- `clear_edits`：清除继承的全局编辑。

重点代码入口：

- `audio_replica/actions.py`：动作 schema、校验和执行。
- `audio_replica/live_decisions.py`：DeepSeek Reasoner/Planner/Judge 提示词和决策解析。
- `audio_replica/controller.py`：多轮闭环控制、候选选择和停止条件。
- `audio_replica/real_batch.py`：真实批量运行入口和候选渲染。
- `audio_replica/render.py`：TTS、VoiceDesign、编辑器和声学链渲染。
- `audio_replica/live_tags.py`：SURE 真实打标和批处理。
- `audio_replica/sync_web.py`：网页和 Markdown 报告同步。

## 5. 真实运行状态

最近一次真实运行目录：

```text
/hpc_stor01/home/huifei.wang_sx/cwh/audio-replica-agent/runs/real-20261218-182535
```

主要 review：

- `v2-listen-r2`：自适应多轮修订。
- `v2-voices`：外部 speaker 与 VoiceDesign 的受控对照试验。

当前结论：

| 样本 | 当前客观状态 | 后续要求 |
|---|---|---|
| `urgent2024-01` | 在 `v2-listen-r2` 中通过说话人数、性别、时长和转录硬门禁 | 需要用户听检 |
| `urgent2024-02` | 仍检测为单男声，目标要求男声+女声；转录也失败 | 修复双说话人 TTS 渲染后重跑 |
| `urgent2024-03` | 完整自适应运行在停止前尚未收尾；Voice trial 有候选通过客观门禁 | 重新生成并听检 |
| `urgent2024-04` | 在 `v2-listen-r2` 中通过硬门禁，时长比例约 `0.993` | 需要用户听检 |

`v2-voices` 的候选属于受控对照结果，不能直接视为最终用户验收结果。当前网页和最终 Markdown 报告尚未按四条最终候选定稿发布。

## 6. 已停止的 HPC 任务

用户要求暂停低 GPU 利用率任务，以下任务已停止：

- `job-179764414372390378322-huifei`
- `job-179764835205228821272-huifei-wang-sx`

停止后 `vc list` 为空。后续提交任务前，先确认 GPU 利用率和任务阶段，低 GPU 利用率任务暂停启动。

## 7. 低 GPU 利用率原因

原运行把完整 Agent 流程放在单卡 GPU 作业中，但流程包含大量 CPU 和等待阶段：

- DeepSeek 调度和响应等待。
- SURE manifest 准备、结果解析和文件读写。
- SoX 重采样、tempo、静音处理。
- RIR、Scaper、Pedalboard 和混音。
- 模型启动和权重加载。
- 候选报告写盘。

只有 TTS、VoiceDesign 和部分 SURE 推理阶段持续使用 GPU，因此单卡任务的 GPU 利用率会明显波动。后续应把 CPU 阶段移到登录节点或 CPU 任务，把 GPU 任务集中用于批量模型推理，并减少重复加载模型。

## 8. 当前关键遗留问题

### 8.1 双说话人渲染

`urgent2024-02` 的 Planner 已经生成两名说话人和两段 turn，但真实 dry 音频仍被 SURE 识别为单男声。需要重点检查：

- `audio_replica/real_batch.py` 的多 turn 渲染路径。
- `audio_replica/tts_adapters.py` 的 voice slot 传递。
- Dots TTS 是否对第二个 turn 复用了第一个 voice。
- 编辑器应用到整段 dialogue 后，是否覆盖了第二个 speaker。
- dry 音频与 mix 音频的 16 kHz SURE 标签是否一致。

要求：在候选进入后续 RIR、背景和设备链前，先确认 dry 音频已经包含目标数量和性别组合。

### 8.2 remove_speaker 语义

当前动作执行逻辑原本会删除被移除 speaker 的 turn。真实运行要求保留所有转录词，因此建议完成以下修改：

- 增加可选 `reassign_to`。
- 删除 speaker 前，把其 turn 改派到指定 speaker。
- 删除后再做 speaker index 重映射。
- `reassign_to` 指向被删除 slot 或越界时返回结构化动作错误。
- 保留旧单元测试所需的独立默认语义，真实运行强制要求词序完整。

### 8.3 动作错误处理

`actions.execute_operations` 的结构化输入错误应作为 `action_error` 返回给 Controller，触发一次重新规划。编辑器指令需要在进入渲染前校验，只允许当前 `_edit_instruction` 支持的 rate、pitch、emotion、pause 控件。

## 9. 验证与运行命令

运行单元测试：

```bash
cd /hpc_stor01/home/huifei.wang_sx/cwh/audio-replica-agent
python3 -m unittest discover -s tests -q
```

登录节点缺少部分音频 Python 依赖时，使用已验证环境：

```bash
/hpc_stor01/home/huifei.wang_sx/cwh/dots-tts/.venv-k100/bin/python -m unittest discover -s tests -q
```

查看 HPC 任务：

```bash
vc list
vc logs --task <task-id> --lines 80
```

提交新任务前必须满足：

- 先检查 `vc list` 和 GPU 利用率。
- 先用短时 smoke test 验证模型阶段的 GPU 使用情况。
- 把 SoX、RIR、Scaper、报告和文件整理放到 CPU 阶段。
- 每个 GPU 任务集中处理模型推理，确保单卡资源得到有效使用。
- 新运行使用新的 review 名称和独立目录，保留旧历史。

## 10. 最终交付步骤

1. 修复双说话人 dry 渲染和 `remove_speaker` 词序保留。
2. 在本地测试动作 schema、controller 错误恢复和四条音频的 recipe。
3. 设计 CPU/GPU 分离的运行脚本，先做 GPU 利用率 smoke test。
4. 重新运行四条样本，收集 baseline、每轮候选、SURE 标签和 DeepSeek 决策。
5. 仅选择通过硬门禁且经过人工复核的候选。
6. 生成每条音频的完整 Markdown 编辑历史。
7. 同步网页试听版本和报告。
8. 把四条音频链接交给用户逐条听检，等待用户确认后再宣布最终验收完成。

## 11. 交接原则

- 保留所有历史运行目录和 trace。
- 不把客观门禁通过写成听感验收通过。
- 不提交低 GPU 利用率的完整流程任务。
- 不直接修改 `tts-asr-data-agent` 主系统。
- 任何新候选都记录完整动作、输入、输出、音频 hash 和 SURE 结果。

## 12. 接手后的最新进展（2026-12-19）

### 12.1 代码修复（已通过 122 个单元测试，系统 python 与 `.venv-k100` 均通过）

- 8.1 多说话人 dry：确认多轮 TTS 使用不同 voice；根因是旧运行把全局 `edit_audio` 作用于整段双人 dry，`dots.tts.edit` 吞掉第二段。现在 `actions.execute_operations` 对多说话人对话拒绝全局 `edit_audio`（要求逐 turn 控件），`real_batch._validate_recipe` 保留渲染前保护。
- 8.1 dry 预检：`gates.dry_speaker_precheck` + `CandidateAssetRenderer` 在 RIR/背景/设备链之前用 SURE 分组标签校验目标说话人数与性别组成；失败时跳过 chain，返回 `dry_precheck` 候选（含 dry/asset 记录与 `speaker_source=tts` 诊断），Controller 标记无效并允许重规划。
- 8.2 `remove_speaker`：新增可选 `reassign_to`，先把被移除 slot 的 turn 改派再重映射索引；指向被删 slot 或越界在 executor 抛结构化错误；无 `reassign_to` 保持旧默认语义。真实运行通过 `RealActionRuntime.expected_text` 强制完整词序，丢失词序会作为 `action_error` 触发重规划。
- 8.3 动作校验与编辑器控件：`actions.validate_edit_control` / `compile_edit_instruction` 在 schema 与执行阶段校验 `rate/pitch/emotion/pause` 控件（pause 位置按真实文本检查）；`execute_operations` 的结构化执行错误由 Controller 记录为 `action_error` 并重新规划。

### 12.2 CPU/GPU 分离运行

新增 `audio_replica/gpu_queue.py`、`audio_replica/gpu_client.py`、`scripts/gpu_inference_worker.py`、`scripts/run_replica_split.py` 与 `tests/test_gpu_queue.py`：

- CPU 编排（real_batch、SoX、RIR/背景/设备链、DeepSeek、SURE 批处理）在登录节点运行；只有 `dots.tts`/`dots.tts.edit` 通过原子 JSON 文件队列发往 VC GPU worker。worker 在任务内懒加载模型一次，记录每任务耗时与 GPU 利用率，支持 idle timeout 与停止 marker。
- 2026-12-19 smoke（`v3-split-smoke2.gpu`）：模型加载 TTS 145s / edit 126s（一次性），torch 导入约 90s；生成阶段 TTS 13–47s、edit 33s，GPU 利用率峰值 40–49%（采样平均约 20%）。3 个请求全部成功。
- 2026-12-19 正式运行 `v3-split`（`--max-revisions 5 --skip-publish`，worker 共处理 4 次 TTS、无编辑请求）。三轮 `action_error` 均成功恢复：02 rev_2 与 03 rev_1 的 pause 控件越界、04 rev_1 尝试丢 turn 违反词序保留。

### 12.3 `v3-split` 客观结果（四条均通过硬门禁，等待用户听检）

| 样本 | 选中 | 时长比 | 说话人数/性别 | 转写相似度 | 主要剩余软差异 |
| --- | --- | --- | --- | --- | --- |
| urgent2024-01 | rev_1 | 0.952 | 1 男 | 0.864 | RT60 0.19 vs 0.67s；C50 31.7 vs 21.0 dB |
| urgent2024-02 | rev_3 | 1.015 | 2 人 男+女 | 0.978 | 背景关闭，SNR 56.5 vs 15.8 dB；RT60 0.72 vs 1.13s |
| urgent2024-03 | rev_3 | 0.998 | 1 男 | 1.000 | RT60 0.026 vs 0.92s；C50 39.7 vs 0.87 dB |
| urgent2024-04 | rev_3 | 0.996 | 1 女 | 1.000 | RT60 0.16 vs 0.51s；SNR −2.38 vs −0.55 dB |

- 报告与网页已同步：`http://10.8.161.5:18080/#replica`、`http://10.8.161.5:18080/REPLICA_REPORT.md`、归档页 `http://10.8.161.5:18080/replica-real-20261218-182535--v3-split.html`；各条选中音频在 `media/replica/real-20261218-182535/v3-split/urgent2024-0X/selected.wav`。
- 运行数据：新 review 目录 `runs/real-20261218-182535/v3-split/`；队列与日志 `runs/real-20261218-182535/v3-split.gpu/`；人工说明 `reports/real-20261218-182535-v3-split.md`。
- 当前 `vc list` 为空，无遗留进程/任务。下一步只需用户逐条听检确认；若用户不满意（尤其 02 背景缺失/SNR 过高、03/04 混响偏短），可在新 review 名称下继续迭代，不要据此宣布最终验收完成。

## 13. 停顿软门禁与感知/编辑能力审计（2026-12-20）

### 13.1 停顿软门禁（非硬门禁）

- `profile.normalize` 先把 SURE `silence_segments` 预处理为：`leading_silence_sec`、`trailing_silence_sec`、`internal_silence_sec`、`max_internal_pause_sec`、`internal_pause_count`；缺少 duration 或 segments 为 `None` 时保持 `None`，不伪造为 0。`profile.compare` 在 instance 模式展示这些字段，在 distribution 模式连同 `silence_segments` 一起忽略。
- `gates.evaluate_pause_gate` 新增非硬诊断：leading/trailing 容差 0.50s，internal total / max internal 容差 0.75s；输出 `evaluated/passed/failures/tolerances/target/candidate/deltas`，失败名为 `leading_silence_mismatch`、`trailing_silence_mismatch`、`internal_silence_mismatch`、`max_internal_pause_mismatch`。它不参与 `hard_gates.passed`，不改变 `valid` 和候选选择；缺少标签时 `evaluated=false, passed=null`。
- `controller` 将结果放在候选 `soft_gates.pause`，同步传给 Revision/Reasoner/Planner 的 evidence/history 与网页报告详情；`live_decisions` 的允许指标加入 derived pause 字段、`speaker_volume`、`silence_ratio`，并修正 SURE 实际标签 `pitch=mid/variable`、`speech_rate_band=variable` 被过滤的问题。
- `actions.compile_edit_instruction` 的 pause 越界错误现在给出合法词位置范围；`actions.execute_operations` 拒绝在 turns 变更后给最后一个 turn 设置非零 `pause_sec`，防止再次用尾部留白凑时长。实际停顿修改通过 Dots TTS Edit（逐 turn `turn.edit` 或单说话人 `edit_audio` 的 `pause:N:ins|red:level`、`rate`、`pitch`、`emotion` 控件）完成。
- 对旧 `v3-split` 结果仅做离线重算（不覆盖历史）：新软门禁 01/02/04 未通过、03 通过；urgent2024-04 rev_3 的 leading/trailing/internal/max = 0.77/3.12/0/0 vs 目标 1.05/0.95/0.83/0.82s，尾部留白问题被明确标出。

### 13.2 SURE 感知能力审计

- 当前 SURE tagger 有音高（`speaker.profiles[].pitch`，由 F0 中位数分档：low <140Hz、mid 140–220Hz、high >220Hz；公开输出不含精确 Hz，内部 details 才有 `pitch_hz_median`），没有情绪/arousal/valence 检测；SURE 文档也把 `emotion/accent/age` 列为未由现有模型推断的属性。Dots TTS Edit 的 `emotion` 控件目前无法被感知验证。
- 已感知且可编辑：speaker_count/gender（reselect/add/remove/voice_design）、pitch band（Dots edit pitch/voice）、speech_rate（turn rate / Dots edit rate，短句常为 null）、SNR（set_audio/背景）、RIR 的 rt60/c50（select_rir 离散选择）、背景类别/music/noise/speech_music_events（select_background 受目录和 singing 策略约束）、silence pause（Dots edit pause + 新的 derived 指标）。
- 已感知但只能间接或暂不能直接编辑：DNSMOS 四项与 far_field（只能通过 device/SNR/RIR/背景间接影响，且策略上不追 DNSMOS）；speaker_volume（无直接响度/LUFS 控制，仅 turn gain_db 影响相对音量）；overlap_ratio / speaker_change / speaker_change_count（仅能通过 start_sec/turn 结构间接影响）；房间/身体细粒度 tail 与 device 类型（无 device 标签本身）；external_noise_type/noise_composition 的细粒度混合（只能选现有资产/类别）；asr_transcript 与 word_count/filler/repetition/punctuation/language 等文本派生项（真实运行硬保留词序，不能改词）。
- 编辑能力尚未被感知或仅粗粒度感知：Dots TTS Edit 的 `emotion`（完全无感知）；`pitch` 半音编辑（只有 low/mid/high，无连续 Hz/半音验证）；`rate`（短句 WPM 为 null，无逐词时间戳）；`pause`（仅有 VAD silence_segments 聚合，无逐词停顿位置）；`gain_db`（无绝对 LUFS）；`start_sec`/turn 对齐（无逐 turn/逐词时间戳）；VoiceDesign `instruct` 的 accent/age/style/emotion（SURE 无这些标签）；`edit_audio source=mix` 的局部编辑保持度与 xvector/音色相似度（无 speaker similarity 指标）。


## 14. GPU 利用率门控与逐轮修订展示（2026-12-20）

- 新增 `audio_replica/gpu_gate.py` 的 `UtilizationGate` 和 worker 后台采样：GPU worker 每 2 秒采样 `torch.cuda.utilization`，保存滚动窗口平均值；连续空闲满 `window_sec`（默认 120s）且滚动平均利用率低于 `min_utilization_pct`（默认 50%）时，worker 在请求之间优雅退出，`stopped.json.reason="gpu_util_gate"`，不打断正在执行的推理请求。`run_replica_split.py` 新增 `--gpu-util-min`、`--gpu-util-window` 并将配置写入队列 `meta.json`；快照记录在 `heartbeat.json`、`stopped.json` 和 `worker.log`。新增 `tests/test_gpu_gate.py`。
- `sync_web` 的逐轮音频区给每个 revision 标明“硬门禁通过/硬门禁未通过/动作执行失败”，无音频的 action_error 候选显示占位说明；所有已有音频的 revision（无论是否通过硬门禁）都放入网页对比区，便于试听编辑改进。
- 2026-12-20 收到管理员低利用率警告后已立即停止 `replica-gpu-4434623c59` 并确认无遗留 GPU 任务/进程。修复了提示词中“非硬停顿软门禁阻止接受有效候选”和“Reasoner/Planner 误以为可改词序/修剪 RIR 尾音”的问题；该修复已提交 GitHub main（`9200fe3`）。`v4-split` 已发布到 18080 与 GitHub Pages，其中 01/03 通过硬门禁，02/04 明确标为试听候选。