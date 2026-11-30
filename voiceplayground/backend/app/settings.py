"""Paths and process-wide settings."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

CONFIG_PATH = Path(os.environ.get("PLAYGROUND_ENGINES", ROOT / "config" / "engines.yaml"))
EXAMPLE_CONFIG_PATH = ROOT / "config" / "engines.example.yaml"
DATA_DIR = Path(os.environ.get("PLAYGROUND_DATA", ROOT / "data"))
AUDIO_DIR = DATA_DIR / "audio"
DB_PATH = DATA_DIR / "playground.db"
SAMPLES_DIR = ROOT / "samples"
FRONTEND_DIST = ROOT / "frontend" / "dist"

# Mock engines simulate results locally; handy for UI work without Azure resources.
ENABLE_MOCK = os.environ.get("PLAYGROUND_MOCK", "1") not in ("0", "false", "False")

for d in (DATA_DIR, AUDIO_DIR):
    d.mkdir(parents=True, exist_ok=True)
