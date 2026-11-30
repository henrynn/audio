"""Probe the building blocks of the Translation Arena (Entra / DefaultAzureCredential).

  uv run --project backend python scripts/probe_translation.py
Prints status only (no tokens).
"""
import json
import threading
import time
from pathlib import Path

import azure.cognitiveservices.speech as sdk
import httpx
from azure.identity import DefaultAzureCredential

ROOT = Path(__file__).resolve().parents[1]
WAV = ROOT / "samples" / "tts_zh.wav"
LI_DOMAIN = "smarthotel-liveinterpreter"
FOUNDRY = "sbxdemo-foundry-1fe2"
cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
cs = cred.get_token("https://cognitiveservices.azure.com/.default").token
ai = cred.get_token("https://ai.azure.com/.default").token


def live_interpreter(voice: str) -> str:
    cfg = sdk.translation.SpeechTranslationConfig(
        endpoint=f"wss://{LI_DOMAIN}.cognitiveservices.azure.com/stt/speech/universal/v2", token_credential=cred)
    cfg.add_target_language("en")
    cfg.voice_name = voice
    if voice == "personal-voice":
        cfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Riff16Khz16BitMonoPcm)
    rec = sdk.translation.TranslationRecognizer(
        translation_config=cfg, auto_detect_source_language_config=sdk.languageconfig.AutoDetectSourceLanguageConfig(),
        audio_config=sdk.audio.AudioConfig(filename=str(WAV)))
    out, audio, err, done = [], [0, 0], [], threading.Event()
    t0 = time.perf_counter()
    first = {}

    def on_rec(e):
        if e.result.translations.get("en"):
            out.append(e.result.translations["en"])
            first.setdefault("text", (time.perf_counter() - t0) * 1000)

    def on_syn(e):
        if e.result.audio:
            audio[0] += len(e.result.audio)
            audio[1] += 1
            first.setdefault("audio", (time.perf_counter() - t0) * 1000)

    rec.recognized.connect(on_rec)
    rec.synthesizing.connect(on_syn)
    rec.canceled.connect(lambda e: (err.append(e.error_details) if e.reason == sdk.CancellationReason.Error else None, done.set()))
    rec.session_stopped.connect(lambda e: done.set())
    rec.start_continuous_recognition_async().get()
    done.wait(60)
    rec.stop_continuous_recognition_async().get()
    if err:
        return "ERR " + err[0][:160]
    return f"OK text={' '.join(out)[:70]!r} audio={audio[0]}B/{audio[1]} chunks first_text={first.get('text', 0):.0f}ms first_audio={first.get('audio', 0):.0f}ms"


def tts() -> str:
    cfg = sdk.SpeechConfig(endpoint=f"https://{LI_DOMAIN}.cognitiveservices.azure.com/", token_credential=cred)
    cfg.speech_synthesis_voice_name = "en-US-AvaMultilingualNeural"
    syn = sdk.SpeechSynthesizer(speech_config=cfg, audio_config=None)
    first = {}
    t0 = time.perf_counter()
    syn.synthesizing.connect(lambda e: first.setdefault("chunk", (time.perf_counter() - t0) * 1000))
    r = syn.speak_text_async("The weather is nice today, let's take a walk in the park.").get()
    if r.reason != sdk.ResultReason.SynthesizingAudioCompleted:
        return "ERR " + str(r.cancellation_details.error_details)[:160]
    return f"OK {len(r.audio_data)}B first_chunk={first.get('chunk', 0):.0f}ms total={(time.perf_counter() - t0) * 1000:.0f}ms"


def translator(host: str) -> str:
    url = f"https://{host}.cognitiveservices.azure.com/translator/text/v3.0/translate?api-version=3.0&to=en"
    t = time.perf_counter()
    r = httpx.post(url, headers={"Authorization": f"Bearer {cs}"}, json=[{"Text": "今天天气很好，我们一起去公园散步吧。"}], timeout=30)
    ms = (time.perf_counter() - t) * 1000
    try:
        return f"{r.status_code} {ms:.0f}ms {r.json()[0]['translations'][0]['text']}"
    except Exception:
        return f"{r.status_code} {ms:.0f}ms {r.text[:160]}"


def llm() -> str:
    t = time.perf_counter()
    r = httpx.post(f"https://{FOUNDRY}.openai.azure.com/openai/v1/chat/completions",
                   headers={"Authorization": f"Bearer {ai}"},
                   json={"model": "gpt-5.4-mini", "messages": [
                       {"role": "system", "content": "Translate the user text to English. Output only the translation."},
                       {"role": "user", "content": "今天天气很好，我们一起去公园散步吧。"}]}, timeout=60)
    ms = (time.perf_counter() - t) * 1000
    try:
        return f"{r.status_code} {ms:.0f}ms {r.json()['choices'][0]['message']['content']}"
    except Exception:
        return f"{r.status_code} {ms:.0f}ms {r.text[:200]}"


print("LiveInterpreter personal-voice:", live_interpreter("personal-voice"), flush=True)
print("LiveInterpreter standard voice:", live_interpreter("en-US-AvaMultilingualNeural"), flush=True)
print("TTS (standard, Entra)         :", tts(), flush=True)
for host in (LI_DOMAIN, FOUNDRY, "voiceplay-speech-sea-1fe2"):
    print(f"Translator via {host:27s}:", translator(host), flush=True)
print("LLM translate gpt-5.4-mini    :", llm(), flush=True)
