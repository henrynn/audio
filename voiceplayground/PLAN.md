# voiceplayground — 规划

> 目标：用同一段音频（内置样本 / 用户上传 / 麦克风实时），同时对比 1–N 个 Azure ASR 方案的准确率（WER/CER）与延迟（首字、定稿、端到端等），分 **Realtime** 和 **Batch** 两个竞技场。
>
> 方案调研详见 [docs/01-azure-asr-landscape.md](docs/01-azure-asr-landscape.md)。
>
> **进度（2026-11-25）**：M0 ✅ · M1 ✅ Batch Arena · M2 ✅ Realtime Arena（文件源）。均已用 mock 引擎端到端验证，尚未接入真实 Azure 资源联调。
> 与原计划的偏差：共享 VAD 先用 numpy 能量 VAD（ARM64 上无 torch，Silero 留作可选）；上传音频由浏览器转 16k WAV（无 ffmpeg）；E2E 改为“最后一段语音结束 → 最后一个 final”（见 2.2）；词级出字延迟随 forced alignment 移到 M3。

---

## 1. 参与对比的方案（Engine Catalog）

每个方案 = 一个 `engine_id` + 一组参数。同一模型的不同参数组合（如 `delay=low` / `delay=high`）可作为两个方案并列。

### 1.1 Realtime

| ID | 方案 | 接入 | 可调参数 | 阶段 |
|---|---|---|---|---|
| `rt.speech.std` | Azure Speech 标准实时（无 post refinement） | Speech SDK | locale、TrueText 开关、分段静音超时、Semantic 分段、phrase list | M2 |
| `rt.speech.refine.mono` | + Monolingual post-stream refinement | Speech SDK `PostRefinement` + locale | 同上 | M2 |
| `rt.speech.refine.multi` | + Multilingual post-stream refinement | Speech SDK ≥1.50 `PostRefinement` + open-range LID | 同上（无 locale） | M2 |
| `rt.speech.lid` | 标准实时 + 连续 LID（候选语种） | Speech SDK | 候选 locale 列表 | M3 |
| `rt.mai2.sdk` | MAI-Transcribe-2-Streaming | Speech SDK ≥1.52 `model="mai-transcribe-2-streaming"` | language | M2 |
| `rt.mai2.rtapi` | MAI-Transcribe-2-Streaming | Realtime API（`/mai/v1/realtime`） | language、chunk 大小、commit 策略 | M2 |
| `rt.gpt.whisper` | gpt-realtime-whisper | Azure OpenAI Realtime API | `delay` ∈ minimal…xhigh、language | M2 |
| `rt.gpt.live` | gpt-live-transcribe | Azure OpenAI Realtime API | language、keywords | M2 |
| `rt.voicelive.*` | Voice Live 输入转写（azure-speech / mai-transcribe / gpt-4o-transcribe） | Voice Live WS | model、phrase_list | M4 |
| `rt.speech.custom` | Custom Speech 端点 | Speech SDK `endpoint_id` | endpoint_id | M4 |

### 1.2 Batch

| ID | 方案 | 接入 | 可调参数 | 阶段 |
|---|---|---|---|---|
| `bt.fast.default` | Fast transcription（Azure Transcribe） | `transcriptions:transcribe` | locales、diarization、phrase list | M1 |
| `bt.fast.llm` | LLM Speech（enhancedMode） | 同上 | prompt（lexical/verbatim）、locales | M1 |
| `bt.fast.mai2` | MAI-Transcribe-2 | 同上 `enhancedMode.model` | transcribeStyle verbatim/clean、timestamps、phrase list、locale | M1 |
| `bt.fast.mai15` | MAI-Transcribe-1.5 | 同上 | 同上 | M1 |
| `bt.aoai.gpt-transcribe` | gpt-transcribe | `/openai/v1/audio/transcriptions` | language、prompt | M1 |
| `bt.aoai.gpt4o` / `gpt4o-mini` / `gpt4o-diarize` / `whisper` | gpt-4o 系列 / whisper | 同上 | language、prompt、stream | M1 |
| `bt.batch.base` / `bt.batch.whisper` | 异步 Batch transcription | `transcriptions:submit` + 轮询 | locale、model | M4 |

> **特殊对比模式**：“Realtime 方案跑文件（不限速）”—— 可选择把 realtime 引擎以最大速度推流，用来对比其最终准确率与 batch 方案差距（不计延迟）。

---

## 2. 指标定义

### 2.1 时间基准（所有延迟的前提）
- 后端统一使用单调时钟 `t`（`time.perf_counter_ns`），所有引擎在同一进程内计时。
- **1x 实时节拍推流**：文件源按真实时长分片（默认 20ms）推送；第 k 个分片在 `t0 + k·20ms` 发送。由此音频位置 `p` 与墙钟一一对应：`T(p) = t0 + p`。
- **语音起点** `onset`：对源音频跑 VAD（Silero）得到首个语音帧。
- **参考词时间戳** `e_w`：优先用数据集自带对齐；否则用 CTC forced aligner（torchaudio MMS_FA）对参考文本强制对齐；仍不可用时退化为“MAI-Transcribe-2 batch 词级时间戳”（报告中注明来源）。
- 单独测量并展示 **网络 RTT**（WebSocket ping / HTTP HEAD）与 **建连耗时**，不计入识别延迟，便于解释区域差异。

### 2.2 Realtime 指标

| 指标 | 定义 | 说明 |
|---|---|---|
| **TTFT 首字延迟**（first word/character latency） | `t(首个非空 partial/delta/intermediate) − T(onset)` | 反映“用户开口到屏幕出字” |
| **词级出字延迟**（per-word emission latency） | 对 final 中每个词 w：`t(w 首次稳定出现在假设中) − T(e_w)`，报 mean / p50 / p90 | “稳定出现”= 之后再未被改写 |
| **定稿延迟**（finalization latency） | 每个分段：`t(final) − T(分段音频结束)`；SDK 用 `offset+duration`，Realtime API 用 `t(completed) − t(commit 发送)` | PostRefinement 的代价主要体现在这里 |
| **端到端延迟 E2E**（tail latency） | `t(最后一个 final) − T(最后一段语音结束)` | “说完到拿到完整结果”；不用“最后一个分片发送时刻”，因为尾部静音会使其为负 |
| **Partial 稳定性** | 改写次数、flicker 率 = Σ partial 间字符编辑距离 / final 长度 | 字幕场景体验 |
| **建连耗时** | `t(session ready) − t(connect start)` | 单列 |
| **准确率** | final 文本拼接后的 WER/CER/MER（见 2.4） | 另可算 partial@final 前的 WER（可选） |

### 2.3 Batch 指标

| 指标 | 定义 |
|---|---|
| **E2E 延迟** | `t(响应完整接收) − t(请求开始)`（含上传） |
| **上传耗时 / TTFB** | 请求体发送完成时刻、首字节到达时刻（拆分网络与推理） |
| **RTF** | 服务处理时间 / 音频时长（处理时间 ≈ E2E − 上传 − RTT） |
| **流式首字时间**（仅支持 `stream=true` 的模型） | `t(首个 text delta) − t(请求发出)` |
| **异步周转时间**（Batch transcription） | `t(status=Succeeded) − t(submit)`（轮询间隔 2s，注明误差） |
| **准确率** | WER/CER/MER，S/D/I 分解 |
| **功能输出** | 是否有词级时间戳、diarization 说话人数、检测到的语种 |

### 2.4 准确率计算与文本归一化
- **WER**（英文等空格分词语言）、**CER**（中/日/韩/泰等）、**MER**（中英混说：CJK 按字、其余按词）。按参考文本语种自动选择，可手动覆盖。
- 归一化管线（可配置，默认开启，报告中展示所用规则）：大小写、标点去除、全/半角统一、繁简统一（可选）、数字归一（“二十三”↔“23”，可选）、英文缩写/拼写变体（Whisper EnglishTextNormalizer 风格）、**填充词过滤**（“嗯/呃/um/uh”，用于公平对比 verbatim 与 clean 输出）。
- 输出：S/D/I/C 计数、对齐 diff 高亮视图、按分段的错误分布。
- 库：`jiwer` + 自研中文/混语 tokenizer；全部指标代码配单元测试（含已知答案的样例）。
- **无参考文本**（如麦克风实时）：只出延迟指标；准确率可选“伪参考”（用户手动校对，或选某个 batch 引擎结果作参考，UI 明确标注“非真值”）。

### 2.5 统计严谨性
- 每次对比可设 **重复 N 次**，报 mean / p50 / p90 / std；默认随机化引擎启动顺序。
- 并发模式（同一音频同时推给所有引擎，体验直观）与 串行模式（排除本机带宽/CPU 竞争）可切换。
- 语料级评测：对数据集做 corpus-level WER（Σ错误 / Σ参考词），而非句级平均。

---

## 3. 系统架构

```
┌─────────────── Browser (React + TS) ───────────────┐
│ 音频源: 样本 / 上传 / 麦克风(AudioWorklet→PCM16)      │
│ 引擎多选 + 参数 | 实时多泳道转写 | 指标表/图 | 历史    │
└───────────────┬────────────────────────────────────┘
                │ WebSocket(控制+音频+事件) / REST
┌───────────────▼──────────── Backend (Python FastAPI) ─┐
│ Session Orchestrator                                   │
│   ├─ AudioSource: 解码(ffmpeg) → 重采样(16k/24k) → 1x 节拍器 │
│   ├─ Shared VAD (能量 VAD; Silero 可选): onset + 统一 commit │
│   ├─ Fan-out → Engine Adapters (插件)                    │
│   │     realtime: SpeechSdk / MaiRealtime / AoaiRealtime / VoiceLive │
│   │     batch:    FastTranscription / AoaiAudio / BatchAsync        │
│   ├─ Event Recorder: 每个事件打 t_recv 时间戳              │
│   └─ Metrics Engine: 延迟 + WER/CER/MER + 归一化            │
│ Storage: SQLite (runs/events/results) + 本地音频目录        │
│ Secrets: .env / Key Vault；支持 Entra (DefaultAzureCredential) │
└────────────────────────────────────────────────────────┘
```

**关键设计**
- **密钥只在后端**；前端不直连 Azure，所有计时在后端同一时钟完成。
- **统一事件模型**：各引擎输出归一为 `{engine, kind: partial|final|error|session, text, seg_id, audio_start?, audio_end?, t_recv, raw}`，原始事件全部落库，指标可离线重算。
- **Engine 适配器接口**
  ```python
  class RealtimeEngine(Protocol):
      async def open(self, cfg) -> None           # 建连+配置，记录建连耗时
      async def push(self, pcm: bytes, t_audio_ms: int) -> None
      async def commit(self) -> None              # 由共享 VAD 触发；SDK 类引擎可忽略
      async def close(self) -> None               # 发送结束、等待尾部 final
      events: AsyncIterator[AsrEvent]

  class BatchEngine(Protocol):
      async def transcribe(self, audio: AudioFile, cfg) -> BatchResult  # 含 timings
  ```
- **公平的分段**：Realtime API 类引擎（MAI rtapi / gpt-realtime-whisper / gpt-live-transcribe）用同一个 VAD commit 信号；Speech SDK 类用自身端点检测（参数可调）。报告中注明分段策略。
- **配置**：`engines.yaml` 描述每个方案的 endpoint / region / 鉴权 / deployment / api-version / 默认参数；启动时做健康检查并在 UI 标记不可用方案（如区域不支持）。

**技术选型（建议）**
- 后端：Python 3.11、FastAPI、`azure-cognitiveservices-speech` ≥1.52、`websockets`、`httpx`、`azure-identity`、`jiwer`、`silero-vad`、`soxr`/ffmpeg、`torchaudio`（forced alignment，可选依赖）。
- 前端：Vite + React + TypeScript、wavesurfer.js（波形 + 时间轴）、ECharts（柱状/箱线/CDF）、Tailwind。
- 运行：本地 `uvicorn` + `vite`；后续 Docker / Azure Container Apps（与 Speech 资源同区域，Managed Identity）。

---

## 4. UI 规划

1. **Settings**：按资源配置 endpoint/key/Entra、deployment 名称；一键连通性测试；显示各方案可用区域。
2. **Realtime Arena**
   - 选择音频源（样本 / 上传 / 麦克风）、参考文本（可选，支持 txt/SRT）。
   - 勾选 1–N 个方案，逐个展开参数（如 `delay`、TrueText、分段超时）。
   - 运行时：每个方案一条泳道，灰色=partial、黑色=final，实时显示 TTFT / 当前延迟。
   - 结束后：指标对比表（可排序）、TTFT 柱状图、定稿延迟箱线图/CDF、**事件时间轴**（波形下方各方案 partial/final 出现时刻）、WER diff 视图。
3. **Batch Arena**：上传单文件或选数据集 → 多选方案 → 并发执行 → 表格 + 图（WER vs E2E 散点，直观看“准确率-速度”前沿）+ diff 视图 + 词级时间戳/说话人展示。
4. **Datasets**：内置样本管理、上传音频+参考文本、批量语料评测。
5. **History & Report**：历史运行列表、勾选多次运行对比、导出 CSV / JSON / Markdown 报告。

---

## 5. 测试音频（内置样本建议）
- 英文朗读：LibriSpeech test-clean 若干句（有词级对齐资源）。
- 中文：AISHELL-1 test 子集、FLEURS zh。
- 中英混说：自录 / 公开 code-switch 子集（用于 MER 与 multilingual refinement 对比）。
- 长音频：5–10 分钟会议/播客片段（体现 post refinement 与 batch 差异）。
- 噪声场景：叠加噪声版本（SNR 10/5dB）。
- 注意数据集许可证；仓库只放下载脚本，不直接分发音频。

---

## 6. 里程碑

| 阶段 | 内容 | 验收 |
|---|---|---|
| **M0 基础** | 项目骨架、配置与鉴权、音频解码/重采样、统一事件模型、指标库（WER/CER/MER+归一化，含单测） | 指标单测通过；`engines.yaml` 健康检查可用 |
| **M1 Batch Arena** | fast default / LLM Speech / MAI-2 / MAI-1.5 / gpt-transcribe / gpt-4o 系列；上传+样本；对比表与 diff | 同一文件 6+ 方案并发出结果与 WER、E2E、RTF |
| **M2 Realtime Arena（文件源）** | 1x 节拍推流、共享 VAD commit、Speech SDK std / refine mono / refine multi、MAI-2 SDK / RTAPI、gpt-realtime-whisper（多档 delay）、gpt-live-transcribe；泳道 UI、时间轴、延迟指标 | 同一文件 8+ 方案并发，TTFT/定稿/E2E/WER 全部产出 |
| **M3 实时麦克风 + 统计** | 麦克风 AudioWorklet 推流、录音留存（可回放复测）、重复 N 次统计、forced alignment 词级延迟、语料级评测、报告导出 | 麦克风实时 4+ 方案并行；N=5 重复给出 p50/p90 |
| **M4 扩展** | 异步 Batch transcription（+Whisper）、Voice Live、Custom Speech、成本估算（按时长/调用价）、Docker / ACA 部署 | 按需 |

---

## 7. 风险与对策
| 风险 | 对策 |
|---|---|
| 多个能力为 Preview，接口变化快（MAI streaming、gpt-4o 转写等） | 适配器插件化；配置记录 api-version / SDK 版本；失败事件保留原始报文 |
| 各方案区域可用性不同 | 每方案独立资源配置；报告展示区域与 RTT，避免把网络差异误判为模型差异 |
| 延迟测量失真（SDK 读文件过快、客户端网络抖动） | 一律 PushStream 1x 节拍；后端靠近 Azure 区域部署；重复多次取分位数 |
| “clean” 风格输出与 verbatim 参考不一致导致 WER 偏差 | 归一化含填充词过滤开关；报告注明风格与归一化规则 |
| gpt-live-transcribe 会话协议文档不足 | M2 先联调确认，必要时与 gpt-realtime-whisper 共用适配器 |
| 并发推流造成本机资源竞争 | 提供串行模式；记录 CPU/带宽占用 |
| 成本（实时模型按时长计费） | UI 显示预估费用；默认样本时长短 |

---

## 8. 待确认事项
1. **技术栈**：是否接受 Python FastAPI + React/TS？（Speech SDK 全语言支持，Python 生态对 WER/VAD/对齐最完善）
2. **主要语种**：中文 / 英文 / 中英混说的优先级？决定默认指标（CER/WER/MER）与内置样本。
3. **Azure 资源**：已有哪些资源与区域？MAI streaming 仅在 swedencentral / centralus / eastus2 / southeastasia；是否需要我在规划中加 Bicep 一键部署？
4. **鉴权方式**：Key 还是 Entra（Managed Identity / `az login`）？
5. **运行形态**：先本地单机，还是需要部署成团队共享的 Web 服务（需加登录与多用户隔离）？
6. **首批必须覆盖的方案**：上表 M1/M2 列表是否需要增删？
