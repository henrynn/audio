"""Audio file helpers: content-addressed storage + duration probing (no ffmpeg needed)."""
from __future__ import annotations

import hashlib
import mimetypes
import wave
from pathlib import Path

from . import settings

ALLOWED_EXT = {".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a", ".mp4", ".webm", ".aac", ".wma", ".amr"}


def store_upload(data: bytes, filename: str) -> dict:
    ext = Path(filename).suffix.lower() or ".wav"
    if ext not in ALLOWED_EXT:
        raise ValueError(f"unsupported audio type '{ext}'")
    sha = hashlib.sha256(data).hexdigest()[:16]
    path = settings.AUDIO_DIR / f"{sha}{ext}"
    if not path.exists():
        path.write_bytes(data)
    return describe(path, name=Path(filename).name, audio_id=sha)


def describe(path: Path, name: str | None = None, audio_id: str | None = None) -> dict:
    return {
        "id": audio_id or path.stem,
        "name": name or path.name,
        "path": str(path),
        "size": path.stat().st_size,
        "mime": mime_of(path),
        "duration_ms": probe_duration_ms(path),
    }


def mime_of(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".m4a": "audio/mp4",
        ".webm": "audio/webm",
    }.get(ext) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def probe_duration_ms(path: Path) -> float | None:
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                return w.getnframes() / w.getframerate() * 1000.0
        except (wave.Error, EOFError):
            pass  # e.g. non-PCM wav; fall through to mutagen
    try:
        import mutagen

        f = mutagen.File(str(path))
        if f is not None and getattr(f, "info", None) and f.info.length:
            return float(f.info.length) * 1000.0
    except Exception:
        return None
    return None
