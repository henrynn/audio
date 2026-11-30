# voiceplayground

Compare Azure speech-to-text options side by side on the same audio: accuracy (WER / CER / MER)
and latency. See [PLAN.md](PLAN.md) for the roadmap and
[docs/01-azure-asr-landscape.md](docs/01-azure-asr-landscape.md) for the option survey.

**Status: Batch Arena, Realtime Arena and Translation Arena (incl. microphone) are working against real Azure resources.** Still open from
the plan: microphone input for the ASR Realtime Arena, repeated runs with statistics for realtime, and word-level latency.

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
