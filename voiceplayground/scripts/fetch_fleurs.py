"""Fetch parallel Chinese / English test clips from Google FLEURS (CC BY 4.0) as playground samples.

FLEURS: read speech, 102 languages, human transcripts; sentences are parallel across languages
(FLoRes-200), so the same sentence id gives a Chinese recording, an English recording, and each
one's transcript doubles as the other's reference translation.

  uv run --project backend python scripts/fetch_fleurs.py [--n 8]

Streams the test archives and stops once enough clips are found (no full 800 MB download).
Writes samples/fleurs/*.wav + adds entries to samples/manifest.json.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import tarfile
import wave
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "samples" / "fleurs"
BASE = "https://huggingface.co/datasets/google/fleurs/resolve/main/data"
LANGS = {"zh": "cmn_hans_cn", "en": "en_us"}
csv.field_size_limit(10**7)


def read_tsv(lang: str) -> dict[str, list[dict]]:
    """sentence id -> recordings [{file, raw, gender, samples}]"""
    r = httpx.get(f"{BASE}/{LANGS[lang]}/test.tsv", follow_redirects=True, timeout=60)
    r.raise_for_status()
    out: dict[str, list[dict]] = {}
    for row in csv.reader(io.StringIO(r.text), delimiter="\t", quoting=csv.QUOTE_NONE):
        if len(row) < 7:
            continue
        sid, fname, raw, _norm, _phon, nsamp, gender = row[:7]
        out.setdefault(sid, []).append({"file": fname, "raw": raw.strip(), "gender": gender, "samples": int(nsamp)})
    return out


CACHE = Path.home() / "Downloads" / "fleurs-dl" / "clips"


def stream_members(lang: str, wanted: dict[str, str], limit: int) -> dict[str, bytes]:
    """Stream test.tar.gz and return {file_name: wav bytes} for files in `wanted`, stopping at `limit`.
    Clips are cached under ~/Downloads/fleurs-dl/clips so re-runs skip the download."""
    cache = CACHE / lang
    cached = {p.name: p.read_bytes() for p in cache.glob("*.wav") if p.name in wanted} if cache.exists() else {}
    if len(cached) >= limit:
        return dict(list(cached.items())[:limit])
    cache.mkdir(parents=True, exist_ok=True)
    got: dict[str, bytes] = {}
    with httpx.stream("GET", f"{BASE}/{LANGS[lang]}/audio/test.tar.gz", follow_redirects=True, timeout=None) as r:
        r.raise_for_status()

        class Raw(io.RawIOBase):
            def __init__(self, it):
                self.it, self.buf = it, b""

            def readable(self):
                return True

            def readinto(self, b):
                while not self.buf:
                    try:
                        self.buf = next(self.it)
                    except StopIteration:
                        return 0
                n = min(len(b), len(self.buf))
                b[:n], self.buf = self.buf[:n], self.buf[n:]
                return n

        with tarfile.open(fileobj=io.BufferedReader(Raw(r.iter_bytes(1 << 16))), mode="r|gz") as tar:
            for m in tar:
                name = Path(m.name).name
                if m.isfile() and name in wanted:
                    got[name] = tar.extractfile(m).read()
                    (cache / name).write_bytes(got[name])
                    print(f"  {lang}: {len(got)}/{limit} {name}", flush=True)
                    if len(got) >= limit:
                        break
    return got


def wav_pcm(b: bytes) -> tuple[bytes, int]:
    """WAV bytes (PCM16 or IEEE float32, as FLEURS ships) -> mono PCM16 bytes, sample rate."""
    import struct

    import numpy as np

    assert b[:4] == b"RIFF" and b[8:12] == b"WAVE", "not a WAV"
    pos, fmt, rate, ch, bits, data = 12, None, 0, 1, 16, b""
    while pos + 8 <= len(b):
        cid, size = b[pos:pos + 4], struct.unpack("<I", b[pos + 4:pos + 8])[0]
        body = b[pos + 8:pos + 8 + size]
        if cid == b"fmt ":
            fmt, ch, rate, _br, _ba, bits = struct.unpack("<HHIIHH", body[:16])
        elif cid == b"data":
            data = body
        pos += 8 + size + (size & 1)
    if fmt == 3 and bits == 32:
        x = np.frombuffer(data, "<f4")
    elif fmt == 1 and bits == 16:
        x = np.frombuffer(data, "<i2").astype(np.float32) / 32768
    else:
        raise ValueError(f"unsupported WAV format {fmt}/{bits}-bit")
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes(), rate


def write_wav(path: Path, pcm: bytes, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8, help="parallel sentences to fetch")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    zh, en = read_tsv("zh"), read_tsv("en")
    shared = [s for s in zh if s in en]
    print(f"test split: {len(zh)} zh sentences, {len(en)} en sentences, {len(shared)} parallel")

    # 1) Chinese: take the first parallel clips as they appear in the archive (moderate length)
    zh_file_to_sid = {rec["file"]: sid for sid in shared for rec in zh[sid] if 4 * 16000 < rec["samples"] < 14 * 16000}
    zh_wavs = stream_members("zh", zh_file_to_sid, args.n * 3)  # extra: some may lack a usable en clip
    picked = []
    for fname, b in zh_wavs.items():
        sid = zh_file_to_sid[fname]
        if sid not in [p[0] for p in picked]:
            picked.append((sid, fname, b))
    # 2) English: a recording of each picked sentence
    en_file_to_sid = {}
    for sid, _f, _b in picked:
        recs = sorted(en[sid], key=lambda r: abs(r["samples"] - 8 * 16000))  # prefer ~8 s clips
        for rec in recs:
            en_file_to_sid[rec["file"]] = sid
    en_wavs = stream_members("en", en_file_to_sid, len(picked))
    en_by_sid: dict[str, tuple[str, bytes]] = {}
    for fname, b in en_wavs.items():
        en_by_sid.setdefault(en_file_to_sid[fname], (fname, b))

    pairs = [(sid, zf, zb) for sid, zf, zb in picked if sid in en_by_sid][: args.n]
    print(f"parallel pairs fetched: {len(pairs)}")
    meta = []
    for sid, zf, zb in pairs:
        ef, eb = en_by_sid[sid]
        zrec = next(r for r in zh[sid] if r["file"] == zf)
        erec = next(r for r in en[sid] if r["file"] == ef)
        zpcm, zr = wav_pcm(zb)
        epcm, er = wav_pcm(eb)
        write_wav(OUT / f"zh_{sid}.wav", zpcm, zr)
        write_wav(OUT / f"en_{sid}.wav", epcm, er)
        meta.append({"id": sid, "zh": zrec["raw"], "en": erec["raw"], "zh_file": zf, "en_file": ef,
                     "zh_rate": zr, "en_rate": er, "zh_pcm": zpcm, "en_pcm": epcm,
                     "zh_gender": zrec["gender"], "en_gender": erec["gender"]})

    # 3) multi-sentence clips (same sentences, same order, 0.8 s pauses) for realtime / translation tests
    def concat(lang: str) -> tuple[bytes, int]:
        rate = meta[0][f"{lang}_rate"]
        gap = b"\x00\x00" * int(rate * 0.8)
        return gap.join(m[f"{lang}_pcm"] for m in meta), rate

    for lang in ("zh", "en"):
        pcm, rate = concat(lang)
        write_wav(OUT / f"{lang}_set.wav", pcm, rate)

    # 4) manifest
    mpath = ROOT / "samples" / "manifest.json"
    manifest = [s for s in json.loads(mpath.read_text(encoding="utf-8")) if not s["id"].startswith("fleurs_")]
    zh_join = "".join(m["zh"] for m in meta)
    en_join = " ".join(m["en"] for m in meta)
    secs = lambda pcm, rate: len(pcm) / 2 / rate  # noqa: E731
    zset, zr = concat("zh")
    eset, er_ = concat("en")
    manifest += [
        {"id": "fleurs_zh_set", "name": f"FLEURS 中文 · {len(meta)} sentences (~{secs(zset, zr):.0f}s)",
         "file": "fleurs/zh_set.wav", "language": "zh-CN", "reference": zh_join,
         "translations": {"en": en_join}, "source": "FLEURS test (CC BY 4.0)"},
        {"id": "fleurs_en_set", "name": f"FLEURS English · {len(meta)} sentences (~{secs(eset, er_):.0f}s)",
         "file": "fleurs/en_set.wav", "language": "en-US", "reference": en_join,
         "translations": {"zh-Hans": zh_join}, "source": "FLEURS test (CC BY 4.0)"},
    ]
    for m in meta[:3]:
        manifest += [
            {"id": f"fleurs_zh_{m['id']}", "name": f"FLEURS 中文 #{m['id']} (~{secs(m['zh_pcm'], m['zh_rate']):.0f}s)",
             "file": f"fleurs/zh_{m['id']}.wav", "language": "zh-CN", "reference": m["zh"],
             "translations": {"en": m["en"]}, "source": "FLEURS test (CC BY 4.0)"},
            {"id": f"fleurs_en_{m['id']}", "name": f"FLEURS English #{m['id']} (~{secs(m['en_pcm'], m['en_rate']):.0f}s)",
             "file": f"fleurs/en_{m['id']}.wav", "language": "en-US", "reference": m["en"],
             "translations": {"zh-Hans": m["zh"]}, "source": "FLEURS test (CC BY 4.0)"},
        ]
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5) attribution
    rows = "\n".join(f"| {m['id']} | {m['zh_file']} ({m['zh_gender']}) | {m['en_file']} ({m['en_gender']}) | {m['zh']} | {m['en']} |" for m in meta)
    (OUT / "README.md").write_text(f"""# FLEURS samples

Audio and transcripts from **FLEURS** (Conneau et al., 2022, *FLEURS: Few-shot Learning Evaluation of
Universal Representations of Speech*), test split, `cmn_hans_cn` and `en_us`.
Source: https://huggingface.co/datasets/google/fleurs. License: **CC BY 4.0**
(https://creativecommons.org/licenses/by/4.0/). Recordings are unmodified, except that
`zh_set.wav` / `en_set.wav` concatenate the clips below in order with 0.8 s of silence between them.

Sentences are parallel (FLoRes-200): each sentence's English transcript is the reference translation
of the Chinese recording, and vice versa.

| sentence id | zh file (speaker gender) | en file (speaker gender) | zh transcript | en transcript |
|---|---|---|---|---|
{rows}
""", encoding="utf-8")
    print("wrote", OUT, "and updated manifest")


if __name__ == "__main__":
    main()
