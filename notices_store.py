from __future__ import annotations

import json
from pathlib import Path
import urllib.error
import urllib.request

from remote_loader import RemoteCheckerItem, _build_ssl_context
from ui_views import console


class SeenNotices:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.counts: dict[str, int] = {}
        if path.exists():
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                try:
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        self.counts = {str(k): int(v) for k, v in data.items()}
                    elif isinstance(data, list):
                        self.counts = {str(x): 999 for x in data}
                except Exception:
                    self.counts = {}

    def show_once(self, notice: dict | None, scope: str) -> None:
        self.show_limited(notice, scope, max_views=1)

    def show_limited(self, notice: dict | None, scope: str, max_views: int = 3) -> None:
        if not notice or "id" not in notice:
            return
        nid = str(notice["id"])
        limit = int(notice.get("max_views", max_views))
        current = self.counts.get(nid, 0)
        if current >= limit:
            return
        next_count = current + 1
        from rich.panel import Panel

        console.print(
            Panel(
                f"{notice.get('message', '')}\n\n[muted]{scope} | {notice.get('updated_at', '')} | {next_count}/{limit}[/muted]",
                title=f"[warn]Notice: {notice.get('title', nid)}[/warn]",
                border_style="yellow",
            )
        )
        self.counts[nid] = next_count
        self.path.write_text(json.dumps(self.counts, indent=2), encoding="utf-8")


def save_cache(
    cache_file: Path,
    notices: list[dict],
    checkers: list[RemoteCheckerItem],
) -> None:
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "notices": notices,
        "checkers": [
            {
                "name": c.name,
                "file": c.filename,
                "raw_url": c.raw_url,
                "version": c.version,
                "status": c.status,
                "tls_enabled": c.tls_enabled,
                "updated_at": c.updated_at,
                "notice": c.notice,
                "sha256": c.sha256,
            }
            for c in checkers
        ],
    }
    cache_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_cache(cache_file: Path, base_url: str) -> tuple[list[dict], list[RemoteCheckerItem]]:
    if not cache_file.exists():
        return [], []
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return [], []
    base = base_url.rstrip("/")
    items = [
        RemoteCheckerItem(
            name=row.get("name", row.get("file", "checker")),
            filename=row.get("file", ""),
            raw_url=row.get("raw_url") or f"{base}/{row.get('file', '')}",
            version=row.get("version", "0.0.0"),
            status=row.get("status", "online"),
            tls_enabled=bool(row.get("tls_enabled", False)),
            updated_at=row.get("updated_at", ""),
            notice=row.get("notice"),
            sha256=row.get("sha256"),
        )
        for row in (data.get("checkers") or [])
    ]
    return data.get("notices") or [], items


def fetch_warnings(base_url: str, timeout: float = 25.0) -> list[dict]:
    url = f"{base_url.rstrip('/')}/warnings.json"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_build_ssl_context()),
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    if isinstance(data, dict):
        rows = data.get("warnings") or []
        return [r for r in rows if isinstance(r, dict)]
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    return []


def save_warnings_cache(cache_file: Path, warnings: list[dict]) -> None:
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"warnings": warnings}, indent=2), encoding="utf-8")


def load_warnings_cache(cache_file: Path) -> list[dict]:
    if not cache_file.exists():
        return []
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = data.get("warnings") if isinstance(data, dict) else []
    return [r for r in (rows or []) if isinstance(r, dict)]