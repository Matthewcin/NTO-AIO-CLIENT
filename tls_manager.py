from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.request

TLS_HEALTH_URL = "http://127.0.0.1:8082/health"
_tls_thread: threading.Thread | None = None


def tls_is_up(health_url: str = TLS_HEALTH_URL) -> bool:
    try:
        with urllib.request.urlopen(health_url, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _run_tls_embedded() -> None:
    import TLS  # usa el módulo TLS ya empaquetado en el .exe
    TLS.LOG_ENABLED = False  # evita ensuciar la consola de rich.Live
    TLS.app.run(host="0.0.0.0", port=TLS.PORT, threaded=True, use_reloader=False)


def ensure_tls_gateway(
    tls_script: Path,
    current_proc: subprocess.Popen | None,
    health_url: str = TLS_HEALTH_URL,
) -> subprocess.Popen | None:
    global _tls_thread

    if tls_is_up(health_url):
        return current_proc

    # Si corre compilado con PyInstaller (.exe), arranca TLS en hilo interno
    if getattr(sys, "frozen", False):
        if _tls_thread is None or not _tls_thread.is_alive():
            _tls_thread = threading.Thread(target=_run_tls_embedded, daemon=True)
            _tls_thread.start()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if tls_is_up(health_url):
                break
            time.sleep(0.25)
        return None

    # Modo desarrollo (python aio_ui.py)
    if current_proc is not None and current_proc.poll() is None:
        return current_proc
    if not tls_script.exists():
        raise FileNotFoundError(f"Missing {tls_script}")

    kwargs: dict = {
        "cwd": str(tls_script.parent),
        "env": {**os.environ, "TLS_LOG": "1"},
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE

    proc = subprocess.Popen([sys.executable, str(tls_script)], **kwargs)
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if tls_is_up(health_url):
            break
        time.sleep(0.25)
    return proc


def stop_tls_gateway(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass