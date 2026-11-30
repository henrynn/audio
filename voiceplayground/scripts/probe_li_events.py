"""Real-time paced Live Interpreter probe: prints every event with its time (debugging aid).

  uv run --project backend python scripts/probe_li_events.py <wav> <auto|zh-CN|...> [seconds]
"""
import sys
import threading
import time
import wave

import azure.cognitiveservices.speech as sdk
from azure.identity import DefaultAzureCredential

path, src_lang = sys.argv[1], sys.argv[2]
limit_s = float(sys.argv[3]) if len(sys.argv) > 3 else 1e9
cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
cfg = sdk.translation.SpeechTranslationConfig(
    endpoint="wss://smarthotel-liveinterpreter.cognitiveservices.azure.com/stt/speech/universal/v2", token_credential=cred)
cfg.add_target_language("en")
kw = {}
if src_lang == "auto":
    kw["auto_detect_source_language_config"] = sdk.languageconfig.AutoDetectSourceLanguageConfig()
else:
    cfg.speech_recognition_language = src_lang
stream = sdk.audio.PushAudioInputStream(sdk.audio.AudioStreamFormat(16000, 16, 1))
rec = sdk.translation.TranslationRecognizer(translation_config=cfg, audio_config=sdk.audio.AudioConfig(stream=stream), **kw)
t0 = [0.0]
done = threading.Event()
ms = lambda: (time.perf_counter() - t0[0]) * 1000  # noqa: E731
rec.recognizing.connect(lambda e: print(f"{ms():7.0f} recognizing src={e.result.text[:40]!r} tgt={e.result.translations.get('en', '')[:50]!r}", flush=True))
rec.recognized.connect(lambda e: print(f"{ms():7.0f} RECOGNIZED reason={e.result.reason} src={e.result.text[:50]!r} tgt={e.result.translations.get('en', '')[:60]!r} off={e.result.offset / 1e4:.0f} dur={e.result.duration / 1e4:.0f}", flush=True))
rec.canceled.connect(lambda e: (print(f"{ms():7.0f} CANCELED {e.reason} {e.error_details}", flush=True), done.set()))
rec.session_stopped.connect(lambda e: done.set())
conn = sdk.Connection.from_recognizer(rec)
conn.open(True)
rec.start_continuous_recognition_async().get()
with wave.open(path) as w:
    pcm = w.readframes(min(w.getnframes(), int(limit_s * 16000)))
t0[0] = time.perf_counter()
for k, i in enumerate(range(0, len(pcm), 640)):
    time.sleep(max(0, t0[0] + (k + 1) * 0.02 - time.perf_counter()))
    stream.write(pcm[i:i + 640])
print(f"{ms():7.0f} -- audio done ({len(pcm) / 32000:.1f}s)", flush=True)
stream.close()
done.wait(30)
rec.stop_continuous_recognition_async().get()
