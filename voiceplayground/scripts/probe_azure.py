"""One-off probe: which Entra auth forms do the configured endpoints accept?

Run: uv run --project backend python scripts/probe_azure.py
Prints status only (never tokens).
"""
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
import websockets
from azure.identity import DefaultAzureCredential

ROOT = Path(__file__).resolve().parents[1]
WAV = ROOT / "samples" / "tts_en.wav"
SPEECH_RID = "/subscriptions/1fe20628-bca5-4f55-adde-8f3e44ef17fe/resourceGroups/smarthotel/providers/Microsoft.CognitiveServices/accounts/liveinterpreter"
SPEECH_REGION = "southeastasia"
AOAI = "https://sbxdemo-foundry-1fe2.openai.azure.com"
AOAI_CS = "https://sbxdemo-foundry-1fe2.cognitiveservices.azure.com"

cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
cs_tok = cred.get_token("https://cognitiveservices.azure.com/.default").token
ai_tok = cred.get_token("https://ai.azure.com/.default").token


def fast(url: str, auth: str, definition: dict) -> str:
    files = {"audio": ("a.wav", WAV.read_bytes(), "audio/wav"), "definition": (None, json.dumps(definition))}
    t = time.perf_counter()
    r = httpx.post(url, headers={"Authorization": auth}, files=files, timeout=120)
    dt = (time.perf_counter() - t) * 1000
    try:
        body = r.json()
        txt = (body.get("combinedPhrases") or [{}])[0].get("text") or body.get("error", {}).get("message") or str(body)[:160]
    except ValueError:
        txt = r.text[:160]
    return f"{r.status_code} {dt:.0f}ms {txt[:110]}"


def sdk(params: dict) -> str:
    import azure.cognitiveservices.speech as s

    cfg = s.SpeechConfig(auth_token=f"aad#{SPEECH_RID}#{cs_tok}", region=SPEECH_REGION)
    if params.get("locale"):
        cfg.speech_recognition_language = params["locale"]
    if params.get("model"):
        cfg.model = params["model"]
    if params.get("pp"):
        cfg.set_property(s.PropertyId.SpeechServiceResponse_PostProcessingOption, params["pp"])
    kw = {"speech_config": cfg, "audio_config": s.audio.AudioConfig(filename=str(WAV))}
    if params.get("open"):
        kw["auto_detect_source_language_config"] = s.languageconfig.AutoDetectSourceLanguageConfig()
    rec = s.SpeechRecognizer(**kw)
    out, err, done = [], [], [False]
    rec.recognized.connect(lambda e: out.append(e.result.text) if e.result.text else None)
    rec.canceled.connect(lambda e: err.append(f"{e.cancellation_details.code}: {e.cancellation_details.error_details}") if e.cancellation_details.reason == s.CancellationReason.Error else None)
    rec.session_stopped.connect(lambda e: done.__setitem__(0, True))
    rec.canceled.connect(lambda e: done.__setitem__(0, True))
    rec.start_continuous_recognition_async().get()
    t = time.time()
    while not done[0] and time.time() - t < 40:
        time.sleep(0.2)
    rec.stop_continuous_recognition_async().get()
    return ("ERR " + err[0][:160]) if err else ("OK " + " ".join(out)[:110])


async def rt(deployment: str, extra: dict) -> str:
    url = AOAI.replace("https://", "wss://") + "/openai/v1/realtime?intent=transcription"
    try:
        async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {ai_tok}"}, open_timeout=15) as ws:
            await ws.send(json.dumps({"type": "session.update", "session": {"type": "transcription", "audio": {"input": {
                "format": {"type": "audio/pcm", "rate": 24000}, "transcription": {"model": deployment, **extra}, "turn_detection": None}}}}))
            seen = []
            async with asyncio.timeout(15):
                while True:
                    ev = json.loads(await ws.recv())
                    seen.append(ev.get("type"))
                    if ev.get("type") in ("session.updated", "error"):
                        return f"{seen} {json.dumps(ev.get('error'))[:200] if ev.get('type') == 'error' else ''}"
    except Exception as e:
        return f"{type(e).__name__}: {str(e)[:200]}"


which = sys.argv[1:] or ["sdk", "fast", "rt"]
if "sdk" in which:
    for name, p in [("std en-US", {"locale": "en-US"}), ("refine mono", {"locale": "en-US", "pp": "PostRefinement"}),
                    ("refine multi", {"pp": "PostRefinement", "open": True}), ("mai2 stream", {"model": "mai-transcribe-2-streaming"})]:
        print(f"SDK {SPEECH_REGION} {name:13s}", sdk(p), flush=True)
if "fast" in which:
    reg = f"https://{SPEECH_REGION}.api.cognitive.microsoft.com/speechtotext/transcriptions:transcribe?api-version=2025-10-15"
    cs = f"{AOAI_CS}/speechtotext/transcriptions:transcribe?api-version=2025-10-15"
    print("FAST regional Bearer        ", fast(reg, f"Bearer {cs_tok}", {"locales": ["en-US"]}), flush=True)
    print("FAST regional Bearer aad#   ", fast(reg, f"Bearer aad#{SPEECH_RID}#{cs_tok}", {"locales": ["en-US"]}), flush=True)
    for name, d in [("default", {"locales": ["en-US"]}), ("llm", {"enhancedMode": {"enabled": True, "task": "transcribe"}}),
                    ("mai2", {"enhancedMode": {"enabled": True, "model": "MAI-Transcribe-2"}})]:
        print(f"FAST sbxdemo {name:8s}       ", fast(cs, f"Bearer {cs_tok}", d), flush=True)
if "rt" in which:
    print("RT gpt-realtime-whisper", asyncio.run(rt("voiceplay-gpt-realtime-whisper", {"delay": "medium"})), flush=True)
    print("RT gpt-live-transcribe ", asyncio.run(rt("voiceplay-gpt-live-transcribe", {})), flush=True)
