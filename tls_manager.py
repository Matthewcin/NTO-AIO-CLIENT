from __future__ import annotations

import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

TLS_HEALTH_URL = "http://127.0.0.1:8082/health"
TLS_LOG_FILE = Path(tempfile.gettempdir()) / "virusnto_aio_runtime" / "tls_gateway.log"
_tls_thread: threading.Thread | None = None
_tls_lock = threading.Lock()
_stats_lock = threading.Lock()
_tls_fallback_count = 0
_last_recovery_ts = 0.0


def get_tls_fallback_count() -> int:
    with _stats_lock:
        return _tls_fallback_count


def reset_tls_fallback_count() -> None:
    global _tls_fallback_count
    with _stats_lock:
        _tls_fallback_count = 0


def _record_tls_fallback(reason: str) -> int:
    global _tls_fallback_count
    with _stats_lock:
        _tls_fallback_count += 1
        count = _tls_fallback_count
    try:
        TLS_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with TLS_LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%H:%M:%S')}] TLS_FALLBACK #{count}: {reason}\n")
    except Exception:
        pass
    return count


def tls_is_up(health_url: str = TLS_HEALTH_URL) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(health_url, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _read_log_tail(max_lines: int = 4) -> str:
    try:
        if not TLS_LOG_FILE.exists():
            return ""
        lines = [
            ln.strip()
            for ln in TLS_LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip()
        ]
        return " | ".join(lines[-max_lines:])
    except Exception:
        return ""


def _wait_until_up(
    health_url: str,
    timeout: float = 8.0,
    proc: subprocess.Popen | None = None,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if tls_is_up(health_url):
            return
        if proc is not None and proc.poll() is not None:
            tail = _read_log_tail()
            msg = f"TLS gateway exited early with code {proc.returncode}"
            if tail:
                msg = f"{msg} :: {tail}"
            raise RuntimeError(msg)
        time.sleep(0.25)
    tail = _read_log_tail()
    msg = f"TLS gateway did not respond at {health_url} within {timeout:.0f}s"
    if tail:
        msg = f"{msg} :: {tail}"
    raise RuntimeError(msg)


def _run_tls_embedded() -> None:
    import TLS  # usa el módulo TLS ya empaquetado en el .exe

    TLS.LOG_ENABLED = False
    if hasattr(TLS, "console"):
        try:
            TLS.console.quiet = True
        except Exception:
            pass
    for name in ("werkzeug", "flask"):
        lg = logging.getLogger(name)
        lg.disabled = True
        lg.propagate = False

    TLS_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_fh = open(TLS_LOG_FILE, "a", encoding="utf-8", buffering=1)
    try:
        try:
            TLS.app.run(
                host="127.0.0.1",
                port=TLS.PORT,
                threaded=True,
                use_reloader=False,
                debug=False,
            )
        except TypeError:
            TLS.app.run(
                host="127.0.0.1",
                port=TLS.PORT,
                threaded=True,
                use_reloader=False,
            )
    except Exception as exc:
        try:
            log_fh.write(f"[{time.strftime('%H:%M:%S')}] TLS_EMBEDDED_EXIT: {type(exc).__name__}: {exc}\n")
        except Exception:
            pass
    finally:
        try:
            log_fh.close()
        except Exception:
            pass


def ensure_tls_gateway(
    tls_script: Path,
    current_proc: subprocess.Popen | None,
    health_url: str = TLS_HEALTH_URL,
    *,
    is_recovery: bool = False,
) -> subprocess.Popen | None:
    global _tls_thread

    if tls_is_up(health_url):
        return current_proc

    if getattr(sys, "frozen", False):
        with _tls_lock:
            if tls_is_up(health_url):
                return None
            thread_dead = _tls_thread is None or not _tls_thread.is_alive()
            if thread_dead:
                _record_tls_fallback("recovery_restart" if is_recovery else "embedded_start_or_restart")
                _tls_thread = threading.Thread(
                    target=_run_tls_embedded,
                    name="tls-gateway",
                    daemon=True,
                )
                _tls_thread.start()
            elif is_recovery:
                _record_tls_fallback("embedded_health_retry")
        _wait_until_up(health_url, timeout=8.0)
        return None

    if current_proc is not None and current_proc.poll() is None:
        try:
            _wait_until_up(health_url, timeout=4.0, proc=current_proc)
            return current_proc
        except Exception:
            _record_tls_fallback("subprocess_unhealthy_restart")
            stop_tls_gateway(current_proc)
            current_proc = None
    elif current_proc is not None:
        _record_tls_fallback(f"subprocess_exited_{current_proc.returncode}")
        current_proc = None
    elif is_recovery:
        _record_tls_fallback("subprocess_missing_restart")

    if not tls_script.exists():
        raise FileNotFoundError(f"Missing {tls_script}")

    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"WERKZEUG_RUN_MAIN", "WERKZEUG_SERVER_FD"}
    }
    env["TLS_LOG"] = "0"
    env["FLASK_ENV"] = "production"

    TLS_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log_handle = open(TLS_LOG_FILE, "ab")
    kwargs: dict = {
        "cwd": str(tls_script.parent),
        "env": env,
        "stdout": log_handle,
        "stderr": subprocess.STDOUT,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    try:
        proc = subprocess.Popen([sys.executable, str(tls_script)], **kwargs)
    finally:
        log_handle.close()

    try:
        _wait_until_up(health_url, timeout=8.0, proc=proc)
    except Exception:
        stop_tls_gateway(proc)
        raise
    return proc


def recover_tls_gateway(
    tls_script: Path,
    current_proc: subprocess.Popen | None,
    health_url: str = TLS_HEALTH_URL,
    cooldown: float = 4.0,
) -> tuple[subprocess.Popen | None, bool]:
    global _last_recovery_ts
    with _tls_lock:
        now = time.monotonic()
        if (now - _last_recovery_ts) < cooldown:
            return current_proc, False
        _last_recovery_ts = now
    try:
        proc = ensure_tls_gateway(tls_script, current_proc, health_url=health_url, is_recovery=True)
        return proc, True
    except Exception:
        return current_proc, False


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