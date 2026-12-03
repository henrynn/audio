"""Synthesize two-speaker dialogue samples (Azure TTS, two voices) with exact speaker turns for diarization tests.

  uv run --project backend python scripts/make_dialog.py

Writes samples/dialog/*.wav and adds `dialog_*` entries to samples/manifest.json. Each entry carries
`speakers`: [{"speaker", "start_ms", "end_ms", "text"}], the ground truth for the speaker metrics.
Uses the Speech resource in LI_ENDPOINT (.env) with Entra auth.
"""
from __future__ import annotations

import json
import os
import random
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
OUT = ROOT / "samples" / "dialog"
RATE = 16000

DIALOGS = {
    "zh": {
        "language": "zh-CN", "name": "对话 · 中文两人（酒店前台，TTS）",
        "voices": {"A": "zh-CN-XiaoxiaoNeural", "B": "zh-CN-YunxiNeural"},
        "turns": [
            ("A", "您好，欢迎入住，请问有预订吗？"),
            ("B", "有的，我订了两晚的大床房，名字是王磊。"),
            ("A", "好的，王先生，请出示一下您的身份证。"),
            ("B", "给你。对了，房间能安排在高一点的楼层吗？比较安静。"),
            ("A", "没问题，给您安排在十八楼，早餐在二楼餐厅，早上六点半到十点。"),
            ("B", "好的，谢谢。附近有地铁站吗？"),
            ("A", "出门右转走五分钟就是二号线。这是您的房卡，祝您入住愉快。"),
            ("B", "太好了，谢谢你。"),
        ],
    },
    "en": {
        "language": "en-US", "name": "Dialogue · English, 2 speakers (support call, TTS)",
        "voices": {"A": "en-US-AvaNeural", "B": "en-US-AndrewNeural"},
        "turns": [
            ("A", "Thanks for calling support, this is Emma. How can I help you today?"),
            ("B", "Hi Emma. My smart speaker stopped connecting to Wi-Fi after the last update."),
            ("A", "Sorry to hear that. Is the light on top blinking orange or solid red?"),
            ("B", "It's blinking orange, and it restarts every few minutes."),
            ("A", "Okay. Please hold the mute button for ten seconds until you hear a chime."),
            ("B", "Done. It just chimed, and now the light is blue."),
            ("A", "Great, that means it's back in setup mode. Open the app and add the device again."),
            ("B", "It worked. Thanks a lot for your help."),
        ],
    },
}


def speech_config(sdk):
    from azure.identity import DefaultAzureCredential

    ep = os.environ.get("LI_ENDPOINT")
    if not ep:
        raise SystemExit("LI_ENDPOINT is not set in .env")
    cfg = sdk.SpeechConfig(endpoint=ep, token_credential=DefaultAzureCredential())
    cfg.set_speech_synthesis_output_format(sdk.SpeechSynthesisOutputFormat.Raw16Khz16BitMonoPcm)
    return cfg


def synth(sdk, cfg, voice: str, text: str) -> bytes:
    cfg.speech_synthesis_voice_name = voice
    s = sdk.SpeechSynthesizer(speech_config=cfg, audio_config=None)
    r = s.speak_text_async(text).get()
    if r.reason != sdk.ResultReason.SynthesizingAudioCompleted:
        raise SystemExit(f"TTS failed for {voice}: {r.cancellation_details.error_details}")
    return bytes(r.audio_data)


def trim(pcm: bytes, thresh: int = 300) -> bytes:
    """Strip leading/trailing near-silence so turn boundaries are tight."""
    import numpy as np

    x = np.frombuffer(pcm, "<i2")
    idx = np.flatnonzero(np.abs(x) > thresh)
    if not len(idx):
        return pcm
    a, b = max(0, idx[0] - 160), min(len(x), idx[-1] + 160)
    return x[a:b].tobytes()


def main() -> None:
    import azure.cognitiveservices.speech as sdk

    OUT.mkdir(parents=True, exist_ok=True)
    cfg = speech_config(sdk)
    rnd = random.Random(7)
    mpath = ROOT / "samples" / "manifest.json"
    manifest = [s for s in json.loads(mpath.read_text(encoding="utf-8")) if not s["id"].startswith("dialog_")]
    for key, d in DIALOGS.items():
        pcm, turns = bytearray(b"\x00\x00" * int(RATE * 0.3)), []
        for spk, text in d["turns"]:
            clip = trim(synth(sdk, cfg, d["voices"][spk], text))
            start = len(pcm) / 2 / RATE * 1000
            pcm += clip
            turns.append({"speaker": spk, "start_ms": round(start), "end_ms": round(len(pcm) / 2 / RATE * 1000),
                          "text": text})
            pcm += b"\x00\x00" * int(RATE * rnd.uniform(0.35, 0.8))  # natural turn-taking gap
        path = OUT / f"{key}_2spk.wav"
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(bytes(pcm))
        sep = "" if key == "zh" else " "
        manifest.append({"id": f"dialog_{key}_2spk", "name": f"{d['name']} (~{len(pcm) / 2 / RATE:.0f}s)",
                         "file": f"dialog/{key}_2spk.wav", "language": d["language"],
                         "reference": sep.join(t["text"] for t in turns), "speakers": turns,
                         "source": "Azure TTS, " + " / ".join(d["voices"].values())})
        print(f"{path.name}: {len(turns)} turns, {len(pcm) / 2 / RATE:.1f}s")
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
