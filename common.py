"""Settings shared by every module. Only things that make sense as container
variables live here; everything about feeds lives in /data/config.json."""

import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("TZ", "UTC") or "UTC")
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))
# Bump VERSION with every change. UPDATED and COMMIT are filled in by the
# GitHub build (date of the last code change, and its git commit).
VERSION = "2.1.0"
UPDATED = os.environ.get("APP_UPDATED", "").strip()
COMMIT = os.environ.get("APP_COMMIT", "").strip()[:7]
USER_AGENT = f"discord-daily-wiki/{VERSION} (self-hosted Discord bot)"


def env_flag(name, default=False):
    v = os.environ.get(name)
    if v is None or not v.strip():
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def now():
    return datetime.now(TZ)


def log(msg):
    print(f"[{now():%Y-%m-%d %H:%M:%S %Z}] {msg}", flush=True)
