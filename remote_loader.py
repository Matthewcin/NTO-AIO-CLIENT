from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import ssl
import sys
import tempfile
import urllib.parse
import urllib.request

try:
    import certifi
except Exception:
    certifi = None


@dataclass
class RemoteCheckerItem:
    name: str
    filename: str
    raw_url: str
    version: str = "0.0.0"
    status: str = "online"
    tls_enabled: bool = False
    updated_at: str = ""
    notice: dict | None = None
    sha256: str | None = None
    is_local: bool = False
    local_path: str | None = None


def _build_ssl_context() -> ssl.SSLContext:
    candidates = [
        os.environ.get("SSL_CERT_FILE"),
        os.environ.get("REQUESTS_CA_BUNDLE"),
    ]
    if certifi is not None:
        try:
            candidates.append(certifi.where())
        except Exception:
            pass
    if getattr(sys, "_MEIPASS", None):
        meipass_cert = Path(sys._MEIPASS) / "certifi" / "cacert.pem"
        candidates.append(str(meipass_cert))

    for cafile in candidates:
        if cafile and os.path.exists(cafile):
            return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()


def _http_get_bytes(url: str, token: str = "", timeout: float = 25.0) -> bytes:
    headers = {"Accept": "application/json, text/plain, */*"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_build_ssl_context()),
    )
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def fetch_catalog(
    base_url: str, token: str = ""
) -> tuple[list[dict], list[RemoteCheckerItem]]:
    base = base_url.rstrip("/")
    index_url = base if base.endswith(".json") else f"{base}/index.json"
    raw = _http_get_bytes(index_url, token=token)
    data = json.loads(raw.decode("utf-8"))

    notices = data.get("notices") if isinstance(data, dict) else []
    if not isinstance(notices, list):
        notices = []

    raw_checkers = data.get("checkers") if isinstance(data, dict) else data
    if not isinstance(raw_checkers, list):
        raw_checkers = []

    catalog_root = index_url.rsplit("/", 1)[0]
    items: list[RemoteCheckerItem] = []

    for row in raw_checkers:
        if not isinstance(row, dict):
            continue
        filename = str(row.get("file") or row.get("filename") or "").strip()
        if not filename:
            continue
        encoded_file = urllib.parse.quote(filename.lstrip("/"), safe="/")
        raw_url = str(row.get("raw_url") or f"{catalog_root}/{encoded_file}").strip()
        items.append(
            RemoteCheckerItem(
                name=str(row.get("name") or filename),
                filename=filename,
                raw_url=raw_url,
                version=str(row.get("version") or "0.0.0"),
                status=str(row.get("status") or "online"),
                tls_enabled=bool(row.get("tls_enabled", False)),
                updated_at=str(row.get("updated_at") or ""),
                notice=row.get("notice") if isinstance(row.get("notice"), dict) else None,
                sha256=str(row["sha256"]).strip().lower() if row.get("sha256") else None,
                is_local=False,
                local_path=None,
            )
        )

    return [n for n in notices if isinstance(n, dict)], items


def load_checker_from_raw(item: RemoteCheckerItem, token: str = ""):
    if item.is_local and item.local_path:
        local_file = Path(item.local_path)
        if not local_file.exists():
            raise FileNotFoundError(f"Local checker not found: {local_file}")
        safe_stem = local_file.stem.replace("-", "_").replace(".", "_")
        mod_name = f"local_checker_{safe_stem}"
        spec = importlib.util.spec_from_file_location(mod_name, str(local_file))
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load spec for {local_file.name}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = module
        spec.loader.exec_module(module)
        return module

    source_bytes = _http_get_bytes(item.raw_url, token=token)
    if item.sha256:
        digest = hashlib.sha256(source_bytes).hexdigest().lower()
        if digest != item.sha256:
            raise ValueError("sha256_mismatch")

    safe_stem = Path(item.filename).stem.replace("-", "_").replace(".", "_")
    mod_name = f"remote_checker_{safe_stem}"

    temp_dir = Path(tempfile.gettempdir()) / "nto_aio_checkers"
    temp_dir.mkdir(parents=True, exist_ok=True)
    target_path = temp_dir / f"{safe_stem}.py"
    target_path.write_bytes(source_bytes)

    spec = importlib.util.spec_from_file_location(mod_name, str(target_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load spec for {item.filename}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module