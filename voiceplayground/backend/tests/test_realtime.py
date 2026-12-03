import asyncio
import base64
import json
import time

import numpy as np
import pytest
import websockets
from fastapi.testclient import TestClient

from app.config import EngineConfig, Resource
from app.metrics.realtime_score import count_revisions, score_realtime, wall_time
from app.models import (Attempt, EngineRun, NormalizationOptions, RealtimeOptions, RealtimeResult,
                        RealtimeSession, RtEvent)
from app.realtime.base import RealtimeEngine, SessionContext
from app.realtime.pcm import StreamingVad, commit_schedule, energy_vad, resample
from app.realtime.realtime_ws import RealtimeWsEngine


# ------------------------------------------------------------------ pcm / vad
def test_vad_finds_tone_bursts():
    sr = 16000
    t = np.arange(sr) / sr
    tone = 0.3 * np.sin(2 * np.pi * 300 * t)
    x = np.concatenate([np.zeros(sr // 2), tone, np.zeros(sr), tone, np.zeros(sr // 2)]).astype(np.float32)
    segs = energy_vad(x, sr)
    assert len(segs) == 2
    assert segs[0][0] == pytest.approx(500, abs=80) and segs[0][1] == pytest.approx(1500, abs=80)
    assert segs[1][0] == pytest.approx(2500, abs=80)


def test_commit_schedule_modes():
    segs = [(100.0, 1000.0), (1500.0, 3000.0)]
    vad = commit_schedule(segs, 3500, "vad", delay_ms=300)
    assert [(c.at_ms, c.speech_end_ms) for c in vad] == [(1300, 1000), (3300, 3000)]
    end = commit_schedule(segs, 3500, "end")
    assert [(c.at_ms, c.speech_end_ms) for c in end] == [(3500, 3000)]
    iv = commit_schedule(segs, 3500, "interval", interval_ms=1000)
    assert [c.at_ms for c in iv] == [1000, 2000, 3000, 3500]
    # near-duplicate commits merge
    close = commit_schedule([(0.0, 1000.0), (1050.0, 1100.0)], 1200, "vad", delay_ms=50)
    assert len(close) == 1


def test_resample_length():
    assert len(resample(np.zeros(16000, np.float32), 16000, 24000)) == 24000


@pytest.mark.parametrize("mode", ["vad", "interval", "end"])
def test_microphone_ws_fanout_pause_commits_and_saved_recording(monkeypatch, tmp_path, mode):
    import wave

    from app import settings
    from app.engines.registry import get_registry
    from app.main import app

    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "AUDIO_DIR", tmp_path)
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "runs.db")
    opened = []

    class ProbeEngine(RealtimeEngine):
        needs_commit = True

        def __init__(self, rate):
            super().__init__(EngineConfig(id="probe", type="probe"), None)
            self.sample_rate = rate
            self.audio = bytearray()
            self.commits = []
            self.closed = False

        async def open(self, ctx, params):
            self.ctx = ctx
            ctx.emit("connected")

        async def push(self, pcm, audio_end_ms):
            self.audio.extend(pcm)
            self.end = audio_end_ms
            if len(self.audio) == len(pcm):
                self.ctx.emit("partial", "hello")

        async def commit(self, speech_end_ms):
            self.commits.append((len(self.audio), speech_end_ms))
            self.ctx.emit("final", "hello", seg_start_ms=0, seg_end_ms=speech_end_ms)

        async def finish(self, timeout_s):
            pass

        async def close(self):
            self.closed = True

    def new_instance(engine_id):
        engine = ProbeEngine(16000 if engine_id == "mock.rt.fast" else 24000)
        opened.append(engine)
        return engine

    monkeypatch.setattr(get_registry(), "new_instance", new_instance)
    client = TestClient(app)
    tone = (np.sin(np.arange(16000) * 2 * np.pi * 300 / 16000) * 12000).astype("<i2").tobytes()
    pcm = b"\0" * 6400 + tone + b"\0" * 25600  # 200 ms silence, 1 s speech, 800 ms silence
    with client.websocket_connect("/api/live/ws") as ws:
        ws.send_json({
            "mode": "realtime", "source": "mic", "reference": "HELLO",
            "engines": [{"engine_id": "mock.rt.fast"}, {"engine_id": "mock.rt.refined"}],
            "normalization": {"lowercase": True},
            "options": {"commit_mode": mode, "interval_ms": 500, "commit_delay_ms": 300},
        })
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["run"]["mode"] == "realtime"
        assert ready["run"]["translation"] is None
        rid = ready["run"]["id"]

        def until(predicate):
            while True:
                message = ws.receive_json()
                assert message["type"] != "error", message
                if predicate(message):
                    return message

        ws.send_json({"type": "pause"})
        until(lambda m: m["type"] == "progress" and m["session"]["paused"])
        ws.send_bytes(b"\0" * 6400)  # paused input must not advance any engine
        ws.send_json({"type": "resume"})
        until(lambda m: m["type"] == "progress" and not m["session"]["paused"])
        for offset in range(0, len(pcm), 640):
            ws.send_bytes(pcm[offset:offset + 640])
        until(lambda m: m["type"] == "progress" and m["session"]["sent_audio_ms"] == 2000)
        if mode == "vad":
            assert opened[0].commits and opened[0].commits[0][1] == pytest.approx(1260)
        elif mode == "interval":
            assert len(opened[0].commits) == 4
        else:
            assert not opened[0].commits
        snap = client.get(f"/api/runs/{rid}/snapshot").json()
        assert snap["realtime"]["audio_ms"] == 2000
        ws.send_json({"type": "end"})
        until(lambda m: m["type"] == "done")

    run = client.get(f"/api/runs/{rid}").json()
    assert run["status"] == "done"
    assert run["realtime"]["source"] == "mic"
    assert len(run["realtime"]["chunk_ends"]) == 100
    assert run["realtime"]["pauses"][0][1] is not None
    assert opened[0].commits[-1][1] == opened[1].commits[-1][1]
    assert all(engine.closed for engine in opened)
    assert len(opened[0].audio) == len(pcm)
    assert len(opened[1].audio) == len(pcm) * 3 // 2
    assert run["engines"][0]["metrics"]["text"]
    with wave.open(str(tmp_path / f"mic-{rid}.wav")) as recording:
        assert recording.getframerate() == 16000
        assert recording.readframes(recording.getnframes()) == pcm
    assert client.get(f"/api/audio/{run['audio']['id']}").status_code == 200


def test_microphone_vad_handles_fragmented_frames_and_trailing_speech():
    tone = (np.sin(np.arange(8000) * 2 * np.pi * 300 / 16000) * 12000).astype("<i2").tobytes()
    vad = StreamingVad()
    for offset in range(0, len(tone), 74):
        vad.push(tone[offset:offset + 74])
    assert vad.snapshot(500) == [(0.0, 500)]
    assert not vad.segments
    vad.push(b"\0" * 16000)
    assert vad.snapshot(1000) == [(0.0, 560)]


# ------------------------------------------------------------------ scoring
def _session(**kw):
    s = RealtimeSession(options=RealtimeOptions(chunk_ms=20), audio_ms=3000,
                        vad_segments=[(200.0, 1400.0), (1800.0, 2800.0)], onset_ms=200.0)
    s.send_times = [(k + 1) * 20.0 + 2 for k in range(150)]  # 2 ms behind schedule
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_wall_time_maps_audio_to_send_time():
    s = _session()
    assert wall_time(s, 200) == 202.0  # chunk 9 ends at 200ms, sent at 202
    assert wall_time(s, 201) == 222.0  # needs chunk 10
    assert wall_time(s, 10_000) == s.send_times[-1]


def test_score_realtime_latencies_and_revisions():
    evs = [
        RtEvent(kind="connected", t_ms=-50),
        RtEvent(kind="partial", t_ms=602, text="hello"),
        RtEvent(kind="partial", t_ms=802, text="hello wor"),
        RtEvent(kind="partial", t_ms=902, text="hello word"),   # extends -> not a revision
        RtEvent(kind="partial", t_ms=1002, text="hello world"),  # rewrites 'word' -> revision
        RtEvent(kind="final", t_ms=1902, text="Hello world.", seg_end_ms=1400),
        RtEvent(kind="partial", t_ms=2302, text="again"),
        RtEvent(kind="final", t_ms=3502, text="Again.", seg_end_ms=2800),
    ]
    er = EngineRun(key="e", engine_id="e", label="e", params={},
                   attempts=[Attempt(index=0, status="done", rt=RealtimeResult(
                       events=evs, request_summary={"connect_ms": 80}))])
    m = score_realtime(er, _session(), "hello world again", NormalizationOptions())
    lat = m["latency"]
    assert lat["ttft_ms"]["p50"] == pytest.approx(602 - 202)
    assert lat["final_ms"]["n"] == 2
    assert lat["final_ms"]["min"] == pytest.approx(1902 - 1402)
    assert lat["final_ms"]["max"] == pytest.approx(3502 - 2802)
    assert lat["e2e_ms"]["p50"] == pytest.approx(3502 - 2802)  # from end of last VAD speech (2800)
    assert lat["connect_ms"]["p50"] == 80
    assert m["partials"] == 5 and m["revisions"] == 1
    assert m["accuracy"]["error_rate"] == 0
    assert m["text"] == "Hello world. Again."


def test_count_revisions_resets_after_final():
    evs = [RtEvent(kind="partial", t_ms=1, text="abc"), RtEvent(kind="final", t_ms=2, text="abc"),
           RtEvent(kind="partial", t_ms=3, text="xyz")]
    assert count_revisions(evs) == 0


# ------------------------------------------------------------------ MAI realtime protocol (fake server)
async def test_realtime_ws_mai_dialect(monkeypatch):
    monkeypatch.setenv("TEST_FOUNDRY_KEY", "k")
    seen = {"appended": 0, "path": None, "key": None}

    async def handler(ws):
        seen["path"] = ws.request.path
        seen["key"] = ws.request.headers.get("api-key")
        await ws.send(json.dumps({"type": "session.created", "session": {"id": "s1"}}))
        n_commit = 0
        async for raw in ws:
            ev = json.loads(raw)
            if ev["type"] == "session.update":
                seen["update"] = ev["session"]
                await ws.send(json.dumps({"type": "session.updated", "session": ev["session"]}))
            elif ev["type"] == "input_audio_buffer.append":
                seen["appended"] += len(base64.b64decode(ev["audio"]))
                if seen["appended"] == 640:  # after 20ms: provisional text
                    await ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.intermediate",
                                              "intermediate": "hel"}))
            elif ev["type"] == "input_audio_buffer.commit":
                n_commit += 1
                word = "hello" if n_commit == 1 else " world"
                await ws.send(json.dumps({"type": "input_audio_buffer.committed"}))
                await ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.delta", "delta": word}))
                await ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.completed",
                                          "transcript": word}))

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        res = Resource(id="f", kind="foundry", endpoint=f"http://127.0.0.1:{port}", key_env="TEST_FOUNDRY_KEY")
        eng = RealtimeWsEngine(EngineConfig(id="m", type="realtime_ws", mode="realtime", resource="f",
                                            deployment="mai-dep", params={"dialect": "mai"}), res)
        assert eng.sample_rate == 16000 and eng.problems() == []
        result = RealtimeResult()
        ctx = SessionContext(asyncio.get_running_loop(), result, [], "", 1000)
        await eng.open(ctx, eng.defaults())
        ctx.t0 = time.perf_counter()
        await eng.push(b"\0" * 640, 20)
        await eng.commit(15.0)
        await eng.push(b"\0" * 640, 40)
        await eng.commit(35.0)
        await eng.commit(40.0)  # nothing new since last commit -> ignored
        await eng.finish(5)
        await eng.close()

    assert seen["path"] == "/mai/v1/realtime?intent=transcription" and seen["key"] == "k"
    assert seen["update"]["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 16000}
    assert seen["update"]["audio"]["input"]["transcription"] == {"model": "mai-dep"}
    finals = [e for e in result.events if e.kind == "final"]
    assert [(f.text, f.seg_end_ms) for f in finals] == [("hello", 15.0), (" world", 35.0)]
    assert any(e.kind == "partial" and e.text == "hel" for e in result.events)


# ------------------------------------------------------------------ end-to-end with mock engines
def test_api_realtime_run_with_mock_engines():
    from app.main import app

    with TestClient(app) as c:
        engines = c.get("/api/engines?mode=realtime").json()
        assert {"mock.rt.fast", "mock.rt.refined"} <= {e["id"] for e in engines}
        ref = next(s for s in c.get("/api/samples").json() if s["sample_id"] == "tts_en")["reference"]
        r = c.post("/api/realtime/runs", json={
            "audio_id": "sample:tts_en", "reference": ref,
            "engines": [{"engine_id": "mock.rt.fast"}, {"engine_id": "mock.rt.refined"},
                        {"engine_id": "mock.rt.fast", "alias": "perfect", "params": {"error_pct": 0}}],
            "options": {"speed": 8, "chunk_ms": 40},
        })
        assert r.status_code == 200, r.text
        rid = r.json()["id"]
        kinds, session_seen = set(), False
        with c.stream("GET", f"/api/runs/{rid}/events") as s:
            for line in s.iter_lines():
                if not line.startswith("data: "):
                    continue
                m = json.loads(line[6:])
                if m["type"] == "session":
                    session_seen = True
                    assert m["vad_segments"]
                elif m["type"] == "event":
                    kinds.add(m["event"]["kind"])
                elif m["type"] == "end":
                    break
        assert session_seen and {"connected", "partial", "final", "closed"} <= kinds
        run = c.get(f"/api/runs/{rid}").json()
        assert run["status"] == "done"
        by = {e["key"]: e for e in run["engines"]}
        assert by["perfect"]["metrics"]["accuracy"]["error_rate"] == 0
        fast = by["mock.rt.fast"]["metrics"]["latency"]
        refined = by["mock.rt.refined"]["metrics"]["latency"]
        assert fast["final_ms"]["p50"] < refined["final_ms"]["p50"]  # 500 vs 1400 ms configured lag
        assert fast["ttft_ms"]["p50"] > 0
        assert c.post(f"/api/runs/{rid}/rescore", json={"reference": ref}).status_code == 200
        assert "ttft_ms" in c.get(f"/api/runs/{rid}/export.csv").text
        c.delete(f"/api/runs/{rid}")


def test_api_realtime_rejects_non_wav(tmp_path):
    from app.main import app

    with TestClient(app) as c:
        up = c.post("/api/audio", files={"file": ("x.mp3", b"ID3notreallyanmp3", "audio/mpeg")}).json()
        r = c.post("/api/realtime/runs", json={"audio_id": up["id"], "engines": [{"engine_id": "mock.rt.fast"}]})
        assert r.status_code == 400 and "WAV" in r.json()["detail"]


def _wait_progress(c, rid, pred, timeout=15):
    t = time.time()
    while time.time() - t < timeout:
        run = c.get(f"/api/runs/{rid}").json()
        if pred(run):
            return run
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def test_pause_resume_excludes_pause_from_latency():
    from app.main import app

    with TestClient(app) as c:
        ref = next(s for s in c.get("/api/samples").json() if s["sample_id"] == "tts_en")["reference"]
        rid = c.post("/api/realtime/runs", json={
            "audio_id": "sample:tts_en", "reference": ref,
            "engines": [{"engine_id": "mock.rt.fast", "params": {"error_pct": 0}}],
            "options": {"speed": 4},
        }).json()["id"]
        _wait_progress(c, rid, lambda r: (r["realtime"] or {}).get("sent_audio_ms", 0) > 1500)
        assert c.post(f"/api/runs/{rid}/control", json={"action": "pause"}).status_code == 200
        r1 = _wait_progress(c, rid, lambda r: r["realtime"]["paused"])
        time.sleep(1.5)
        r2 = c.get(f"/api/runs/{rid}").json()
        assert r2["realtime"]["sent_audio_ms"] == r1["realtime"]["sent_audio_ms"]  # nothing sent while paused
        assert c.post(f"/api/runs/{rid}/control", json={"action": "resume"}).status_code == 200
        run = _wait_progress(c, rid, lambda r: r["status"] in ("done", "error"), timeout=30)
        assert run["status"] == "done"
        s = run["realtime"]
        assert len(s["pauses"]) == 1 and s["pauses"][0][1] - s["pauses"][0][0] >= 1400
        m = run["engines"][0]["metrics"]
        assert m["accuracy"]["error_rate"] == 0 and not m.get("truncated")
        # configured final lag is 500 ms; a leaked 1.5 s pause would push some finals far above it
        assert m["latency"]["final_ms"]["max"] < 1000
        assert c.post(f"/api/runs/{rid}/control", json={"action": "pause"}).status_code == 409


def test_stop_early_finalizes_partial_audio():
    from app.main import app

    with TestClient(app) as c:
        ref = next(s for s in c.get("/api/samples").json() if s["sample_id"] == "tts_en")["reference"]
        rid = c.post("/api/realtime/runs", json={
            "audio_id": "sample:tts_en", "reference": ref,
            "engines": [{"engine_id": "mock.rt.fast", "params": {"error_pct": 0}}],
            "options": {"speed": 4},
        }).json()["id"]
        _wait_progress(c, rid, lambda r: (r["realtime"] or {}).get("sent_audio_ms", 0) > 3000)
        assert c.post(f"/api/runs/{rid}/control", json={"action": "stop"}).status_code == 200
        run = _wait_progress(c, rid, lambda r: r["status"] in ("done", "error"), timeout=30)
        s = run["realtime"]
        assert s["stopped_at_ms"] is not None and 3000 <= s["stopped_at_ms"] < s["audio_ms"] - 2000
        m = run["engines"][0]["metrics"]
        assert m["truncated"] is True
        assert 0 < len(m["text"].split()) < len(ref.split())  # only what was heard
        assert m["latency"]["e2e_ms"]["p50"] < 1500


def test_latency_excludes_pause_between_speech_end_and_final():
    s = _session(pauses=[[1500.0, 6500.0]])  # paused 5 s right after speech ended at ~1400
    evs = [RtEvent(kind="partial", t_ms=602, text="hello"),
           RtEvent(kind="final", t_ms=6900, text="hello", seg_end_ms=1400)]  # final arrives after resume
    er = EngineRun(key="e", engine_id="e", label="e", params={},
                   attempts=[Attempt(index=0, status="done", rt=RealtimeResult(events=evs))])
    lat = score_realtime(er, s, "", NormalizationOptions())["latency"]
    assert lat["final_ms"]["p50"] == pytest.approx(6900 - 1402 - 5000)
    assert lat["ttft_ms"]["p50"] == pytest.approx(602 - 202)  # no pause in between -> unchanged


def test_snapshot_while_paused_scores_heard_prefix():
    from app.main import app

    with TestClient(app) as c:
        ref = next(s for s in c.get("/api/samples").json() if s["sample_id"] == "tts_en")["reference"]
        rid = c.post("/api/realtime/runs", json={
            "audio_id": "sample:tts_en", "reference": ref,
            "engines": [{"engine_id": "mock.rt.fast", "params": {"error_pct": 0, "revise": False}}],
            "options": {"speed": 4},
        }).json()["id"]
        _wait_progress(c, rid, lambda r: (r["realtime"] or {}).get("sent_audio_ms", 0) > 7000)
        c.post(f"/api/runs/{rid}/control", json={"action": "pause"})
        _wait_progress(c, rid, lambda r: r["realtime"]["paused"])
        time.sleep(1.0)  # let in-flight partials/finals land
        snap = c.get(f"/api/runs/{rid}/snapshot").json()
        m = snap["engines"][0]["metrics"]
        acc = m["accuracy"]
        assert acc["prefix"] is True and acc["error_rate"] == 0  # heard part is perfect
        assert 0 < acc["ref_tokens"] < acc["ref_tokens_total"]
        assert m["latency"]["ttft_ms"]["p50"] > 0 and m["latency"]["final_ms"]["n"] >= 1
        live = c.get(f"/api/runs/{rid}").json()["engines"][0]
        assert live["metrics"] is None  # snapshot didn't touch the live run
        c.post(f"/api/runs/{rid}/control", json={"action": "stop"})
        run = _wait_progress(c, rid, lambda r: r["status"] in ("done", "error"), timeout=30)
        assert run["engines"][0]["metrics"]["accuracy"]["error_rate"] == 0  # stopped: prefix scoring
