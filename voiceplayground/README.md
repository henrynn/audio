# voiceplayground

Compare Azure speech-to-text options side by side on the same audio: accuracy (WER / CER / MER)
and latency. See [PLAN.md](PLAN.md) for the roadmap and
[docs/01-azure-asr-landscape.md](docs/01-azure-asr-landscape.md) for the option survey.

**Status: Batch Arena, Realtime Arena and Translation Arena (incl. microphone) are working against real Azure resources.** Still open from
the plan: repeated runs with statistics for realtime, and word-level latency.

## 转写方案概览

下面参考快速转写、实时转写两类场景进行横向比较，以 Microsoft Learn
和当前代码为依据，不把服务能力等同于本项目已完成的功能。**✅** 表示支持，**❌** 表示不支持；
“未接入”表示服务有该能力，但本项目暂未提供；预览接口未明确承诺的能力单独标注。
语言、区域、配额和预览状态可能变化，部署前请核对链接中的最新信息。

### 1. 快速转写场景：三种模型对比

三者共用同步文件转写接口 `POST /speechtotext/transcriptions:transcribe`，本项目使用
`api-version=2025-10-15`。这里的“快速转写”不是异步 Batch Transcription，也不是实时音频流识别。

| Feature | 功能项 | [Azure Transcribe / Fast Transcription][fast-guide] | [Azure LLM Speech][llm-guide] | [MAI-Transcribe-2][mai-guide] |
|---|---|---|---|---|
| Transcription | 转写 | ✅ 通用语音识别，默认模型 | ✅ LLM 驱动，当前服务版本为 11-2026 | ✅ Microsoft AI 语音转写模型 |
| Translation | 文件语音翻译 | ❌ | 服务支持 `task: translate`；本项目未接入 | ❌ |
| Diarization | 说话人分离 | ✅ `diarization` / `max_speakers` | ✅ 同左，仅转写任务 | ✅ 同左，需注意录音时长限制 |
| Language identification | 语言识别 | ✅ 候选 locales 或留空自动识别 | ✅ 留空自动识别，支持多语内容 | ✅ 自动识别及常见语言对的 code-switching |
| Specify locale | 指定语言 | ✅ `locales`，如 `en-US` | ✅ 可选 `locales`，如 `en-US` | ✅ 单个语言代码，如 `en` / `zh` |
| Channel (stereo) | 双声道 | 服务支持；默认合并，独立声道参数未接入 | 同左 | ❌ 不支持多声道 |
| Profanity filtering | 敏感词处理 | ✅ `None` / `Masked` / `Removed` / `Tags` | ✅ 同左 | ✅ 同左 |
| Custom prompting | 提示词指导 | ❌ | ✅ **仅输出格式指导**，不是任意指令执行 | ❌；用 `transcribeStyle` 调整风格 |
| Phrase list | 短语偏置 | ✅ `phrase_list` | ✅ `phrase_list` | ✅ `phrase_list`，关键词是提示而非强制输出 |
| Segment-level timestamps | 分段时间戳 | ✅ 解析服务返回的分段起止时间 | ✅ 转写任务支持 | ✅ `timestamps: segment` / `word` |
| Word-level timestamps | 词级时间戳 | ✅ 解析 `phrases[].words` | ✅ 转写任务支持；翻译任务无词级时间戳 | ✅ `timestamps: word`，项目默认开启 |
| Transcript style | 转写风格 | 默认 display 文本 | 可用格式提示词要求 lexical / verbatim | ✅ `verbatim` / `clean` |
| Language support | 支持语言 | 按 [Fast Transcription 语言表][language-guide] 配置 | 官方说明 100+ 语言，locale 清单见[语言表][language-guide] | 官方列出 60 种语言；使用语言代码，不把 locale 数等同语言数 |
| Region support | 覆盖区域 | 见[区域表][region-guide]的 Fast transcription 列 | 官方区域表列出 7 个区域 | 官方区域表列出 9 个区域；项目内置检查仍为 8 个，见下方说明 |
| Maximum audio | 文件大小 / 时长 | 当前指南与配额页：**<500 MB 且 <5 小时**；存在 REST 文档差异 | **<500 MB 且 <5 小时**，不是二者任选其一 | 模型指南引用 REST 限制；未在本项目验证上限，不承诺截图中的“时长无限制” |
| Supported format | 输入格式 | WAV、MP3、OGG/OPUS、FLAC、WMA、AAC、AMR、WebM 等；取决于编码 | 同左；服务也列出 WAV 内 A-law / μ-law、SPEEX | WAV、MP3、FLAC；建议 mono |
| Accuracy / speed | 准确率与速度 | 用同一音频实测 WER / CER / MER、E2E、RTF 和重复运行 p50/p90 | 同左；上下文能力不等于每个样本都更准确 | 同左；不将榜单排名或“最高倍速”当作本项目测量结论 |
| Playground engine | 项目配置 | `fast_default` | `fast_llm`，目前固定 `task: transcribe` | `fast_mai` + `model: MAI-Transcribe-2` |

- **项目接入边界。** Batch Arena 直接上传文件，没有按模型自动转码；文件扩展名能上传，不代表其编码
  一定被每个服务接受。LLM Speech 文件翻译尚未接入，现有 Translation Arena 比较的是
  Live Interpreter 与 ASR → Translator/LLM → TTS，不应混淆。
- **配额文档差异。** [快速转写指南][fast-guide]和[配额页][quota-guide]已写明 <500 MB、<5 小时，
  但当前 [REST 2025-10-15 参考][transcribe-rest]的 `audio` 字段仍写 <250 MB、<2 小时，
  MAI 模型指南又引用该字段。本文保留这个差异；长文件或开启 diarization 时，应按实际模型、区域和
  API 响应验证，不宣称已支持上限或无限时长。
- **MAI 区域检查。** 官方表比项目内置列表多了 `centralus`。确认资源支持后，可在引擎配置
  `params` 中设置 `skip_region_check: true` 跳过旧列表检查；这不保证服务调用一定成功。
- **Prompt 的边界。** 官方总览表的 Custom prompting 行与具体使用指南表述不一致；本项目实际发送
  `enhancedMode.prompt`，仅按指南用于 lexical / verbatim 等输出格式，不承诺通用任务或任意改写。

### 2. 实时转写场景：四种方案对比

这里的后两种 refinement 是识别处理模式，不是可独立选择版本的文件转写模型。
MAI Streaming 则是独立的预览模型；本项目同时实现 Speech SDK 与 Realtime API 两条接入路径。

| Feature | 功能项 | 标准 Real-time Transcription | 单语 Post-stream Refinement | 多语 Post-stream Refinement | MAI-Transcribe-2-Streaming |
|---|---|---|---|---|---|
| Transcription | 转写 / 状态 | ✅ 标准实时识别，GA | ✅ 单语精修，GA | ✅ 多语精修，GA | ✅ Public Preview，无生产 SLA |
| Processing | 识别机制 | 流式 partial / final，作为基线 | 与流式识别并行进行第二遍识别，替换 final | 使用 LLM Speech streaming 模型，并非简单叠加第二遍识别 | 独立流式模型，增量文本及 final |
| Diarization | 说话人分离 | 服务支持；项目使用 `SpeechRecognizer`，未接入 | 服务支持；项目未接入 | 服务支持；项目未接入 | 当前预览接入文档未列出，项目未接入 |
| Language identification | 语言识别 | ✅ 候选列表连续 LID；项目目前不单独展示识别出的语言字段 | ❌ 单个固定 locale，不走自动 LID | ✅ open-range 自动识别 / 语言切换；项目不单独展示语言字段 | ✅ 模型默认自动识别；项目目前展示转写文本，不展示语言字段 |
| Specify locale | 指定语言 | ✅ `fixed` 或 `candidates` | ✅ 每会话一个固定 locale | 使用 `open_range`，无需候选列表；不是指定任意多个 locale | SDK 默认 `model_default`；Realtime API 可用 `language` 提示 |
| Profanity filtering | 敏感词处理 | 服务可配置；项目未提供控制项，沿用服务默认 | 项目未提供控制项 | 项目未提供控制项 | 当前预览接入文档未列出，不作为支持项 |
| Phrase list | 短语偏置 | ✅ `phrase_list` | ✅ `phrase_list`；官方建议不超过 200 条 | ✅ `phrase_list`；最多 200 条且总计 3,200 字符 | 当前预览接入文档未承诺；SDK 通用参数出现不等于模型支持 |
| Segment-level timestamps | 分段时间戳 | ✅ 保存 SDK 的 `offset` / `duration` | ✅ 同左 | ✅ 同左 | SDK 路径保存结果起止时间；Realtime API 路径用客户端 commit 对齐，不能当作模型返回的分段时间戳 |
| Word-level timestamps | 词级时间戳 | 服务可提供；项目未请求 / 保存词级结果 | 项目未请求 / 保存词级结果 | 项目未请求 / 保存词级结果 | 当前预览接入文档未提供；项目未接入 |
| Language support | 支持语言 | 见[语言支持表][language-guide] | 以 refinement 支持的 locale 为准，不等同于标准识别全部语言 | 以多语 refinement 语言表为准，不等同于文件 LLM Speech 全部语言 | [官方列出的 60 种语言][mai-stream-guide]，默认多语模式 |
| Region support | 覆盖区域 | 见[区域表][region-guide]的 Real-time transcription 列 | 见 Monolingual post-stream refinement 列 | 当前区域表列出 6 个区域 | 4 个服务区域：`swedencentral`、`centralus`、`eastus2`、`southeastasia` |
| Maximum audio | 会话时长 | 连续识别；服务实时 diarization 上限为 240 分钟，项目未接入该能力 | 按所用服务模式 / 配额，不宣称项目已验证无限时长 | 同左 | Realtime API 每会话最多 1 小时；不要推导为无限连续会话 |
| Supported format | 项目音频流 | PCM16、16 kHz、mono，默认 20 ms 分片 | 同左 | 同左 | 项目两条路径均用 PCM16、16 kHz、mono；Realtime API 服务另支持 24 kHz |
| Endpointing | 分段 / 定稿 | 服务端分段；可调静音时长 / Semantic | 同左；服务决定 final 时机 | 同左，需关注上下文与延迟权衡 | SDK 路径服务端分段；Realtime API 无服务端 VAD，使用共享 VAD / 定时 / 结束 commit |
| Accuracy / latency | 准确率与延迟 | 实测基线：WER / CER / MER、TTFT、finalization p50/p90、tail | 官方说明首字延迟不因第二遍识别增加；定稿收益及代价需实测 | 架构目标是改善延迟；不保证每个样本都更快或更准 | 按相同输入节拍和参考文本实测，不能把预览模型或榜单等同最优 |
| Playground config | 项目配置 | `speech_sdk` + `postprocessing: None` | `speech_sdk` + `PostRefinement` + `fixed` | `speech_sdk` + `PostRefinement` + `open_range`，SDK ≥1.50 | SDK ≥1.52 + `model: mai-transcribe-2-streaming`；或 `realtime_ws` + `dialect: mai` |

- **当前输入。** ASR Realtime Arena 支持文件音频和麦克风，均支持暂停 / 恢复 / 停止；
  麦克风录音随结果保存，可在 History 中回放和重新评分。
- **时间戳不等于延迟。** SDK 音频位置、客户端 commit 对齐和后台事件到达时间是不同概念；
  现有指标能比较首字 / 定稿 / tail 延迟，但没有词级出字延迟或逐词精修轨迹。
- **对比范围。** `gpt-realtime-whisper`（可调 `delay`）与 `gpt-live-transcribe` 也在项目中，
  接入细节见下方 Realtime Arena；本表保持与四种 Speech / MAI 方案对应的范围。
- **来源。** [Post-stream refinement][refinement-guide]、[Phrase list][phrase-guide]、
  [MAI Streaming 概览][mai-stream-guide]、[MAI Realtime API][mai-realtime-guide]及[服务配额][quota-guide]。
  表内支持不代表所有语言、区域、参数组合都已实测，也不承诺截图中“无额外费用”的计费结论。

[fast-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/fast-transcription-create
[llm-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/llm-speech
[mai-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/mai-transcribe
[language-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support?tabs=stt
[region-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/regions
[quota-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits
[transcribe-rest]: https://learn.microsoft.com/en-us/rest/api/speechtotext/transcriptions/transcribe?view=rest-speechtotext-2025-10-15
[refinement-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-recognize-speech#post-stream-refinement
[phrase-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/improve-accuracy-phrase-list
[mai-stream-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/mai-transcribe-2-streaming
[mai-realtime-guide]: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/mai-transcribe-2-streaming-realtime

## Batch Arena (M1)

| Engine type | Options covered | Config `type` |
|---|---|---|
| Fast transcription | Azure Transcribe (default) | `fast_default` |
| Fast transcription + enhanced mode | Azure LLM Speech (optional output-format prompt) | `fast_llm` |
| Fast transcription + enhanced mode | MAI-Transcribe-2 / MAI-Transcribe-1.5 (verbatim/clean, timestamps) | `fast_mai` |
| Azure OpenAI `/audio/transcriptions` | gpt-transcribe, gpt-4o-transcribe, gpt-4o-mini-transcribe, gpt-4o-transcribe-diarize, whisper (optional `stream=true`) | `aoai_audio` |
| Mock | Local simulated engines for trying the UI without Azure | `mock_batch` |

Per run: pick 1–N engines (the same engine can appear several times with different params as
"variants"), repeats (p50/p90), and parallel or sequential execution. Results show:
- WER / CER / MER, picked from the reference: spaced languages get WER, CJK/Thai get CER, code-switched text gets MER
- S/D/I counts
- E2E, upload, first-token (streaming), and RTF
- charts and a token-level diff

You can re-score with a different reference or normalization (for example, ignoring filler words) without calling the services again. CSV export is available.

## Realtime Arena (M2)

Choose **Audio file** or **Microphone**. Microphone capture requires browser permission and
localhost or HTTPS. It streams mono PCM16 at 16 kHz in 20 ms chunks, at 1× only; capture
starts feeding engines once they are ready. Stop saves the recording with the run for replay
and re-scoring. Navigating away releases the microphone.

Every selected engine gets the same audio, chunk by chunk (20 ms default), at 1× real-time pace
(2× and "max" are there for accuracy-only runs). You see live partials and finals per engine, then
metrics and an event timeline.

| Engine | Integration | Config |
|---|---|---|
| Speech real-time (standard) | Speech SDK, push stream | `speech_sdk`, `postprocessing: None` |
| + monolingual post-stream refinement | Speech SDK | `postprocessing: PostRefinement`, `language_mode: fixed` |
| + multilingual post-stream refinement | Speech SDK ≥ 1.50 | `postprocessing: PostRefinement`, `language_mode: open_range` |
| MAI-Transcribe-2-Streaming | Speech SDK ≥ 1.52 | `speech_sdk`, `model: mai-transcribe-2-streaming` |
| MAI-Transcribe-2-Streaming | Realtime API `wss://…services.ai.azure.com/mai/v1/realtime` | `realtime_ws`, `dialect: mai` |
| gpt-realtime-whisper (`delay` minimal…xhigh) | Azure OpenAI Realtime API | `realtime_ws`, `dialect: aoai`, `supports_delay: true` |
| gpt-live-transcribe | Azure OpenAI Realtime API | `realtime_ws`, `dialect: aoai` (session protocol assumed same as gpt-realtime-whisper; unverified) |
| Mock | local | `mock_realtime` |

**Commit points.** MAI and GPT realtime transcription run with `turn_detection: null`, so the client
must send `input_audio_buffer.commit`. The playground runs one energy VAD on the source audio and
commits at the same points for all of these engines: after each speech segment (+300 ms by default),
at a fixed interval, or only at the end. Speech SDK engines use the service's own endpointing.
Microphone VAD is causal, with a fixed -43 dBFS energy threshold, a 350 ms silence
confirmation and 60 ms padding; the configured commit delay is also respected. Unlike
file VAD, it cannot estimate noise from the entire recording. Use interval commits in noisy
environments. Microphone input is resampled for engines requiring 24 kHz.

**Metrics** (backend monotonic clock; `T(p)` = when audio position `p` had been sent to every engine):

- **TTFT**: first non-empty partial or final − `T(speech onset)`
- **Finalization latency** (p50/p90 over segments): `t(final)` − `T(end of the speech it covers)`.
  Speech SDK engines report their own segment end (offset + duration). For Realtime-API engines it is
  the speech end of the commit that produced the final. This is where post-stream refinement's cost shows up.
- **E2E / tail**: last final − `T(end of the last speech segment)`, i.e. "speaker stops → full transcript"
- **Connect**: session setup time, excluded from the latencies above (the SDK connection is pre-opened)
- **Partials / revisions**: number of partial updates, and how many rewrote rather than extended the previous partial
- **Accuracy**: WER/CER/MER of the concatenated finals

**Pause / Resume / Stop.** While a file is streaming you can pause it; the play-along audio pauses too.
- **Pause** sends no audio at all, so there's no silence padding that would shift audio positions.
- **Stop** ends the stream early. Commit-based engines get a final commit, and every engine finalizes what it heard.

Paused time between a latency's reference point and the event is subtracted from every latency.
Without that, a final that can only arrive after resume (no audio means no silence to detect) would be
charged the whole pause. Paused spans are shaded on the timeline. A stopped run is flagged, because the
reference still covers the whole file: trim the reference and re-score for a fair accuracy number.
In testing, Speech SDK and gpt-live-transcribe sessions survived a 28 s pause without disconnecting.

Uploads for realtime are decoded in the browser and converted to 16 kHz mono WAV, so any format the
browser can play works. The backend resamples to 24 kHz for the OpenAI realtime models.

**Audio preparation progress.** The shared audio picker shows Convert → Upload → Ready steps
(Batch Arena skips Convert), the file name, and the current reading, decoding, resampling or
encoding stage. WAV encoding reports completed samples and yields between chunks to keep the UI
responsive; upload reports actual request-body bytes and percentage. Stages without measurable
progress use an indeterminate bar, not simulated percentages. When upload finishes, the picker
shows server processing and only marks the audio ready after a successful response and any
duration lookup. Source changes and additional drops are blocked while busy; errors are visible,
and the same file can be selected again to retry.

Caveats: the VAD is a simple energy detector (fine for clean speech; Silero would be more robust on
noisy audio). On Windows, `asyncio` timers have ~15 ms granularity, so chunks can bunch slightly. Real
send times are recorded and used for every latency, which absorbs this.

## Translation Arena (speech → speech)

Compares **end-to-end speech translation** with a **cascade**, on a file (paced 1× by the browser)
or **live from the microphone**, and plays the translated speech of the engine you pick as it's produced.

| Engine | How | Config `type` |
|---|---|---|
| Live Interpreter (personal voice / standard voice) | Speech SDK `TranslationRecognizer`, v2 endpoint, built-in synthesis | `live_interpreter` |
| Cascade · ASR → Translator → TTS | Speech SDK ASR → Azure Translator text API → neural TTS, per segment | `cascade`, `mt: translator` |
| Cascade · ASR → LLM → TTS | same, translation by an Azure OpenAI deployment (context-aware) | `cascade`, `mt: llm` |

Audio flows over one WebSocket (`/api/live/ws`). The browser sends 16 kHz PCM16 in 20 ms chunks;
the server fans it out to the engines and streams back events plus synthesized PCM. Arrival time
of each chunk on the backend is the time base for every latency.

**Metrics** (industry-standard definitions):

| Group | Metric | Definition |
|---|---|---|
| Quality | BLEU, chrF++ | sacreBLEU vs a reference translation (`zh` tokenizer for Chinese, `char` for ja/ko) |
| | ASR-BLEU | BLEU of a fast-transcription transcript of the *synthesized speech*: the standard S2ST metric (on demand: **Evaluate quality**) |
| | GEMBA-DA | reference-free LLM judge, 0–100 per segment (Kocmi & Federmann 2023) (on demand) |
| | Src WER/CER | source recognition vs a source reference |
| Latency | StartOffset (text / audio) | first translated text / audio after speech onset |
| | Segment text / audio | per sentence, from the same reference (that sentence's speech end: service timing, else the VAD pause): final translated text / first translated audio. For continuous streams (personal voice), a sentence's audio start is its burst of audio chunks. Shown per sentence in the results; audio can precede text when the engine speaks from its provisional translation |
| | AL, LAAL | Average Lagging over committed target tokens (Ma et al. 2019; LAAL: Papi et al. 2022), source length = end of last speech |
| | EndOffset | when the translated speech finishes playing (sequential playback) after the speaker stops |
| Stability | Normalized Erasure | target tokens rewritten across partial updates / final tokens (Arivazhagan et al. 2020) |
| | Speech ratio | synthesized speech duration / source speech duration |

Pause, Resume and Stop work for both file and mic. Mic recordings are saved with the run, so they
can be re-scored or re-evaluated later.

Service behaviours found while building this (2026-11):
- **Personal voice** requires auto-detected source language: the service rejects it otherwise
  ("needs LanguageId UND"), so the engine switches to auto and notes it.
- **Live Interpreter in auto mode** returns no source transcript (`"."` / empty) and no usable segment
  timing. Segment latency then falls back to the shared VAD; AL, StartOffset and EndOffset don't depend on it.
- **Plain ASR doesn't support open-range auto-detect**, so the cascade's "auto" uses continuous LID
  over `auto_candidates` (default zh-CN + en-US).
- Azure Translator requires an AIServices account, rather than a SpeechServices-only account.

**Reducing Live Interpreter latency** (measured 2026-11-27 on 40 s of real, fluent Chinese speech):
synthesis waits for each segment to be final, so segment length is what matters.

| Setting | AL | First audio | EndOffset |
|---|---|---|---|
| zh-CN, defaults | 5.3 s | 7.6 s | 8.4 s |
| zh-CN, `segmentation_silence_ms: 150` | **2.7 s** | **3.7 s** | **5.4 s** |
| auto (personal voice), defaults | 8.5 s | 4.9 s | 13.8 s |
| auto (personal voice), `segmentation_silence_ms: 250` | **4.4 s** | 4.8 s | 11.0 s |
| auto (standard voice), `segmentation_silence_ms: 200` | 4.2 s | 4.6 s | 6.1 s |
| (cascade · Translator, auto, same audio) | 7.8 s | 18.3 s | 16.4 s |

- Use a fixed source language when you can: open-range auto-detect costs roughly 1.5–3 s of AL.
  Personal voice requires auto.
- `segmentation_silence_ms` is the main lever: 150–250 ms roughly halves AL. Shorter segments give the
  translator less context, so check quality (Evaluate quality) on your content.
- Semantic segmentation helps less (AL 3.6 s), and the service rejects it combined with a silence timeout.
  `Speech_SegmentationMaximumTimeMs` with short caps is rejected ("Could not validate speech context").
- Personal voice streams one continuous audio track, and its playback ends later than the standard voice's.
- The config keeps only the lowest-latency Live Interpreter setup: the LLM-based backend, one engine each for personal and standard voice (see below). The other settings remain adjustable per variant in the UI.
- **LLM-based Live Interpreter** (`llm: true`, i.e. endpoint `?setfeature=llm`; auto-detect only) was
  measured on the same 40 s:

  | Variant (auto) | AL | Seg audio | GEMBA-DA | Speech ratio | EndOffset |
  |---|---|---|---|---|---|
  | personal voice, silence 250 ms | 4.37 s | 2.12 s | 73 | 1.20 | 11.1 s |
  | personal voice, **LLM** | **2.83 s** | **1.65 s** | **85** | 1.23 | 11.4 s |
  | standard voice, silence 200 ms | 4.11 s | 1.85 s | 66 | 1.06 | 6.0 s |
  | standard voice, **LLM** | **2.67 s** | **1.49 s** | **92** | 1.29 | 13.6 s |

  LLM mode is both faster per sentence and better translated, but its translations are longer. The
  speech then queues up (playback backlog), so EndOffset grows over a long talk.
- **Catch-up playback** (Translation Arena → Playback; on by default). Translated speech is usually longer
  than the original, so it queues behind earlier sentences and the listener drifts behind even though the
  service delivers each sentence promptly. While speech is queued, new audio plays faster without changing
  pitch (WSOLA time-stretch): 1 + 0.1 × backlog seconds, from 0.5 s backlog, capped at 1.25×. The same
  policy is simulated in the metrics ("Heard (catch-up)", "EndOffset (catch-up)"), so past runs show the
  effect too. On a 109 s mic run with personal voice it cut Heard p50 from 5.8 s to 2.8 s and EndOffset
  from 11.3 s to 5.5 s.
- **Network**: TCP connect to the southeastasia endpoint takes ~320 ms from this machine (normal is
  30–80 ms from East Asia). That's likely a VPN or proxy path, and it adds ~0.3 s to every result.

In auto mode, **source captions** come from a side ASR on the same audio (Live Interpreter returns no
source text there). The side ASR is for display and source WER only, and isn't on the latency path.

Helper scripts: `scripts/probe_translation.py` (building blocks), `scripts/probe_li_events.py`
(raw Live Interpreter events), and `scripts/run_translate.py` (command-line comparison at 1× pace).

### Standalone trained-voice diagnostic (not integrated)

After `az login`, run the independent probe using the existing backend environment
(`azure-identity` from the `entra` extra is required):

```powershell
uv run --project backend python scripts\probe_li_custom_voice.py --endpoint https://YOUR-RESOURCE.cognitiveservices.azure.com
```

It reads the official Personal Voice API inventory, runs a `personal-voice` LI baseline
on `samples/tts_zh.wav`, and saves translated text, diagnostics and any synthesized
16 kHz WAV under a new `data/li-custom-voice-*` directory. Optional flags:
`--li-endpoint` (a different LI resource origin), `--audio`, `--target`, `--llm`,
`--timeout` and `--output` (a new directory). No resource or voice is created or modified.
The inventory is the first page only; the report explicitly indicates additional pages.

**This is not yet a successful test of selecting a trained voice.** The
[public LI example](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-use-live-interpreter)
does not document how to select an existing `speakerProfileId`; the
[Personal Voice TTS example](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/personal-voice-how-to-use)
uses SSML, which is not an LI configuration example. Speech Studio demo availability
also does not establish API access or inventory visibility. The probe deliberately
returns exit code **2** and `custom_voice_verdict: not_verified`, even if the baseline
passes, rather than treating ordinary LI speech output as proof of trained-voice selection.
Tokens and speaker identifiers are not written to the report.

## Live Communication

The **Live Communication** tab compares three architectures, one microphone session
at a time. Pick a card, a provider/model and (where supported) a voice, then start.

| Route | Options | Turn behavior |
|---|---|---|
| Three-stage pipeline | Azure Speech STT → `gpt-4o-mini` or `gpt-5.6-luna` → Azure Speech multilingual neural Ava/Andrew; fixed sample voice preview without opening a conversation | Azure Speech silence segmentation (`silence_ms`, default 500); new speech cancels the previous reply |
| Realtime model | Existing Foundry Voice Agents; direct Voice Live `azure-realtime` with built-in `ava` / `andrew`, or `gpt-realtime-2.1` with Azure Speech multilingual neural Ava/Andrew | Foundry settings or experiments for Agents; direct Voice Live supports Smart (Azure semantic VAD), Basic (server VAD), and an interruption switch |
| GPT Live | `gpt-live-1`, native `marin` or `cedar`; optional managed Responses web search | Native full duplex with continuous transcript fragments, not discrete turns. No configurable VAD, meaningful per-turn latency or app-measured interruption count |

Microphone and playback use mono PCM16 at 24 kHz (50 ms input chunks). The cascade
resamples to 16 kHz for Speech recognition and by default detects `zh-CN` and
`en-US` across segments. Keys or Entra credentials stay on the server. With Entra, run
`az login` locally or grant the hosting identity data-plane access to each resource the
selected provider uses, not just to the Foundry project.

See [example provider and resource entries](config/engines.example.yaml). Use a
`speech` resource for Speech SDK, `aoai` for text-model and GPT Live endpoints, and
`foundry` for direct Voice Live. Each model needs to be available on its configured
resource; split the example's shared resources if the models live on different ones.
Enable GPT Live web search only by setting `web_search: true` and a compatible
`delegation_deployment` on the GPT Live resource. This may incur tool charges and
send relevant context to web search. With search disabled no client tools execute.

First-audio metrics exclude playback time. Realtime measures from the service's
speech-stopped event; the cascade measures from the final STT segment and excludes
segmentation time. These metrics do not share the same starting point.
GPT Live audio follows service time ranges when provided. Frames with no range
play in arrival order and are counted as untimed in the saved diagnostics.

### Existing Foundry Voice Agents

Install the optional dependencies:

```powershell
uv sync --project backend --extra entra --extra voice
```

The voice extra is pinned to the **2.7 SDK series** matching the supplied
`client.beta.voice_agents.realtime.connect` sample; later SDKs have changed that API.
The Docker image installs both extras.

Add providers under `communication` in `config/engines.yaml` (see the configuration template):

```yaml
communication:
  - id: foundry.voice
    label: Foundry Voice Agent (azure-realtime)
    type: foundry_voice_agent
    project_endpoint: https://YOUR-RESOURCE.services.ai.azure.com/api/projects/YOUR-PROJECT
    agent_name: YOUR-EXISTING-VOICE-AGENT
```

Model, instructions, voice, tools and turn detection are inherited from Foundry.
The default sends **no session overrides**; configure both audio directions as
24 kHz PCM and enable turn detection with automatic responses in Foundry. Other formats
are rejected explicitly. Hosted agent/MCP tools remain service-managed; a request for
a client-side function fails explicitly because no local function handler is registered.
The bridge waits for the Agent's initial `session.updated`, not just `session.created`
(which contains service defaults), before forwarding microphone audio.

Use headphones. Start a conversation, mute/unmute the microphone, speak over the agent
to stop queued and currently playing audio, and Stop to save. Leave the tab to release
audio and disconnect. Sessions have a one-hour limit. Like the supplied sample, local
playback interruption does not itself truncate previously generated conversation text;
server-side interruption/truncation follows the agent's configuration.

Final transcripts, backchannel flags, requested settings, the actual session-update
payload, effective audio/turn settings, browser processing settings and diagnostics are
stored in `data/communication` and listed **in the new tab**, separate from ASR/translation
History. Raw microphone/reply audio and tool payloads are **not** saved locally.
Conversation IDs refer to the service's own persistence policy. Access to these endpoints
uses the existing application login when enabled.

Run sequential trials with different configured providers or Foundry settings, label
them, then compare connection time and average first-audio latency. A trial label is
only a note, not a settings override. First-audio latency is measured on the backend
from the service's speech-stopped event to its first output-audio delta: it excludes
browser playback, and is not end-to-end conversational latency. Interruption counts
cover speech-start events during an active service response. Natural conversations
are not a controlled benchmark; keep prompts/network conditions comparable.

### Turn-detection and noise experiments

The supplied `microsoft/voice-agent/samples/turn_detection` README is implemented using
`azure_semantic_vad_multilingual`, speech-start acknowledgement/interruption rules,
the contextual classifier, and text end-of-utterance detection with
`microsoft-decision-1` (`high`, 1500 ms by default). Advanced settings use raw JSON
because this SDK's typed models do not expose all fields.

**Important service limits, verified with a real Agent:** a session cannot switch from
`azure-speech` to `azure-speech-streaming`, switch the headset/personal speech frontend,
or enable/disable speech-start/text-EOU detection. A null noise patch did not disable
inherited noise suppression. These are **preconnection settings**, not working live
toggles. The backend rejects mismatched prerequisites before sending microphone audio;
it never silently falls back to another mode.

Create separate test Agents with a **fresh prefix**, then add the printed provider
entries to `communication` in your local configuration:

```powershell
uv run --project backend --extra entra --extra voice python scripts\create_turn_detection_agents.py `
  --provider foundry.voice --prefix my-isolated-turn-test --languages zh-CN en-US
```

The script refuses every existing target name instead of creating another version.
It copies the source model, instructions, voice and tools into four Agents, leaving the
source untouched. All four enable the sample decisions, streaming transcription and
server echo cancellation. Noise modes are `none`, `azure_deep_noise_suppression`,
`azure_deep_noise_suppression_headset`, and `azure_personal_noise_suppression`.
For `none`, the new Agent definition omits `noise_reduction` (not `{type: "none"}`).
Test Agents set `store: false`, disabling Foundry conversation/audio persistence;
local transcript/diagnostic saving still applies. Source prompts/tools are copied,
not the sample's parcel-tracking business logic.

Azure streaming transcription requires explicit languages. For Chinese/English,
the tested setting is **`language: "zh-CN,en-US"`**, a comma-separated locale string,
not the `languages` array (which this service reserves for GPT transcription).
The language order sets the primary language and can affect latency; see
[Voice Live language support](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/voice-live-language-support).

Select a turn-test provider, expand **Session experiments**, and choose the service
noise profile before connecting. The noise selector switches between independently
preconfigured Agents in the same `experiment_group`; it never modifies their versions.
Default **Inherit Foundry settings** uses their saved preset. Select **tune enabled
decisions** to change classifier threshold, phrase lists, fallback word counts and EOU
timeout for just that session. The classifier can be explicitly disabled while keeping
phrase/word rules. The silent-agent side never enables the contextual classifier.
The bridge preserves automatic conversation truncation and verifies requested settings
against the returned effective configuration before declaring the conversation ready.
Service errors retain their codes (for example `invalid_eou_config`).

Disable **Browser noise suppression** when comparing service noise modes and keep mic,
speaker volume and all other settings identical. Requested and browser-reported
processing values are saved separately; an unreported value is unknown. Headset and
personal suppression clean detection audio, **not recognition**, so other speakers
may still appear in transcripts. They are noise-suppression modes, not custom voices.

Suggested trials: split an eight-digit number with a pause under the EOU timeout;
say “mm-hm” while the agent speaks; try a contextual interruption such as “What?”;
then say “Wait, stop.” Backchannels appear as **backchannel (no interruption)** and
are counted separately: their transcription does not clear scheduled/current agent
audio or create a synthetic speech-start event. Compare `none` first, then the three
suppression modes. Configuration acceptance is not evidence that one mode improves
recognition or conversational quality; use actual comparable audio trials.

```powershell
node --experimental-strip-types --test frontend\tests\live-communication.test.mjs
```

## Setup

Prereqs: Python ≥ 3.11 with [uv](https://docs.astral.sh/uv/), Node ≥ 20.

```powershell
# backend deps
cd backend
uv sync --native-tls            # add --extra entra for Microsoft Entra auth
uv run pytest -q

# frontend build (served by the backend)
cd ..\frontend
npm install
npm run build

# focused audio preparation tests (Node >= 22.6 for built-in TypeScript support)
node --experimental-strip-types --test tests\audio-preparation.test.mjs
```

Configure Azure resources:

```powershell
Copy-Item config\engines.example.yaml config\engines.yaml   # edit endpoints / deployment names
Copy-Item .env.example .env                                  # put keys here (SPEECH_KEY, AOAI_KEY, FOUNDRY_KEY)
```

- Keep `.env`, local credentials, uploaded recordings and run history out of Git. Commit only
  the configuration templates; never put keys or passwords directly in YAML or scripts.
- Each engine points at a `resource`. Features live in different regions, so add as many resources as you need.
- `auth: entra` uses `DefaultAzureCredential` (e.g. `az login`). Install it first with `uv sync --extra entra`.
- Use **Settings → Test resource connectivity** to verify the endpoints and keys.

### Microsoft Entra (DefaultAzureCredential)

Install with `uv sync --native-tls --extra entra` (on Windows ARM64 this pins `cryptography==46.0.3`,
the newest version with an ARM64 wheel). Run `az login` first. Values like endpoints and resource IDs
can live in `.env` and be referenced from `engines.yaml` as `${VAR}`.

- **Speech resource without a custom subdomain** (regional endpoint `https://<region>.api.cognitive.microsoft.com`):
  set `resource_id` (ARM id) and `region`. The Speech SDK then authenticates with `aad#<resource_id>#<token>`.
  REST APIs such as fast transcription reject Entra tokens on regional endpoints, so batch engines
  need a custom-subdomain resource (`https://<name>.cognitiveservices.azure.com`).
- **Azure OpenAI / Foundry**: a Bearer token with scope `https://ai.azure.com/.default` (Realtime API and `/audio`).
- `scripts/probe_azure.py` checks which auth form each endpoint accepts, and `scripts/run_compare.py`
  drives a comparison through the API from the command line.

Token acquisition is excluded from latency: it is recorded as `auth_ms`, separate from `connect_ms`.

## Run

```powershell
cd backend
uv run uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000. For frontend development with hot reload, run `npm run dev` in `frontend/` (http://localhost:5173, proxies `/api` to :8000).

Regenerate the built-in TTS samples (Windows):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\make_samples.ps1
```

The samples are synthetic and clean. Use them to sanity-check the pipeline, not to rank models; for real comparisons, upload real recordings with a reference transcript.

**FLEURS samples (real speech, human transcripts).** `samples/fleurs/` holds 8 parallel sentences from the
Google FLEURS test split (`cmn_hans_cn`, `en_us`; CC BY 4.0, attribution in `samples/fleurs/README.md`).
Each sentence was read by a native speaker in both languages, so the Chinese transcript is the reference
translation of the English clip and vice versa. The app lists two 8-sentence sets (~75 s, 0.8 s pauses
between sentences) and three single sentences per language. Regenerate or fetch more with
`uv run --project backend python scripts/fetch_fleurs.py --n 8`. It streams only the needed clips and
caches them under `~/Downloads/fleurs-dl/clips`.

## How latency is measured (batch)

All times are taken on the backend's monotonic clock from the moment the request starts:

- **upload**: the last request-body byte has been handed to the socket
- **TTFB**: response headers received (for synchronous APIs, roughly when processing is done)
- **first token**: first `transcript.text.delta`, only when `stream=true`
- **E2E**: full response body received
- **RTF** = (E2E − upload) / audio duration

Network distance to each resource's region is included in these numbers. Run the backend close to the resources, and use repeats, before drawing conclusions.

## Layout

```
backend/app/
  engines/        batch adapters: fast_transcription.py, aoai_audio.py, mock.py, registry.py
  realtime/       pcm.py (WAV/resample/VAD/commits), session.py (pacer + fan-out),
                  speech_sdk.py, realtime_ws.py (MAI + GPT realtime), mock.py
  metrics/        normalize.py, align.py, score.py (batch), realtime_score.py
  runner.py       executes runs (engines x repeats, parallel/sequential)
  main.py         FastAPI routes + serves frontend/dist
backend/tests/    metric + adapter (fake HTTP) + API tests
frontend/src/     React UI (Batch / Realtime Arena, History, Settings), hand-rolled SVG charts + timeline
config/           engines.example.yaml
samples/          TTS + FLEURS samples, manifest.json (reference text + reference translations)
data/             runs DB + uploaded audio (git-ignored)
```

## Deploy to Azure (Container Apps)

Deploy the image to your own Container App with a user-assigned managed identity.
Grant the identity *Cognitive Services User* on the Azure AI resources and *AcrPull* on
the container registry; keep the registry admin user disabled.
Store the login password in a Container Apps secret, not in the repository.
Before building, configure `config/engines.yaml` with your endpoints and environment-variable
references, never literal credentials. A clean checkout builds with the example configuration;
replace its placeholder endpoints before calling Azure, or mount your configuration and set
`PLAYGROUND_ENGINES` to its path.

- **Auth to Azure AI.** There are no keys. `DefaultAzureCredential` picks up the user-assigned identity through `AZURE_CLIENT_ID`.
- **App settings.** The app gets the same settings as `.env` as environment variables, plus `PLAYGROUND_MOCK=0`.
- **Login.** Login is on when `APP_USERNAME` and `APP_PASSWORD` are set; see `backend/app/login.py`.
  - Signing in sets an HMAC-signed, HttpOnly, Secure cookie that lasts 12 h (`SESSION_HOURS`).
  - The cookie covers the API and the live WebSocket. Pages redirect to `/login`, and the API returns 401.
  - `/healthz` stays open for probes.
- **Storage.** Run history (SQLite and uploaded or recorded audio) lives in the container's `/data`. It is lost when the container restarts or a new revision deploys. Mount an Azure Files share at `/data` if history must persist.
- **One replica.** Live sessions keep state in memory, so do not scale beyond one replica.

Ship a new version after code changes:

```powershell
az acr build -r <registry> -t voiceplayground:v2 .
```

```powershell
az containerapp update -n <app-name> -g <resource-group> --image <registry>.azurecr.io/voiceplayground:v2
```

Change the password in your deployment secret. With the default password-derived signing key,
this also signs everyone out; rotate `SESSION_SECRET` too if you configured it explicitly:

```powershell
az containerapp secret set -n <app-name> -g <resource-group> --secrets app-password=<new-password>
```

```powershell
az containerapp revision restart -n <app-name> -g <resource-group> --revision <revision-name>
```

The CLI scripts work against the deployment once you set `VP_BASE`, `VP_USER` and `VP_PASSWORD`. For example, `scripts/run_translate.py` streams over `wss://` with the session cookie.

## Speaker diarization

Engines that can label speakers show a **Speakers** tag in the engine list. Click the tag to turn diarization on for that engine, or use the **Speaker diarization** switch above the list to set it for every selected engine that supports it.

| Mode | Engines with diarization | Notes |
|---|---|---|
| Realtime | Speech real-time standard, mono and multi post-refinement | Uses ConversationTranscriber. Open-range language detection is not supported there, so multi refinement falls back to continuous LID over `candidate_locales`. |
| Realtime | not MAI-2 streaming, gpt-realtime-whisper, gpt-live-transcribe | MAI-2 streaming returns empty speaker IDs. The realtime WebSocket APIs return none. |
| Batch | Fast transcription, LLM Speech, MAI-Transcribe-2 | MAI rejects `maxSpeakers`, so it is not sent. `gpt-4o-transcribe-diarize` diarizes by model choice. |

Things to know:
- **Latency cost (realtime).** ConversationTranscriber holds each final until it has assigned a speaker. On the dialogue samples, Final p50 went from about 0.9 s to 4 s for standard, and to about 10 s with post-refinement. Partials still arrive early.
- **No connection pre-open.** ConversationTranscriber can't pre-open its connection, so its setup time is part of TTFT.
- **Metrics.** Results add *Speakers* (detected / ground truth), *Spk confusion* and *Turns OK*, plus a "By speaker" transcript.
  - *Spk confusion* is the share of jointly covered speech attributed to the wrong speaker after the best one-to-one label mapping (the confusion term of DER).
  - *Turns OK* counts ground-truth turns whose dominant label maps to the right speaker.
  - Both need a sample with ground-truth `speakers` turns in `samples/manifest.json`.
- **Ground-truth samples.** `dialog_zh_2spk` and `dialog_en_2spk` are two-voice TTS dialogues with exact turn times; regenerate them with `scripts/make_dialog.py`. Distinct synthetic voices are easy to separate. For a harder test, use real recordings with overlapping speech, similar voices or more speakers.
