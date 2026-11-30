# Azure ASR 方案调研（截至 2026-11-25）

> 来源：Microsoft Learn 官方文档（链接见文末）。标注 **Preview** 的能力无 SLA、接口可能变化，Playground 需通过适配层隔离。

## 1. 总览

| 类别 | 方案 | 接入方式 | 状态 | 备注 |
|---|---|---|---|---|
| Realtime | Azure Speech 标准实时识别（默认模型） | Speech SDK（WebSocket） | GA | 需指定 locale，或用连续 LID |
| Realtime | 标准实时 + **Monolingual post-stream refinement** | Speech SDK，`PostProcessingOption=PostRefinement` + 固定 locale | GA | 并行跑二次识别，**只替换 final**，不影响首字延迟 |
| Realtime | 标准实时 + **Multilingual post-stream refinement** | Speech SDK ≥1.50，`PostRefinement` + `AutoDetectSourceLanguageConfig.fromOpenRange()` | GA | 改用 LLM Speech streaming 模型，支持会话内语种切换 |
| Realtime | 标准实时 + TrueText | `PostProcessingOption=TrueText` | GA | 与 PostRefinement 互斥（同一属性） |
| Realtime | **MAI-Transcribe-2-Streaming**（Speech SDK） | SDK ≥1.52，`speech_config.model = "mai-transcribe-2-streaming"` | Preview | 60 语种，默认多语自动检测 |
| Realtime | **MAI-Transcribe-2-Streaming**（Realtime API） | `wss://{res}.services.ai.azure.com/mai/v1/realtime?intent=transcription` | Preview | 兼容 OpenAI Realtime 协议；有 MAI 特有 `intermediate` 事件；**无服务端 VAD，需客户端 commit**；单会话 ≤1h |
| Realtime | **gpt-realtime-whisper**（2026-05-06） | `wss://{res}.openai.azure.com/openai/v1/realtime?intent=transcription` | GA（Global Standard） | `transcription.delay` = minimal/low/medium/high/xhigh，可直接做“延迟-准确率”权衡对比；按时长计费 |
| Realtime | **gpt-live-transcribe**（2026-07-29） | 同上 Realtime API | — | 官方标注为“当前推荐的实时转写模型”；按时长计费 |
| Realtime（可选） | Voice Live `input_audio_transcription` | Voice Live WebSocket，`model`=`azure-speech` / `mai-transcribe` / `gpt-4o-transcribe` / `whisper-1` 等 | GA/Preview 混合 | 语音 Agent 场景下的转写，可作为 Phase 4 |
| Realtime（可选） | Custom Speech 端点 | Speech SDK `endpoint_id` | GA | 领域定制对比 |
| Batch（同步） | **Fast transcription**（默认 “Azure Transcribe”） | `POST {res}.cognitiveservices.azure.com/speechtotext/transcriptions:transcribe?api-version=2025-10-15` | GA | < 2h、< 300MB；同步返回、快于实时 |
| Batch（同步） | **LLM Speech**（Azure LLM Speech 11-2026） | 同上 endpoint，`definition.enhancedMode = {enabled:true, task:"transcribe", prompt?}` | — | 100+ 语种自动检测；prompt 仅用于输出格式（lexical / verbatim）；< 5h、< 500MB |
| Batch（同步） | **MAI-Transcribe-2** / MAI-Transcribe-1.5 | 同上 endpoint，`enhancedMode = {enabled:true, model:"MAI-Transcribe-2", modelOptions:{transcribeStyle, timestamps}}` | — | `transcribeStyle`: verbatim（默认）/ clean；词级时间戳；不支持多声道 |
| Batch（同步） | **gpt-transcribe** | Azure OpenAI `POST /openai/v1/audio/transcriptions` | — | 离线文件转写，≤25MB |
| Batch（同步） | gpt-4o-transcribe / gpt-4o-mini-transcribe（2025-12-15）/ gpt-4o-transcribe-diarize / whisper | 同上 | Preview（whisper 除外） | ≤25MB |
| Batch（异步） | **Batch transcription**（base / custom model） | `POST .../speechtotext/transcriptions:submit?api-version=2024-11-15` + 轮询/Webhook | GA | 需 Blob URL；分钟~小时级，适合大批量而非延迟对比 |
| Batch（异步） | Batch transcription + Whisper | 同上，`model.self` 指向 Whisper base model | GA | 仅 display 文本，无 lexical |

## 2. Realtime 方案要点

### 2.1 Speech SDK 标准实时 + Post-stream refinement
```python
speech_config.set_property(speechsdk.PropertyId.SpeechServiceResponse_PostProcessingOption, "PostRefinement")
# 单语：speech_config.speech_recognition_language = "zh-CN"
# 多语：auto = speechsdk.languageconfig.AutoDetectSourceLanguageConfig()  # open range
```
| | Monolingual | Multilingual |
|---|---|---|
| 实现 | 与流式并行的二次识别 | LLM Speech streaming 模型 |
| 语种 | 每会话一个 locale | 多语种 + 会话内切换 |
| 配置 | 设 locale | open-range LID，无候选列表 |
| Phrase list / Diarization | 支持 | 支持（phrase list ≤200 条 / 3200 字符） |

- Partial（`recognizing`）保持低延迟，只有 final（`recognized`）被替换 ⇒ **首字延迟不变，定稿延迟可能增加** —— 正是 Playground 要量化的点。
- 短句可能与标准结果相同；长语音（会议、听写）收益更明显。
- 影响延迟的参数：`Speech_SegmentationSilenceTimeoutMs`（100–5000，默认≈500）、`Speech_SegmentationStrategy=Semantic`、`SpeechServiceConnection_InitialSilenceTimeoutMs`。Playground 应暴露这些参数。
- 结果中 `offset`/`duration` 以 100ns tick 为单位，可用于定位片段音频时间。

### 2.2 MAI-Transcribe-2-Streaming（Realtime API）
- 区域：swedencentral / centralus / eastus2 / southeastasia。
- 音频：PCM16 mono，16k 或 24k，建议 10–20ms 分片。
- 事件：
  - `...input_audio_transcription.delta`：新定稿片段（追加）
  - `...input_audio_transcription.intermediate`：当前临时后缀（替换）⇒ 当前假设 = `concat(deltas) + intermediate`
  - `input_audio_buffer.committed` / `...completed`：commit 后的完整 final
- `turn_detection` 仅支持 `null` ⇒ **Playground 需提供统一的客户端 VAD 做 commit**（同时用于 gpt-realtime-whisper / gpt-live-transcribe，保证分段一致、对比公平）。
- Session 配置在首个 audio append 后不可再改。

### 2.3 gpt-realtime-whisper / gpt-live-transcribe
- URL：`wss://{res}.openai.azure.com/openai/v1/realtime?intent=transcription`（不带 api-version）。
- `session.update` → `session.type = "transcription"`，`audio.input.format = {type:"audio/pcm", rate:24000}`，`transcription = {model, language?, delay?}`。
- `delay`（仅 gpt-realtime-whisper）：minimal / low / medium / high / xhigh —— 每档作为独立“方案”参与对比。
- gpt-live-transcribe 的会话细节文档较少，实现时需联调确认（假设与 gpt-realtime-whisper 相同协议）。

## 3. Batch 方案要点

### 3.1 Fast transcription 家族（同一 endpoint，靠 `definition` 切换模型）
```jsonc
// 默认 Azure Transcribe
{ "locales": ["zh-CN"] }
// LLM Speech
{ "enhancedMode": { "enabled": true, "task": "transcribe", "prompt": ["Output must be in lexical format."] } }
// MAI-Transcribe-2
{ "enhancedMode": { "enabled": true, "model": "MAI-Transcribe-2",
                    "modelOptions": { "transcribeStyle": "verbatim", "timestamps": "word" } },
  "phraseList": { "phrases": [] } }
```
功能矩阵（官方）：

| 功能 | Azure Transcribe | LLM Speech | MAI-Transcribe-2 |
|---|---|---|---|
| 翻译 | ❌ | ✅ | ❌ |
| Diarization | ✅ | ✅ | ✅ |
| 多声道 | ✅ | ✅ | ❌ |
| Phrase list | ✅ | ✅ | ✅ |
| 词级时间戳 | ✅ | ✅ | ✅ |

- 输出：`combinedPhrases[].text` 全文，`phrases[].words[]` 词级时间。LLM Speech `confidence` 恒为 0。
- 配额：fast 与 batch 共享 600 请求/分钟。

### 3.2 Azure OpenAI 文件转写
- `POST /openai/v1/audio/transcriptions`（multipart：`file`、`model`、`language`、`prompt`、`response_format`）。
- 模型：`gpt-transcribe`、`gpt-4o-transcribe`、`gpt-4o-mini-transcribe`、`gpt-4o-transcribe-diarize`、`whisper`；≤25MB；无词级时间戳（whisper 的 verbose_json 除外）。
- gpt-4o 系列支持 `stream=true` 流式返回文本 —— 可额外测“首字返回时间”（实现时验证 Azure 是否支持）。

### 3.3 Batch transcription（异步）
- 必须提供 Blob/公网 URL；`timeToLiveHours` 必填；轮询 `status` 或注册 webhook。
- 耗时受服务负载影响，分钟到小时级 ⇒ 在 Playground 中只记录“提交→完成”周转时间，不与同步方案混排延迟。

## 4. 对 Playground 的设计约束
1. **多资源/多区域**：MAI streaming、PostRefinement（单语/多语）、Whisper batch 的区域各不相同 ⇒ 每个引擎独立配置 endpoint/region/key/deployment。
2. **两套鉴权**：Speech 资源 `Ocp-Apim-Subscription-Key` / Entra（scope `https://cognitiveservices.azure.com/.default`）；Azure OpenAI `api-key` / Entra（scope `https://ai.azure.com/.default`）。
3. **采样率**：Speech SDK / MAI 用 16k；OpenAI Realtime 用 24k ⇒ 服务端统一重采样。
4. **Preview 变动风险**：引擎以插件形式实现，配置中记录 api-version / SDK 版本。
5. **公平性**：Speech SDK 若用 `AudioConfig(filename=...)` 会以快于实时速度读文件，延迟失真 ⇒ 一律用 `PushAudioInputStream` 按 1x 节拍推流。

## 参考链接
- MAI-Transcribe-2-Streaming 概览：https://learn.microsoft.com/azure/ai-services/speech-service/mai-transcribe-2-streaming
- MAI-Transcribe-2-Streaming Realtime API：https://learn.microsoft.com/azure/ai-services/speech-service/mai-transcribe-2-streaming-realtime
- MAI-Transcribe-2-Streaming Speech SDK：https://learn.microsoft.com/azure/ai-services/speech-service/mai-transcribe-2-streaming-speech-sdk
- MAI-Transcribe（文件）：https://learn.microsoft.com/azure/ai-services/speech-service/mai-transcribe
- Post-processing / PostRefinement：https://learn.microsoft.com/azure/ai-services/speech-service/how-to-post-processing
- 识别参数与 post-stream refinement：https://learn.microsoft.com/azure/ai-services/speech-service/how-to-recognize-speech
- LLM Speech：https://learn.microsoft.com/azure/ai-services/speech-service/llm-speech
- Fast transcription：https://learn.microsoft.com/azure/ai-services/speech-service/fast-transcription-create
- Batch transcription：https://learn.microsoft.com/azure/ai-services/speech-service/batch-transcription-create
- OpenAI 转写模型：https://learn.microsoft.com/azure/ai-services/speech-service/transcribe-overview
- GPT Realtime Transcribe（gpt-realtime-whisper）：https://learn.microsoft.com/azure/foundry/openai/concepts/gpt-realtime-whisper
- Realtime API via WebSockets（模型列表、转写示例）：https://learn.microsoft.com/azure/foundry/openai/how-to/realtime-audio-websockets
- Foundry 模型目录（音频模型）：https://learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure
- Voice Live 自定义：https://learn.microsoft.com/azure/ai-services/speech-service/voice-live-how-to-customize
