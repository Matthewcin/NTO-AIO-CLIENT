from __future__ import annotations

import json
from pathlib import Path


def load_settings(path: Path, default_base_url: str, default_proxies: str, default_threads: int = 10) -> dict:
    defaults = {
        "base_url": default_base_url,
        "last_proxies": default_proxies,
        "last_threads": default_threads,
    }
    if not path.exists():
        return defaults
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return defaults
    if not isinstance(data, dict):
        return defaults
    base_url = str(data.get("base_url") or default_base_url).strip() or default_base_url
    last_proxies = str(data.get("last_proxies") or default_proxies).strip() or default_proxies
    raw_threads = data.get("last_threads", default_threads)
    try:
        threads = max(1, min(int(raw_threads), 128))
    except Exception:
        threads = default_threads
    return {
        "base_url": base_url,
        "last_proxies": last_proxies,
        "last_threads": threads,
    }


def save_settings(path: Path, base_url: str, last_proxies: str, last_threads: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "base_url": base_url,
        "last_proxies": last_proxies,
        "last_threads": max(1, min(int(last_threads), 128)),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")