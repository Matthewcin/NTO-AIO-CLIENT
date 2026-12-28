from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import re
import sys

from remote_loader import RemoteCheckerItem

_IGNORED_PREFIXES = ("_",)
_IGNORED_NAMES = {"checker_template.py", "template.py", "checker_template_v2.py"}


def ensure_local_checkers_dir(checkers_dir: Path) -> Path:
    checkers_dir.mkdir(parents=True, exist_ok=True)
    return checkers_dir


def _read_meta_from_file(path: Path) -> dict:
    mod_name = f"_meta_probe_{re.sub(r'[^a-zA-Z0-9_]', '_', path.stem)}"
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        return {}
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return {}
    meta = getattr(module, "META", None)
    check_fn = getattr(module, "check_one", None)
    if not callable(check_fn):
        return {}
    return meta if isinstance(meta, dict) else {}


def discover_local_checkers(checkers_dir: Path) -> list[RemoteCheckerItem]:
    if not checkers_dir.exists() or not checkers_dir.is_dir():
        return []

    items: list[RemoteCheckerItem] = []
    for path in sorted(checkers_dir.glob("*.py"), key=lambda p: p.name.lower()):
        name = path.name
        if name.lower() in _IGNORED_NAMES or name.startswith(_IGNORED_PREFIXES):
            continue

        meta = _read_meta_from_file(path)
        if not meta and "def check_one" not in path.read_text(
            encoding="utf-8", errors="ignore"
        ):
            continue

        title = str(meta.get("name") or path.stem).strip()
        version = str(meta.get("version") or "local").strip()
        tls_enabled = bool(meta.get("tls_enabled", False))
        mtime = datetime.fromtimestamp(
            path.stat().st_mtime, tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M")

        items.append(
            RemoteCheckerItem(
                name=f"{title} [local]",
                filename=name,
                raw_url="",
                version=version,
                status="online",
                tls_enabled=tls_enabled,
                updated_at=mtime,
                notice=None,
                sha256=None,
                is_local=True,
                local_path=str(path.resolve()),
            )
        )
    return items