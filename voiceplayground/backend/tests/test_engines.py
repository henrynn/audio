"""Adapter tests against a fake HTTP transport (no network)."""
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import EngineConfig, Resource
from app.engines import aoai_audio, fast_transcription
from app.engines.fast_transcription import FastLLM, FastMAI

SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "tts_en.wav"
SPEECH = Resource(id="s", kind="speech", endpoint="https://x.cognitiveservices.azure.com",
                  auth="key", key_env="TEST_SPEECH_KEY")
AOAI = Resource(id="a", kind="aoai", endpoint="https://y.openai.azure.com", auth="key",
                key_env="TEST_AOAI_KEY")


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("TEST_SPEECH_KEY", "k1")
    monkeypatch.setenv("TEST_AOAI_KEY", "k2")


def fake_client(monkeypatch, module, handler):
    monkeypatch.setattr(module, "shared_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _definition(req: httpx.Request) -> dict:
    body = req.content.decode("latin-1")
    start = body.index('name="definition"')
    chunk = body[start:].split("\r\n\r\n", 1)[1].split("\r\n--", 1)[0]
    return json.loads(chunk)


FAST_RESPONSE = {
    "durationMilliseconds": 11265,
    "combinedPhrases": [{"text": "Welcome to the speech playground."}],
    "phrases": [{
        "offsetMilliseconds": 100, "durationMilliseconds": 2000, "locale": "en-US", "speaker": 1,
        "text": "Welcome to the speech playground.",
        "words": [{"text": "Welcome", "offsetMilliseconds": 100, "durationMilliseconds": 400}],
    }],
}


@pytest.mark.parametrize("override", [{}, {"model": "MAI-Transcribe-1.5"}])
async def test_fast_mai_request_and_parse(monkeypatch, override):
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["key"] = req.headers.get("Ocp-Apim-Subscription-Key")
        seen["def"] = _definition(req)
        return httpx.Response(200, json=FAST_RESPONSE)

    fake_client(monkeypatch, fast_transcription, handler)
    cfg = EngineConfig(id="m", type="fast_mai", resource="s")
    eng = FastMAI(cfg, SPEECH)
    res = await eng.transcribe(SAMPLE, {**eng.defaults(), **override, "transcribe_style": "clean", "locale": "en"})
    assert seen["url"].endswith("/speechtotext/transcriptions:transcribe?api-version=2025-10-15")
    assert seen["key"] == "k1"
    assert seen["def"]["enhancedMode"] == {
        "enabled": True, "model": "MAI-Transcribe-2.5",
        "modelOptions": {"transcribeStyle": "clean", "timestamps": "word"},
    }
    assert seen["def"]["locales"] == ["en"]
    assert seen["def"]["profanityFilterMode"] == "None"
    assert res.text == "Welcome to the speech playground."
    assert res.words[0].end_ms == 500 and res.detected_locales == ["en-US"] and res.speakers == 1
    t = res.timings
    assert t.upload_ms is not None and t.ttfb_ms is not None and t.e2e_ms >= t.ttfb_ms


async def test_fast_llm_prompt_and_error(monkeypatch):
    def handler(req):
        d = _definition(req)
        assert d["enhancedMode"] == {"enabled": True, "task": "transcribe", "prompt": ["lexical"]}
        return httpx.Response(400, json={"error": {"message": "bad audio"}})

    fake_client(monkeypatch, fast_transcription, handler)
    eng = FastLLM(EngineConfig(id="l", type="fast_llm", resource="s"), SPEECH)
    with pytest.raises(Exception, match="HTTP 400: bad audio"):
        await eng.transcribe(SAMPLE, {**eng.defaults(), "prompt": "lexical"})


async def test_aoai_stream_first_token(monkeypatch):
    sse = (
        b'data: {"type":"transcript.text.delta","delta":"Hello"}\n\n'
        b'data: {"type":"transcript.text.delta","delta":" world"}\n\n'
        b'data: {"type":"transcript.text.done","text":"Hello world"}\n\n'
    )

    def handler(req):
        assert str(req.url) == "https://y.openai.azure.com/openai/v1/audio/transcriptions"
        assert req.headers["api-key"] == "k2"
        body = req.content.decode("latin-1")
        assert 'name="model"\r\n\r\ngpt-4o-transcribe' in body
        assert 'name="stream"\r\n\r\ntrue' in body
        return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})

    fake_client(monkeypatch, aoai_audio, handler)
    cfg = EngineConfig(id="g", type="aoai_audio", resource="a", deployment="gpt-4o-transcribe")
    eng = aoai_audio.AoaiAudio(cfg, AOAI)
    res = await eng.transcribe(SAMPLE, {**eng.defaults(), "stream": True})
    assert res.text == "Hello world"
    assert res.timings.first_token_ms is not None


async def test_aoai_verbose_json(monkeypatch):
    def handler(req):
        assert 'timestamp_granularities[]' in req.content.decode("latin-1")
        return httpx.Response(200, json={
            "text": "hi there", "language": "english", "duration": 1.5,
            "words": [{"word": "hi", "start": 0.1, "end": 0.3}],
        })

    fake_client(monkeypatch, aoai_audio, handler)
    cfg = EngineConfig(id="w", type="aoai_audio", resource="a", deployment="whisper",
                       params={"model_family": "whisper"})
    eng = aoai_audio.AoaiAudio(cfg, AOAI)
    assert [p.name for p in eng.param_schema(cfg)] == ["language", "prompt", "response_format"]
    res = await eng.transcribe(SAMPLE, {"response_format": "verbose_json"})
    assert res.words[0].start_ms == 100 and res.service_duration_ms == 1500


def test_api_batch_run_with_mock_engines():
    from app.main import app

    with TestClient(app) as c:
        samples = c.get("/api/samples").json()
        s = next(x for x in samples if x["sample_id"] == "tts_zh")
        assert s["id"] == "sample:tts_zh"
        assert c.get(f"/api/audio/{s['id']}").status_code == 200
        engines = c.get("/api/engines").json()
        assert {"mock.good", "mock.fast"} <= {e["id"] for e in engines}
        r = c.post("/api/batch/runs", json={
            "audio_id": s["id"],
            "reference": s["reference"], "repeats": 2,
            "engines": [{"engine_id": "mock.good"}, {"engine_id": "mock.fast"},
                        {"engine_id": "mock.fast", "alias": "no errors", "params": {"error_pct": 0}}],
        })
        assert r.status_code == 200, r.text
        run_id = r.json()["id"]
        for _ in range(100):
            run = c.get(f"/api/runs/{run_id}").json()
            if run["status"] in ("done", "error"):
                break
            time.sleep(0.1)
        assert run["status"] == "done"
        by_key = {e["key"]: e for e in run["engines"]}
        assert by_key["no errors"]["metrics"]["accuracy"]["error_rate"] == 0
        assert by_key["no errors"]["metrics"]["accuracy"]["metric"] == "CER"
        assert by_key["mock.fast"]["metrics"]["latency"]["e2e_ms"]["n"] == 2
        assert by_key["mock.fast"]["metrics"]["rtf"]["p50"] > 0
        # rescore with filler removal changes nothing for 'no errors' but must succeed
        r2 = c.post(f"/api/runs/{run_id}/rescore",
                    json={"reference": s["reference"], "normalization": {"remove_fillers": True}})
        assert r2.status_code == 200
        csv_text = c.get(f"/api/runs/{run_id}/export.csv").text
        assert "no errors" in csv_text
        assert c.delete(f"/api/runs/{run_id}").status_code == 200
