"""PCM helpers for realtime streaming: WAV decode, resampling, energy VAD, commit schedule.

Kept dependency-light (stdlib + numpy). The browser converts non-WAV uploads to
16 kHz mono PCM16 WAV before upload, so the backend only has to read WAV.
"""
from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class AudioFormatError(ValueError):
    pass


def load_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    """Returns float32 mono samples in [-1, 1] and the sample rate."""
    try:
        with wave.open(str(path), "rb") as w:
            sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
            raw = w.readframes(n)
    except (wave.Error, EOFError) as e:
        raise AudioFormatError(
            f"realtime streaming needs PCM WAV ({e}); the UI converts uploads automatically"
        ) from e
    if sw == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sw == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sw == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        v = np.where(v >= 1 << 23, v - (1 << 24), v)
        x = v.astype(np.float32) / float(1 << 23)
    elif sw == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / float(1 << 31)
    else:
        raise AudioFormatError(f"unsupported sample width {sw}")
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """Band-limited FFT resampling of the whole signal (fine for files up to ~1 h)."""
    if sr_in == sr_out or len(x) == 0:
        return x.astype(np.float32, copy=False)
    n_out = int(round(len(x) * sr_out / sr_in))
    spec = np.fft.rfft(x)
    n_bins = n_out // 2 + 1
    if n_bins <= len(spec):
        spec = spec[:n_bins]
    else:
        spec = np.concatenate([spec, np.zeros(n_bins - len(spec), dtype=spec.dtype)])
    y = np.fft.irfft(spec, n_out) * (n_out / len(x))
    return y.astype(np.float32)


def to_pcm16(x: np.ndarray) -> bytes:
    return (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


@dataclass
class VadConfig:
    frame_ms: int = 20
    min_speech_ms: int = 150  # drop blips shorter than this
    min_silence_ms: int = 350  # gaps shorter than this don't split an utterance
    pad_ms: int = 60  # extend each segment edge
    margin_db: float = 12.0  # threshold above estimated noise floor
    floor_db: float = -55.0  # absolute minimum threshold


def energy_vad(x: np.ndarray, sr: int, cfg: VadConfig | None = None) -> list[tuple[float, float]]:
    """Simple energy VAD -> speech segments [(start_ms, end_ms)].

    Threshold = max(noise floor (10th percentile frame energy) + margin, floor_db).
    Approximate by design; it only needs to be identical for every engine.
    """
    cfg = cfg or VadConfig()
    hop = max(1, int(sr * cfg.frame_ms / 1000))
    n = len(x) // hop
    if n == 0:
        return []
    frames = x[: n * hop].reshape(n, hop)
    db = 10 * np.log10(np.mean(frames**2, axis=1) + 1e-12)
    thr = max(float(np.percentile(db, 10)) + cfg.margin_db, cfg.floor_db)
    speech = db > thr
    segs: list[list[int]] = []
    for i, s in enumerate(speech):
        if not s:
            continue
        if segs and (i - segs[-1][1]) * cfg.frame_ms <= cfg.min_silence_ms:
            segs[-1][1] = i + 1
        else:
            segs.append([i, i + 1])
    total_ms = len(x) / sr * 1000
    out = []
    for a, b in segs:
        if (b - a) * cfg.frame_ms < cfg.min_speech_ms:
            continue
        out.append((max(0.0, a * cfg.frame_ms - cfg.pad_ms), min(total_ms, b * cfg.frame_ms + cfg.pad_ms)))
    return out


@dataclass
class Commit:
    at_ms: float  # audio position at which the commit is sent
    speech_end_ms: float  # end of the speech this commit finalizes (latency reference)


class StreamingVad:
    """Causal energy VAD for mic commits; fixed threshold, unlike file-wide noise estimation."""

    def __init__(self) -> None:
        self.cfg = VadConfig()
        self.pending = b""
        self.frames = 0
        self.start: float | None = None
        self.end = 0.0
        self.segments: list[tuple[float, float]] = []

    def push(self, pcm: bytes) -> None:
        self.pending += pcm
        size = 16000 * self.cfg.frame_ms // 1000 * 2
        while len(self.pending) >= size:
            frame, self.pending = self.pending[:size], self.pending[size:]
            x = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32768.0
            now = self.frames * self.cfg.frame_ms
            self.frames += 1
            db = 10 * np.log10(float(np.mean(x ** 2)) + 1e-12)
            if db > self.cfg.floor_db + self.cfg.margin_db:
                if self.start is None:
                    self.start = now
                self.end = now + self.cfg.frame_ms
            elif self.start is not None and now + self.cfg.frame_ms - self.end > self.cfg.min_silence_ms:
                if self.end - self.start >= self.cfg.min_speech_ms:
                    self.segments.append((max(0.0, self.start - self.cfg.pad_ms),
                                          self.end + self.cfg.pad_ms))
                self.start = None

    def snapshot(self, audio_ms: float) -> list[tuple[float, float]]:
        segments = list(self.segments)
        if self.start is not None and self.end - self.start >= self.cfg.min_speech_ms:
            segments.append((max(0.0, self.start - self.cfg.pad_ms), min(audio_ms, self.end + self.cfg.pad_ms)))
        return segments


def commit_schedule(
    segments: list[tuple[float, float]],
    audio_ms: float,
    mode: str = "vad",
    delay_ms: float = 300,
    interval_ms: float = 3000,
    min_gap_ms: float = 200,
) -> list[Commit]:
    """When to send ``input_audio_buffer.commit`` to engines without server-side VAD.

    vad: after each speech segment ends (+delay); interval: fixed cadence; end: only at the end.
    interval/end modes always commit at the end of the audio. Commits closer than ``min_gap_ms``
    are merged (services reject near-empty buffers).
    """
    commits: list[Commit] = []
    if mode == "vad":
        for _, end in segments:
            commits.append(Commit(min(audio_ms, end + delay_ms), end))
    elif mode == "interval":
        t = interval_ms
        while t < audio_ms:
            commits.append(Commit(t, t))
            t += interval_ms
    last_speech = segments[-1][1] if segments else audio_ms
    # In VAD mode the last segment is already committed; trailing silence needs no commit.
    if not commits or (mode != "vad" and commits[-1].at_ms < audio_ms - 1):
        commits.append(Commit(audio_ms, min(audio_ms, last_speech) if mode != "interval" else audio_ms))
    merged: list[Commit] = []
    prev_at = 0.0
    for c in commits:
        if merged and c.at_ms - prev_at < min_gap_ms:
            merged[-1] = Commit(c.at_ms, c.speech_end_ms)
        else:
            merged.append(c)
        prev_at = c.at_ms
    return merged
