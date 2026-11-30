"""Drive a comparison through the running playground API and print a summary table.

  uv run --project backend python scripts/run_compare.py realtime sample:tts_en rt.speech.std rt.gpt.whisper ...
  uv run --project backend python scripts/run_compare.py batch sample:tts_zh bt.fast.default

Engine args may carry params: rt.gpt.whisper:delay=low  rt.speech.std:locale=zh-CN
"""
import json
import sys
import time

import httpx

from _client import client


def parse_engine(arg: str) -> dict:
    eid, _, rest = arg.partition(":")
    params = dict(kv.split("=", 1) for kv in rest.split(",") if kv) if rest else {}
    return {"engine_id": eid, "params": params, "alias": rest or None}


def main() -> None:
    mode, audio_id, *engines = sys.argv[1:]
    c = client()
    ref = next((s["reference"] for s in c.get("/api/samples").json() if s["id"] == audio_id), "")
    body = {"audio_id": audio_id, "reference": ref, "engines": [parse_engine(e) for e in engines]}
    r = c.post(f"/api/{mode}/runs", json=body)
    r.raise_for_status()
    rid = r.json()["id"]
    while True:
        run = c.get(f"/api/runs/{rid}").json()
        if run["status"] in ("done", "error"):
            break
        time.sleep(1)
    print(f"run {rid}  status={run['status']}")
    for e in run["engines"]:
        m = e["metrics"] or {}
        a = m.get("accuracy") or {}
        lat = m.get("latency") or {}
        p = lambda k, q="p50": (lat.get(k) or {}).get(q)  # noqa: E731
        f = lambda v: "-" if v is None else f"{v:7.0f}"  # noqa: E731
        err = a.get("error_rate")
        cols = [f"{e['label'][:42]:42s}", f"{e['status']:5s}", f"{a.get('metric', '-')} {'-' if err is None else f'{err * 100:5.1f}%'}"]
        if mode == "realtime":
            cols += [f"ttft {f(p('ttft_ms'))}", f"final50 {f(p('final_ms'))}", f"final90 {f(p('final_ms', 'p90'))}",
                     f"e2e {f(p('e2e_ms'))}", f"conn {f(p('connect_ms'))}", f"part {m.get('partials')}/{m.get('revisions')}"]
        else:
            cols += [f"e2e {f(p('e2e_ms'))}", f"upload {f(p('upload_ms'))}", f"rtf {(m.get('rtf') or {}).get('p50')}"]
        print("  ".join(cols))
        errs = [x["error"] for x in e["attempts"] if x.get("error")] + (m.get("errors") or [])
        if errs:
            print("      error:", errs[0][:300])
        if m.get("text"):
            print("      text :", m["text"][:200])


if __name__ == "__main__":
    main()
