"""Stream a sample through /api/live/ws at real-time pace and print the translation metrics.

  uv run --project backend python scripts/run_translate.py tts_zh en [zh-CN|auto|mixed] tr.li.personal tr.cascade.translator ...
"""
import asyncio
import json
import os
import sys
import time
import wave
from pathlib import Path

import httpx
import websockets

ROOT = Path(__file__).resolve().parents[1]
from _client import WS_BASE, client, cookie_header


def parse_engine(arg: str) -> dict:
    """engine_id or engine_id:key=value,key=value (becomes a variant with that alias)."""
    eid, _, rest = arg.partition(":")
    params = {}
    for kv in filter(None, rest.split(",")):
        k, v = kv.split("=", 1)
        params[k] = int(v) if v.lstrip("-").isdigit() else v
    return {"engine_id": eid, "params": params, "alias": rest or None}


async def main() -> None:
    sample_id, target, *engines = sys.argv[1:]
    src_lang = "auto"
    if engines and not engines[0].startswith(("tr.", "mock.")):  # optional source language
        src_lang, engines = engines[0], engines[1:]
    http = client()
    samples = {s["sample_id"]: s for s in http.get("/api/samples").json()}
    if sample_id in samples:
        s = samples[sample_id]
        wav_path = ROOT / "samples" / s["file"]
    else:  # an uploaded audio id (16 kHz mono WAV in data/audio)
        wav_path = next((ROOT / "data" / "audio").glob(f"{sample_id}.*"))
        s = {"id": sample_id, "reference": "", "translations": {}}
    with wave.open(str(wav_path)) as w:
        pcm = w.readframes(w.getnframes())
    async with websockets.connect(f"{WS_BASE}/api/live/ws", max_size=None,
                                  additional_headers=cookie_header(http)) as ws:
        await ws.send(json.dumps({
            "source": "file", "audio_id": s["id"], "reference": s["reference"],
            "reference_translation": s.get("translations", {}).get(target, ""),
            "source_language": src_lang, "target_language": target,
            "engines": [parse_engine(e) for e in engines],
        }))
        ready = json.loads(await ws.recv())
        if ready["type"] != "ready":
            raise SystemExit(f"not ready: {ready}")
        print("ready:", [e["key"] for e in ready["engines"]], flush=True)

        async def sender():
            step = 640  # 20 ms @ 16 kHz
            t0 = time.perf_counter()
            for k, i in enumerate(range(0, len(pcm), step)):
                await asyncio.sleep(max(0, t0 + (k + 1) * 0.02 - time.perf_counter()))
                await ws.send(pcm[i:i + step])
            await ws.send(json.dumps({"type": "end"}))

        send_task = asyncio.create_task(sender())
        audio = {}
        async for m in ws:
            if isinstance(m, bytes):
                audio[m[0]] = audio.get(m[0], 0) + len(m) - 3
                continue
            j = json.loads(m)
            if j["type"] == "done":
                rid = j["run_id"]
                break
            if j["type"] == "error":
                raise SystemExit(j["message"])
        await send_task
    run = http.get(f"/api/runs/{rid}").json()
    print("run", rid, run["status"], "audio bytes per engine:", audio)
    for e in run["engines"]:
        m = e["metrics"] or {}
        lat = m.get("latency") or {}
        p = lambda k: (lat.get(k) or {}).get("p50")  # noqa: E731
        f = lambda v: "   -" if v is None else f"{v:5.0f}"  # noqa: E731
        q = m.get("quality") or {}
        print(f"{e['label'][:40]:40s} {e['status']:5s} BLEU {q.get('bleu', 0):5.1f} chrF {q.get('chrf', 0):5.1f} "
              f"srcErr {((m.get('accuracy') or {}).get('error_rate') or 0) * 100:4.1f}% | "
              f"startTxt {f(p('start_text_ms'))} startAud {f(p('start_audio_ms'))} segTxt {f(p('segment_text_ms'))} "
              f"segAud {f(p('segment_audio_ms'))} AL {f(p('al_ms'))} LAAL {f(p('laal_ms'))} end {f(p('end_offset_ms'))} "
              f"conn {f(p('connect_ms'))} NE {m.get('normalized_erasure')}")
        if m.get("errors"):
            print("     errors:", m["errors"][:2])
        print("     src:", (m.get("source_text") or "")[:120])
        print("     tgt:", (m.get("translation") or "")[:160])


if __name__ == "__main__":
    asyncio.run(main())
