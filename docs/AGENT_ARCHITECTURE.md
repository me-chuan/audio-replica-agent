# Agent 架构与动作空间（V2）

本文记录当前代码中的闭环结构、SURE 接入方式、确定性动作执行器、硬验收门槛、背景策略和可执行编辑范围。V2 以 `real_batch` 真实批次与通用 `run` 控制器为主，旧 `cases.json`/`fresh/generated.jsonl` 批次保持可运行。

## 目标与边界

Agent 面向单条音频进行迭代复原：以目标音频对应的 SURE 标签为目标画像，通过合成候选、候选打标和文本 LLM 决策逐步调整配方。LLM **只输出结构化 JSON 动作**，所有校验、资产解析、配方变更、音频渲染和模型调用都由 deterministic executor 执行；LLM 不接触路径、转写或 shell 命令。

控制闭环按角色拆分为 Reasoner、Planner、Revision Judge：

- `reasoner`：根据 SURE 指标、硬门槛结果、时长比评分和 `speaker_source` 诊断给出文字诊断。
- `planner`：只输出 `edit` / `stop`（通用控制器另有 `probe`）；`edit` 可包含 `base_id`（`"best"` 表示回退到当前最佳候选）、按顺序叠加的 `operations` 或兼容旧格式的 `changes`。
- `revision`：给出 `accept` / `stop` / `reason`；但 `accept` 不能覆盖任何硬门槛，硬门槛失败的候选始终无效，baseline 也走同一套门槛。

## 闭环架构

```mermaid
flowchart TD
    A[目标 SURE 标签、目标时长与显式配置/资产目录] --> B[Renderer：渲染候选，记录输入输出资产]
    B --> C[SURE：混音打标；可选干声分组打标]
    C --> D[确定性评估：基础音频、转写、硬门槛、时长比评分]
    D --> E[Reasoner：诊断差异与 speaker_source]
    E --> F[Planner：结构化动作或停止]
    F -->|edit/operations| G[Deterministic Executor：校验动作并解析资产/配方]
    G -->|rollback base_id=best| B
    F -->|stop| H[Revision Judge：选定满足硬门槛的候选]
    D --> I[Revision Judge：评审候选]
    I -->|accept 且硬门槛通过| J[更新最佳候选并复制 best.wav]
    I -->|拒绝| E
```

实际控制顺序：

1. 评估 baseline：执行与后续候选相同的 `evaluate` 路径（基础 WAV、转写、硬门槛、时长比评分、可选干声诊断）。baseline 硬门槛失败时不会被接受，也不会写 `best.wav`。
2. Revision Judge 为候选给出 accept/stop/理由；只有 `ok == True`（基础音频 + 转写 + 硬门槛全部通过）且 Judge accept 才更新最佳候选。
3. 对当前候选调用 Reasoner 生成诊断，再调用 Planner 输出结构化动作或停止。
4. `edit` 动作经 deterministic executor 分层应用到 `base_id` 对应配方（默认为当前候选；`"best"` 回退最佳候选），产生新候选并重新渲染/打标。
5. 达到默认最多 5 轮、Planner/Judge 停止或配置的连续拒绝上限时结束；结果记录候选历史、动作记录、输入输出资产、硬门槛结果、评分、诊断和最佳候选。

## 硬验收门槛（不可被 LLM 覆盖）

以下门槛在基础音频检查（PCM/可听/无严重削波）和转写一致性（ASR 转写相似度）通过后执行；任何一项失败，候选 `valid=False`、`hard_gates.passed=False`、`review.accept=False`，不会成为最佳候选：

1. **说话人数量**：候选 SURE `speaker_count` 必须存在且等于目标 `speaker_count`。目标或候选缺失标签均按失败处理。
2. **逐说话人 gender 组成**：目标与候选的 `speaker.profiles` 必须都存在、数量与 `speaker_count` 一致、每个 profile 的 `gender` 都是已知 `male`/`female`，且排序后的 gender 多重集合完全一致。`None`/`unknown`/缺失/数量不一致都失败（缺失标签标记为不可验收）。
3. **时长比**：`duration_ratio = 成品 WAV 时长 / 原音时长`，必须落在闭区间 `[0.85, 1.15]`。原音时长来自 `original_duration_sec`（real_batch 取 `case.source.duration_sec`；CLI 参考音优先取 WAV 时长），缺失则失败。

**时长比优化分数**：`duration_ratio_score = max(0, 1 - |ratio - 1|)`，记录在候选 `optimization`（以及顶层 `duration_ratio` / `duration_ratio_score` 摘要）中；它只作为优化分数向 1 靠近，不替代上面的区间硬门槛。

失败原因以 `hard_gate:<reason>` 写入候选 `issues`，例如：
`hard_gate:speaker_count_mismatch`、`hard_gate:missing_gender`、`hard_gate:target_missing_gender_composition`、`hard_gate:duration_ratio_out_of_range`。

## 干声/混音分别打标与归因

当配置启用 `dry_tagging`（默认 `groups: ["speaker"]`）且渲染结果记录了 `dry_audio` 时：

- 混音使用完整 SURE 标签；干声通过已有 SURE wrapper 的 `TAGGER_ONLY_TAGS` 分组能力单独打标（`BatchedSure.tagger(path, groups=[...])`）。
- 控制器比较目标、干声、混音的 `speaker_count` 与逐说话人 gender：
  - 干声匹配目标而混音不匹配 → `speaker_source.source = "background"`（背景引入额外说话人或改变性别组成）。
  - 干声已不匹配而混音与干声同错 → `"tts"`（TTS 音色/轮次编排问题）。
  - 两者都错且混音进一步改变 → `"tts+background"`。
  - 均匹配 → `"none"`；标签缺失 → `"unknown"`。
- 结果写入候选 `diagnostics.speaker_source`，并进入 Reasoner/Planner 证据。

## Singing 与背景选择策略

策略由 deterministic 代码执行（`audio_replica/backgrounds.py`），不依赖 LLM 自觉：

- 只有目标 SURE 标签明确包含 `singing`（`speech_music_events` 中出现 `singing`）时，才允许选择 `singing` 类别或带唱背景资产。
- 目标没有显式 `singing` 时，只允许纯音乐/环境音类别：`music`、`formless`、`nature`、`mechanical`、`animal`、`channel_environment`；`singing` 与 `speech` 均拒绝（`BackgroundPolicyError`）。
- 目标允许 singing 时，按类别选择会优先低干扰 singing：依据资产元数据 `low_interference` / `interference` / `interference_score`，其次配置 `low_interference_singing` 优先列表，再按稳定 id 确定性选择。显式请求禁用唱背景类别在不允许时直接失败，不静默替换成其他类别。
- 支持按类别或按资产 id/index 选择；候选记录所选资产的 id、category、path、sha256、`low_interference`、策略判定和选择原因。

## 结构化 Planner 动作

LLM 输出必须通过严格 JSON schema 校验（`audio_replica/actions.py`）。`action` 为 `edit` 或 `stop`；也接受原子动作简写（如 `{"action":"select_rir","rir":0}`），归一化为 `edit` + 单 operation。`edit` 至少包含非空 `changes` 或 `operations`；`stop` 可带 `reason`。

`operations` 最多 8 个，按顺序分层叠加在父配方上：

| operation type | 字段 | 作用 |
| --- | --- | --- |
| `set_audio` | `device?`, `snr_db?`, `snr_offset_db?` | 设备预设与 SNR/混音偏移；`device` 必须在配置的 `device_presets` 内，`snr_db ∈ [-10,40]`、`snr_offset_db ∈ [-12,12]` |
| `reselect_speaker` | `speaker?`（默认 0）, `voice_id` 或 `voice_index` | 从配置的 external speaker catalog 重选外部说话人；资产与路径由 catalog 解析 |
| `voice_design` | `speaker?`, `instruct`, `language?`, `seed?` | 用 Qwen3-TTS VoiceDesign 设计/替换说话人；仅当本地适配器探测到可运行 runtime+model 时可执行，否则抛明确 `VoiceDesignUnavailableError` |
| `add_speaker` | `voice_id`/`voice_index` 或 `instruct`(+`language?`,`seed?`), `turns?` | 增加说话人槽位，可同时追加对话轮次 |
| `remove_speaker` | `speaker` | 删除说话人槽位、其轮次并重映射其余轮次 speaker 索引；不可删除最后一个说话人 |
| `arrange_turns`（别名 `orchestrate_turns`） | `turns?` 或 `add_turns` / `update_turns` / `remove_turns` / `split_turns` | 对话轮次编排；`split_turns {index, at_word, speaker?, pause_sec?}` 可按词边界拆分已有轮次并分配说话人，无需 LLM 看到转写文本 |
| `edit_audio` | `instruction`, `source?`（`dry` 默认或 `mix`）, `source_text?`, `target_text?`, `seed?`, `num_steps?` | 追加调用 `dots.tts.edit` / 配置的 `edit_command` 做指令式音频编辑；干声阶段在混响背景前执行，混音阶段在最终输出上执行 |
| `select_rir` | `rir`（`null` 禁用，或 catalog index/id） | 从 RIR catalog 选择/禁用房间冲激响应 |
| `select_background` | `category?`, `asset`/`background`（`null` 禁用）, `low_interference?` | 按策略选择/禁用背景；目标无显式 singing 时选择 singing 直接拒绝 |

兼容旧格式：`changes` 仍只接受 `device`/`snr_db`/`snr_offset_db`，执行时作为首个 `set_audio` 层。

### 候选记录

每个候选除原有 `id/recipe/wav/tags/diff/review/issues/valid` 外，还包含：

- `parent`：父候选 id；`actions`：本轮 Planner 结构化决策；`action_results`：executor 每个 operation 的输入/输出解析结果与状态。
- `hard_gates`：基础音频/转写/说话人数/gender 组成/时长比与失败原因。
- `optimization`：`duration_ratio`、`duration_ratio_score`、目标 1、方向与硬门槛状态。
- `diagnostics`：干声/混音 speaker 归因。
- `assets`：完整输入输出资产（`dry_audio`、`voices`、`rir`、`background`、`tts_calls`、`voice_design_calls`、`edit_calls`、`chain` 的 stem/scene/final/manifest、`inputs`/`outputs` 及 sha256）。

## 配置与旧 cases 兼容

`real_batch` 支持 `--config <json>`，也读取 `run/<run>/replica_config.json`；`prepare_live --config` 会把解析后的显式配置快照写入 `replica_config.json`。旧 run 没有配置文件时，会从 sibling checkouts（`tts-asr-data-agent`、`dots-tts`、`qwen3-tts`）和旧 `cases.json` 推导显式默认配置，并在 `review/replica_config.resolved.json` 落盘快照。主要配置项：

- `device_presets`
- `external_voices`（或 `voice_manifest`）
- `rirs`、`backgrounds`、`backgrounds_root`、`background_categories`、`low_interference_singing`
- `tts`（dots.tts model/python/src/num_steps）；`edit`（dots.tts.edit model/command）；`voice_design`（root/model/command/runtime_python/probe_command）
- `dry_tagging`（`enabled`, `groups`）
- `limits`（`max_operations`, `max_speakers`, `max_turns`）、`max_revisions`（默认 5）、`max_probes`、`max_consecutive_rejects`

## 模型适配器与外部依赖

- **dots.tts**：`DotsTtsAdapter` 支持通过 `tts.command`（JSON stdin 协议，例如 `dots_bridge tts`）或 `python -m dots_tts.cli` 直接调用本地 `dots.tts-base`；需要 GPU 运行环境、torch、`dots-tts/src` 与本地 checkpoint。
- **dots.tts.edit**：`DotsEditAdapter` 支持 `edit.command`（JSON stdin，兼容 `dots_bridge edit`）或 `python -m dots_tts.edit_cli`；支持 `--source-text/--target-text/--seed/--num-steps`，需要本地 `dots.tts.edit` checkpoint 与可运行 runtime。
- **Qwen3-TTS VoiceDesign**：`VoiceDesignAdapter` 默认探测本地 `qwen3-tts` 目录的 checkpoint（`config.json` 中 `tts_model_type == voice_design`）与可运行 runtime（默认用 `.venv-k100/bin/python` 执行 `import torch, qwen_tts; assert torch.cuda.is_available()`，或配置 `probe_command`）。探测失败（模型缺失/类型不符/runtime 不可用/无 GPU）时 `availability().available=false` 并带清晰原因，Planner 动作执行时抛 `VoiceDesignUnavailableError`，不会假称可用。当前登录节点无 torch/GPU，因此默认探测会明确失败；在 K100/GPU 镜像中才可能接通。

## 关键实现位置

- 闭环、硬门槛与诊断：`audio_replica/controller.py`、`audio_replica/gates.py`
- 结构化动作校验与 deterministic executor：`audio_replica/actions.py`
- 背景策略与低干扰 singing：`audio_replica/backgrounds.py`
- 显式配置与资产目录：`audio_replica/replica_config.py`
- 本地模型适配器：`audio_replica/tts_adapters.py`、`audio_replica/dots_bridge.py`
- 通用渲染与编辑/RIR/背景/轮次编排：`audio_replica/render.py`
- 真实批次接入与完整资产记录：`audio_replica/real_batch.py`
- 干声/混音分组打标：`audio_replica/live_tags.py`
- DeepSeek 角色、白名单证据与动作校验：`audio_replica/live_decisions.py`
- 标签归一化、指标比较与候选排序：`audio_replica/profile.py`
