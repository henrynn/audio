import json
import struct
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.metrics.translation_score import average_lagging, bleu_tokenizer, mt_quality, normalized_erasure
from app.models import RtEvent
from app.translate.base import strip_wav_header

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


def test_average_lagging_wait_k_like():
    # source 4000 ms, 4 target tokens emitted at 1000/2000/3000/4000 ms consumed -> lag ~1000 ms each
    assert average_lagging([1000, 2000, 3000, 4000], 4000, 4) == pytest.approx(1000)
    # everything at the end: AL = d_1 (tau = 1)
    assert average_lagging([4000, 4000, 4000, 4000], 4000, 4) == pytest.approx(4000)
    # LAAL uses max(|Y|, |Y*|): a longer reference lowers the per-token oracle rate
    al = average_lagging([1000, 2000], 4000, 2)
    laal = average_lagging([1000, 2000], 4000, 2, ref_len=4)
    assert laal > al


def test_normalized_erasure_counts_rewrites():
    evs = [RtEvent(kind="tgt_partial", t_ms=1, text="the cat"),
           RtEvent(kind="tgt_partial", t_ms=2, text="the dog sat"),  # erases 'cat' (1)
           RtEvent(kind="tgt_final", t_ms=3, text="the dog sat down")]  # extends: 0
    assert normalized_erasure(evs, "en") == pytest.approx(1 / 4)


def test_mt_quality_tokenizers():
    assert bleu_tokenizer("zh-Hans") == "zh" and bleu_tokenizer("ja") == "char" and bleu_tokenizer("en") == "13a"
    q = mt_quality("The weather is nice today.", "The weather is nice today.", "en")
    assert q["bleu"] == pytest.approx(100) and q["chrf"] == pytest.approx(100)
    assert mt_quality("x", "", "en") == {}
    zh = mt_quality("今天天气很好", "今天天气不错", "zh-Hans")
    assert 0 < zh["bleu"] < 100


def test_strip_wav_header():
    import io

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\x01\x02" * 10)
    assert strip_wav_header(buf.getvalue()) == b"\x01\x02" * 10
    assert strip_wav_header(b"\x05\x06") == b"\x05\x06"


def _pcm(name: str) -> bytes:
    with wave.open(str(SAMPLES / name)) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1
        return w.readframes(w.getnframes())


def test_live_ws_translation_session_with_mocks():
    from app.main import app

    samples = {s["sample_id"]: s for s in TestClient(app).get("/api/samples").json()}
    zh = samples["tts_zh"]
    pcm = _pcm("tts_zh.wav")
    with TestClient(app) as c, c.websocket_connect("/api/live/ws") as ws:
        ws.send_text(json.dumps({
            "source": "file", "audio_id": zh["id"], "reference": zh["reference"],
            "reference_translation": zh["translations"]["en"], "source_language": "zh-CN", "target_language": "en",
            "engines": [{"engine_id": "mock.tr.e2e"}, {"engine_id": "mock.tr.cascade"}],
        }))
        ready = ws.receive_json()
        assert ready["type"] == "ready" and [e["key"] for e in ready["engines"]] == ["mock.tr.e2e", "mock.tr.cascade"]
        step = 640 * 25  # 0.5 s per message (test runs faster than real time)
        for i in range(0, len(pcm), step):
            ws.send_bytes(pcm[i:i + step])
        ws.send_text(json.dumps({"type": "end"}))
        kinds, audio_bytes, done = set(), {0: 0, 1: 0}, None
        while done is None:
            m = ws.receive()
            if m.get("bytes"):
                idx, _seg = struct.unpack("<BH", m["bytes"][:3])
                audio_bytes[idx] += len(m["bytes"]) - 3
            elif m.get("text"):
                j = json.loads(m["text"])
                if j["type"] == "event":
                    kinds.add(j["event"]["kind"])
                elif j["type"] == "done":
                    done = j["run_id"]
                elif j["type"] == "error":
                    raise AssertionError(j["message"])
        assert {"final", "tgt_final", "audio_start", "audio_end"} <= kinds
        assert audio_bytes[0] > 0 and audio_bytes[1] > 0
        run = c.get(f"/api/runs/{done}").json()
        assert run["mode"] == "translate" and run["status"] == "done"
        by = {e["key"]: e["metrics"] for e in run["engines"]}
        e2e, cas = by["mock.tr.e2e"], by["mock.tr.cascade"]
        assert e2e["quality"]["bleu"] == pytest.approx(100)  # mock replays the reference
        assert e2e["accuracy"]["error_rate"] == 0
        for k in ("start_text_ms", "start_audio_ms", "segment_text_ms", "segment_audio_ms", "al_ms", "laal_ms",
                  "end_offset_ms"):
            assert k in e2e["latency"], k
        # cascade mock is configured slower at every stage
        assert cas["latency"]["segment_audio_ms"]["p50"] > e2e["latency"]["segment_audio_ms"]["p50"]
        assert c.get(f"/api/runs/{done}/output/0.wav").status_code == 200
        assert "laal_ms" in c.get(f"/api/runs/{done}/export.csv").text
        r = c.post(f"/api/runs/{done}/rescore", json={"reference": zh["reference"], "reference_translation": "Totally different."})
        assert r.json()["engines"][0]["metrics"]["quality"]["bleu"] < 10
        c.delete(f"/api/runs/{done}")


def test_al_ignores_trailing_silence():
    from app.metrics.translation_score import score_translation
    from app.models import Attempt, EngineRun, NormalizationOptions, RealtimeOptions, RealtimeResult, RealtimeSession

    # 4 s of speech, mic left open until 30 s; two target words emitted at 2 s and 4.5 s of audio
    s = RealtimeSession(options=RealtimeOptions(chunk_ms=20), audio_ms=30000, vad_segments=[(0.0, 4000.0)], onset_ms=0.0)
    s.send_times = [(k + 1) * 20.0 for k in range(1500)]
    evs = [RtEvent(kind="tgt_final", t_ms=2000, text="hello", seg=0), RtEvent(kind="tgt_final", t_ms=4500, text="world", seg=1)]
    er = EngineRun(key="e", engine_id="e", label="e", params={},
                   attempts=[Attempt(index=0, status="done", rt=RealtimeResult(events=evs))])
    al = score_translation(er, s, "", "", "en", NormalizationOptions())["latency"]["al_ms"]["p50"]
    # |X| = 4000 (speech end), d = [2000, 4000 (capped)] -> tau=2: (2000 + (4000-2000))/2 = 2000
    assert al == pytest.approx(2000)


def test_continuous_stream_per_sentence_audio_latency():
    from app.metrics.translation_score import score_translation
    from app.models import Attempt, EngineRun, NormalizationOptions, RealtimeOptions, RealtimeResult, RealtimeSession

    # pauses end at 2000 / 6000 ms; finals at 3000 / 7500; one audio_start, chunks in two bursts
    s = RealtimeSession(options=RealtimeOptions(chunk_ms=20), audio_ms=9000,
                        vad_segments=[(0.0, 2000.0), (2500.0, 6000.0)], onset_ms=0.0)
    s.send_times = [(k + 1) * 20.0 for k in range(450)]
    evs = [RtEvent(kind="tgt_final", t_ms=3000, text="first sentence", seg=0),
           RtEvent(kind="audio_start", t_ms=3500, seg=0),
           RtEvent(kind="tgt_final", t_ms=7500, text="second one", seg=1),
           RtEvent(kind="audio_end", t_ms=9000, seg=0, audio_ms=3000)]
    rt = RealtimeResult(events=evs, request_summary={"audio_chunks": [[3500, 1000], [3600, 500], [7000, 1500]]})
    er = EngineRun(key="e", engine_id="e", label="e", params={}, attempts=[Attempt(index=0, status="done", rt=rt)])
    m = score_translation(er, s, "", "", "en", NormalizationOptions())
    assert m["audio_streaming"] == "continuous"
    rows = m["sentences"]
    assert [round(r["text_ms"]) for r in rows] == [1000, 1500]
    # sentence 2's audio burst (7000) arrives before its final text (7500): spoken from the partial
    assert [round(r["audio_ms"]) for r in rows] == [1500, 1000]


def test_audio_mapping_does_not_drift_on_audioless_fragments():
    from app.metrics.translation_score import score_translation
    from app.models import Attempt, EngineRun, NormalizationOptions, RealtimeOptions, RealtimeResult, RealtimeSession

    # 3 content sentences + a punctuation-only fragment that has no audio; bursts follow each sentence
    s = RealtimeSession(options=RealtimeOptions(chunk_ms=20), audio_ms=20000,
                        vad_segments=[(0.0, 3000.0), (3500.0, 8000.0), (8500.0, 13000.0)], onset_ms=0.0)
    s.send_times = [(k + 1) * 20.0 for k in range(1000)]
    evs = [RtEvent(kind="tgt_final", t_ms=4000, text="first", seg=0), RtEvent(kind="audio_start", t_ms=4500, seg=0),
           RtEvent(kind="tgt_final", t_ms=4100, text="?", seg=1),
           RtEvent(kind="tgt_final", t_ms=9000, text="second", seg=2),
           RtEvent(kind="tgt_final", t_ms=14000, text="third", seg=3)]
    chunks = [[4500, 6000], [9500, 1000], [14500, 1000]]  # first burst is long -> playback backlog
    rt = RealtimeResult(events=evs, request_summary={"audio_chunks": chunks})
    er = EngineRun(key="e", engine_id="e", label="e", params={}, attempts=[Attempt(index=0, status="done", rt=rt)])
    rows = score_translation(er, s, "", "", "en", NormalizationOptions())["sentences"]
    assert rows[1].get("punctuation")
    content = [r for r in rows if not r.get("punctuation")]
    assert [round(r["audio_ms"]) for r in content] == [1500, 1500, 1500]  # delivery: no drift
    # heard: sentence 2 waits for sentence 1's 6 s of audio (plays at 10500 instead of 9500)
    assert [round(r["heard_ms"]) for r in content] == [1500, 2500, 1500]


def test_catchup_policy_and_simulation():
    from app.metrics.translation_score import catchup_rate, simulate_playback

    assert catchup_rate(0.2) == 1.0 and catchup_rate(1.0) == pytest.approx(1.1) and catchup_rate(9) == pytest.approx(1.25)
    chunks = [[0, 4000], [1000, 2000]]  # second chunk arrives while 3 s of the first is still queued
    starts1, end1 = simulate_playback(chunks, catchup=False)
    startsc, endc = simulate_playback(chunks, catchup=True)
    assert starts1[1000] == 4000 and end1 == 6000
    # catch-up: backlog 3 s at arrival -> 1.25x, plays 2000/1.25 = 1600 ms
    assert startsc[1000] == 4000 and endc == pytest.approx(5600)
