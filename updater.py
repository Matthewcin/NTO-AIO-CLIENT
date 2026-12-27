from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
import urllib.request

try:
    import certifi
except Exception:
    certifi = None

APP_VERSION = "5.0.0"

MANIFEST_URLS = {
    "windows": "https://github.com/Matthewcin/NTO-AIO-CLIENT/releases/latest/download/latest.json",
    "macos": "https://github.com/Matthewcin/NTO-AIO-MACBOOK/releases/latest/download/latest.json",
}
DEFAULT_MANIFEST_URL = (
    MANIFEST_URLS["windows"] if os.name == "nt" else MANIFEST_URLS["macos"]
)


@dataclass
class UpdateInfo:
    version: str
    url: str
    sha256: str = ""
    notes: str = ""


def _parse_version(raw: str) -> tuple[int, ...]:
    parts = [int(p) for p in re.findall(r"\d+", str(raw or "0"))]
    return tuple(parts) if parts else (0,)


def _is_newer(remote_ver: str, local_ver: str) -> bool:
    r = _parse_version(remote_ver)
    l = _parse_version(local_ver)
    width = max(len(r), len(l))
    r += (0,) * (width - len(r))
    l += (0,) * (width - len(l))
    return r > l


def _ssl_context() -> ssl.SSLContext:
    for p in (
        os.environ.get("SSL_CERT_FILE"),
        os.environ.get("REQUESTS_CA_BUNDLE"),
        certifi.where() if certifi else None,
    ):
        if p and os.path.exists(p):
            return ssl.create_default_context(cafile=p)
    return ssl.create_default_context()


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )


def check_for_update(
    manifest_url: str | None = None,
    current_version: str = APP_VERSION,
    timeout: float = 4.0,
) -> UpdateInfo | None:
    platform_key = "windows" if os.name == "nt" else "macos"
    url_manifest = (manifest_url or MANIFEST_URLS[platform_key]).strip()
    if not url_manifest:
        return None

    req = urllib.request.Request(
        url_manifest,
        headers={"User-Agent": f"VirusAIO-Updater/{current_version}"},
    )
    with _opener().open(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))

    remote_ver = str(payload.get("version") or "").strip()
    if not remote_ver or not _is_newer(remote_ver, current_version):
        return None

    asset = payload.get(platform_key) or {}
    url = str(asset.get("url") or "").strip()
    if not url:
        return None

    return UpdateInfo(
        version=remote_ver,
        url=url,
        sha256=str(asset.get("sha256") or "").strip().lower(),
        notes=str(payload.get("notes") or "").strip(),
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def download_update(info: UpdateInfo, runtime_dir: Path, timeout: float = 60.0) -> Path:
    updates_dir = Path(runtime_dir) / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".exe" if os.name == "nt" else ".zip"
    staged = updates_dir / f"VirusAIO_{info.version}{suffix}"
    tmp = staged.with_suffix(staged.suffix + ".part")

    req = urllib.request.Request(
        info.url,
        headers={"User-Agent": f"VirusAIO-Updater/{APP_VERSION}"},
    )
    with _opener().open(req, timeout=timeout) as resp, tmp.open("wb") as out:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            out.write(chunk)

    if info.sha256:
        actual = _sha256_file(tmp)
        if actual != info.sha256:
            tmp.unlink(missing_ok=True)
            raise ValueError(f"SHA-256 mismatch: expected {info.sha256}, got {actual}")

    tmp.replace(staged)
    return staged


def launch_swap_and_exit(staged_file: Path, exe_path: Path | None = None) -> None:
    """Lanza un helper externo que espera el cierre del PID actual, reemplaza y reabre."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Auto-swap only applies to frozen builds (.exe / app bundle).")

    target = Path(exe_path or sys.executable).resolve()
    pid = os.getpid()
    helper_dir = Path(tempfile.gettempdir()) / "virusnto_aio_runtime" / "updates"
    helper_dir.mkdir(parents=True, exist_ok=True)

    if os.name == "nt":
        ps1 = helper_dir / "apply_update.ps1"
        script = f"""
$pidToWait = {pid}
$staged = "{staged_file}"
$target = "{target}"
$backup = "$target.old"

while (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) {{
    Start-Sleep -Milliseconds 300
}}
Start-Sleep -Milliseconds 500

if (Test-Path $backup) {{ Remove-Item -Force $backup -ErrorAction SilentlyContinue }}
if (Test-Path $target) {{ Move-Item -Force $target $backup }}
Move-Item -Force $staged $target
if (Test-Path $backup) {{ Remove-Item -Force $backup -ErrorAction SilentlyContinue }}

Start-Process -FilePath $target
"""
        ps1.write_text(script.strip() + "\n", encoding="utf-8")
        subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(ps1),
            ],
            close_fds=True,
        )
    else:
        sh = helper_dir / "apply_update.sh"
        target_dir = target.parent
        extract_dir = helper_dir / "extract"
        script = f"""#!/bin/sh
PID={pid}
STAGED="{staged_file}"
EXTRACT_DIR="{extract_dir}"
TARGET_DIR="{target_dir}"

while kill -0 "$PID" 2>/dev/null; do
  sleep 0.3
done
sleep 0.5

rm -rf "$EXTRACT_DIR"
mkdir -p "$EXTRACT_DIR"
ditto -x -k "$STAGED" "$EXTRACT_DIR"

NEW_APP="$(find "$EXTRACT_DIR" -maxdepth 2 -name 'VirusAIO' -type d | head -n 1)"
if [ -n "$NEW_APP" ]; then
  rm -rf "$TARGET_DIR"
  ditto "$NEW_APP" "$TARGET_DIR"
  open "$TARGET_DIR/VirusAIO" || "$TARGET_DIR/VirusAIO" &
fi
"""
        sh.write_text(script.strip() + "\n", encoding="utf-8")
        os.chmod(sh, 0o755)
        subprocess.Popen(["/bin/sh", str(sh)], close_fds=True)

    os._exit(0)
