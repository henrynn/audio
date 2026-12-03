"""Standalone CLI-authenticated LI / Personal Voice diagnostic; no playground imports.

uv run --project backend python scripts/probe_li_custom_voice.py \
    --endpoint https://YOUR-RESOURCE.cognitiveservices.azure.com

Exit 2 means the requested trained-voice selection remains unverified, even if
the ordinary personal-voice LI baseline produces translated speech.
"""
from __future__ import annotations

import argparse
import io
import json
import threading
import time
import wave
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import azure.cognitiveservices.speech as sdk
import httpx
from azure.identity import AzureCliCredential

ROOT = Path(__file__).resolve().parents[1]
SCOPE = "https://cognitiveservices.azure.com/.default"


def pcm_audio(chunks: list[bytes]) -> bytes:
    parts = []
    for chunk in chunks:
        if chunk.startswith(b"RIFF"):
            with wave.open(io.BytesIO(chunk)) as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, "NONE"):
                    raise ValueError("Unexpected synthesized WAV format; expected mono PCM16 at 16 kHz")
                chunk = wav.readframes(wav.getnframes())
        parts.append(chunk)
    pcm = b"".join(parts)
    if len(pcm) % 2:
        raise ValueError("Incomplete PCM16 sample in synthesized audio")
    return pcm


def voice_inventory(endpoint: str, credential: AzureCliCredential) -> dict:
    headers = {"Authorization": f"Bearer {credential.get_token(SCOPE).token}"}
    with httpx.Client(headers=headers, timeout=30) as client:
        response = client.get(
            endpoint + "/customvoice/personalvoices",
            params={"api-version": "2026-01-01"},
        )
        response.raise_for_status()
        data = response.json()
    voices = data["value"]
    # Do not persist speaker identifiers, recordings, or tokens in the report.
    return {
        "http_status": response.status_code,
        "count_on_first_page": len(voices),
        "has_more_pages": bool(data.get("nextLink")),
        "voices": [
            {"status": voice["status"], "has_speaker_profile": bool(voice.get("speakerProfileId"))}
            for voice in voices
        ],
    }


def baseline(
    endpoint: str, credential: AzureCliCredential, audio: Path,
    target: str, timeout: float, output: Path, llm: bool,
) -> dict:
    endpoint = endpoint.replace("https://", "wss://", 1) + "/stt/speech/universal/v2"
    if llm:
        endpoint += "?setfeature=llm"
    cfg = sdk.translation.SpeechTranslationConfig(endpoint=endpoint, token_credential=credential)
    cfg.add_target_language(target)
    cfg.voice_name = "personal-voice"
    cfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Riff16Khz16BitMonoPcm)
    rec = sdk.translation.TranslationRecognizer(
        translation_config=cfg,
        auto_detect_source_language_config=sdk.languageconfig.AutoDetectSourceLanguageConfig(),
        audio_config=sdk.audio.AudioConfig(filename=str(audio)),
    )
    done = threading.Event()
    translations: list[str] = []
    chunks: list[bytes] = []
    errors: list[str] = []
    first_audio_ms = None
    started = time.perf_counter()

    def recognized(event):
        if event.result.reason == sdk.ResultReason.TranslatedSpeech:
            text = event.result.translations.get(target, "").strip()
            if text:
                translations.append(text)
                print(f"TRANSLATED: {text}", flush=True)

    def synthesizing(event):
        nonlocal first_audio_ms
        if event.result.audio:
            if first_audio_ms is None:
                first_audio_ms = (time.perf_counter() - started) * 1000
            chunks.append(bytes(event.result.audio))

    def canceled(event):
        if event.reason == sdk.CancellationReason.Error:
            errors.append(f"{event.error_code}: {event.error_details}")
        elif event.reason != sdk.CancellationReason.EndOfStream:
            errors.append(f"Unexpected cancellation: {event.reason}")
        done.set()

    rec.recognized.connect(recognized)
    rec.synthesizing.connect(synthesizing)
    rec.canceled.connect(canceled)
    rec.session_stopped.connect(lambda _event: done.set())
    try:
        rec.start_continuous_recognition_async().get()
        if not done.wait(timeout):
            errors.append(f"No session completion within {timeout:g}s")
    finally:
        rec.stop_continuous_recognition_async().get()

    pcm = pcm_audio(chunks)
    if not translations:
        errors.append("No translated text received")
    if not pcm:
        errors.append("No synthesized audio received")
    else:
        with wave.open(str(output / "li-personal-voice.wav"), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(pcm)

    return {
        "status": "failed" if errors else "passed",
        "endpoint": endpoint,
        "voice": cfg.voice_name,
        "selected_trained_profile": False,
        "target_language": target,
        "translations": translations,
        "audio_bytes": len(pcm),
        "audio_duration_s": len(pcm) / 32000,
        "first_audio_ms": first_audio_ms,
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True, help="HTTPS Speech resource origin (Personal Voice)")
    parser.add_argument("--li-endpoint", help="Optional separate HTTPS resource origin for the LI baseline")
    parser.add_argument("--audio", type=Path, default=ROOT / "samples" / "tts_zh.wav")
    parser.add_argument("--target", default="en")
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--llm", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    for endpoint in (args.endpoint, args.li_endpoint or args.endpoint):
        url = urlsplit(endpoint)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in ("", "/") or url.query or url.fragment):
            parser.error("Endpoints must be HTTPS resource origins, without paths, credentials, or query strings")
    if not args.timeout > 0:
        parser.error("--timeout must be positive")
    with wave.open(str(args.audio)) as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, "NONE"):
            parser.error("--audio must be mono PCM16, 16 kHz WAV")
        if not wav.getnframes():
            parser.error("--audio must not be empty")

    output = args.output or ROOT / "data" / ("li-custom-voice-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    output.mkdir(parents=True, exist_ok=False)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "sdk_version": sdk.__version__,
        "auth": "AzureCliCredential",
        "personal_voice_endpoint": args.endpoint.rstrip("/"),
        "custom_voice_verdict": "not_verified",
        "reason": (
            "The public LI sample uses voice_name=personal-voice but does not document "
            "selecting a previously created speakerProfileId. Baseline audio is not proof "
            "that the trained voice was selected."
        ),
    }
    with AzureCliCredential() as credential:
        try:
            report["personal_voice_inventory"] = voice_inventory(args.endpoint.rstrip("/"), credential)
        except httpx.HTTPError as error:
            report["personal_voice_inventory"] = {"status": "failed", "error": str(error)}
        try:
            report["li_baseline"] = baseline(
                (args.li_endpoint or args.endpoint).rstrip("/"), credential,
                args.audio, args.target, args.timeout, output, args.llm,
            )
        except (RuntimeError, OSError, ValueError, wave.Error, EOFError) as error:
            report["li_baseline"] = {"status": "failed", "error": str(error)}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    (output / "report.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"Saved to {output}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
