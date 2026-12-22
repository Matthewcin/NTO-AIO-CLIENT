from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import time
import urllib.request

from rich.prompt import Prompt
from rich.table import Table

from proxy_checker import check_proxies
from ui_views import clean_path_input, console, pause


def ensure_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("", encoding="utf-8")
    return path


def _normalize_proxy_url(raw: str) -> str:
    line = raw.strip()
    if "://" in line:
        return line
    parts = line.split(":")
    if len(parts) == 2:
        return f"http://{parts[0]}:{parts[1]}"
    if len(parts) == 4:
        host, port, user, pwd = parts
        return f"http://{user}:{pwd}@{host}:{port}"
    return f"http://{line}"


def _probe_single_proxy(raw: str, timeout: float = 5.0) -> dict | None:
    proxy_url = _normalize_proxy_url(raw)
    handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    opener = urllib.request.build_opener(handler)
    start = time.monotonic()
    try:
        req = urllib.request.Request(
            "http://ip-api.com/json/?fields=status,country,countryCode,city,query",
            headers={"Accept": "application/json"},
        )
        with opener.open(req, timeout=timeout) as resp:
            latency_ms = int((time.monotonic() - start) * 1000)
            payload = json.loads(resp.read().decode("utf-8"))
            if payload.get("status") == "success":
                country = payload.get("countryCode") or payload.get("country") or "??"
                city = payload.get("city") or ""
                loc = f"{country} ({city})" if city else str(country)
                return {"raw": raw.strip(), "ms": latency_ms, "geo": loc}
    except Exception:
        pass

    try:
        start = time.monotonic()
        with opener.open("http://www.gstatic.com/generate_204", timeout=timeout) as resp:
            if resp.status in (200, 204):
                latency_ms = int((time.monotonic() - start) * 1000)
                return {"raw": raw.strip(), "ms": latency_ms, "geo": "N/A"}
    except Exception:
        return None
    return None


def inspect_proxies(raw_list: list[str], workers: int = 16) -> list[dict]:
    cleaned = [ln.strip() for ln in raw_list if ln.strip() and not ln.strip().startswith("#")]
    if not cleaned:
        return []
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(workers, len(cleaned))) as pool:
        futures = [pool.submit(_probe_single_proxy, item) for item in cleaned]
        for fut in as_completed(futures):
            info = fut.result()
            if info:
                results.append(info)
    results.sort(key=lambda r: r["ms"])
    return results


def handle_proxies_menu(current_proxies: list[str], last_path: str) -> tuple[list[str], str]:
    path_input = clean_path_input(Prompt.ask("Proxies file", default=last_path), last_path)
    p_path = ensure_file(Path(path_input))
    raw_list = [ln.strip() for ln in p_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not raw_list:
        console.print(f"[warn]Created/empty file:[/warn] {p_path}")
        pause()
        return current_proxies, str(p_path)

    mode = Prompt.ask(
        "[bold]Mode[/bold] [muted](l=load, c=check)[/muted]",
        default="c",
        show_default=False,
    ).strip().lower()

    if mode == "l":
        alive = check_proxies(raw_list)
        loaded = alive if alive else raw_list
        console.print(f"[ok]Loaded {len(loaded)} proxies from {p_path.name}[/ok]")
        pause()
        return loaded, str(p_path)

    with console.status("[info]Checking proxies (latency & geo)...[/info]"):
        details = inspect_proxies(raw_list)

    summary = Table(expand=True, header_style="bold cyan")
    summary.add_column("Proxy")
    summary.add_column("Latency", width=10)
    summary.add_column("Location", width=22)
    for row in details[:25]:
        summary.add_row(row["raw"], f"{row['ms']} ms", row["geo"])
    console.print(summary)
    console.print(f"[ok]Alive: {len(details)}/{len(raw_list)}[/ok]")
    pause()
    return [row["raw"] for row in details], str(p_path)