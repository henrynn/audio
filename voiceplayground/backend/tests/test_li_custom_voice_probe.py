import io
import runpy
import wave
from pathlib import Path

import pytest

probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / "probe_li_custom_voice.py"))
pcm_audio = probe["pcm_audio"]


def wav_bytes(pcm: bytes, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def test_synthesized_audio_handles_riff_chunks_and_raw_continuations():
    first, continuation, second = b"\x01\x02" * 20, b"\x03\x04" * 10, b"\x05\x06" * 15
    header = bytearray(wav_bytes(first))
    # Streaming WAV headers can declare a length larger than the current chunk.
    header[40:44] = (0x7FFFFFFE).to_bytes(4, "little")
    assert pcm_audio([bytes(header), continuation, wav_bytes(second)]) == first + continuation + second


def test_synthesized_audio_rejects_wrong_format():
    with pytest.raises(ValueError, match="Unexpected synthesized WAV format"):
        pcm_audio([wav_bytes(b"\x01\x02" * 20, rate=24000)])


def test_synthesized_audio_rejects_incomplete_samples():
    with pytest.raises(ValueError, match="Incomplete PCM16 sample"):
        pcm_audio([b"\x01"])
