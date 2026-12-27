from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import time
import urllib.request

from rich.prompt import Confirm, Prompt
from rich.table import Table

from proxy_checker import check_proxies, normalize_proxy
from ui_views import clean_path_input, console, pause


def ensure_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("", encoding="utf-8")
    return path


def save_proxies_global(proxies_file: Path, proxies: list[str]) -> Path:
    """Explicit export/save helper; never called automatically during load/check."""
    proxies_file.parent.mkdir(parents=True, exist_ok=True)
    cleaned = [p.strip() for p in proxies if p and p.strip()]
    proxies_file.write_text("\n".join(cleaned) + ("\n" if cleaned else ""), encoding="utf-8")
    return proxies_file


def _probe_single_proxy(raw: str, timeout: float = 5.0) -> dict | None:
    original = raw.strip()
    proxy_url = normalize_proxy(original)
    if not proxy_url:
        return None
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
                return {"raw": original, "ms": latency_ms, "geo": loc}
    except Exception:
        pass

    try:
        start = time.monotonic()
        with opener.open("http://www.gstatic.com/generate_204", timeout=timeout) as resp:
            if resp.status in (200, 204):
                latency_ms = int((time.monotonic() - start) * 1000)
                return {"raw": original, "ms": latency_ms, "geo": "N/A"}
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


def _read_proxy_lines(path: Path) -> list[str]:
    return [
        ln.strip()
        for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


def _filter_alive_raw(raw_list: list[str]) -> list[str]:
    mapping = {
        url: raw
        for raw in raw_list
        if (url := normalize_proxy(raw)) is not None
    }
    alive_urls = set(check_proxies(list(mapping.keys())))
    return [raw for raw in raw_list if normalize_proxy(raw) in alive_urls]


def handle_proxies_menu(
    current_proxies: list[str],
    last_path: str,
    global_proxies_file: Path | None = None,
) -> tuple[list[str], str]:
    default_path = str(Path(last_path)) if last_path else "configs/proxies.txt"

    while True:
        console.print("[muted]Options: Enter/path = load/check  •  f = flush proxy list  •  b = back[/muted]")
        raw_answer = Prompt.ask("Proxies file", default=default_path)
        stripped = raw_answer.strip()
        lower = stripped.lower()

        if lower in {"b", "back"}:
            return current_proxies, default_path

        if lower in {"f", "flush", "flush proxy list"}:
            console.print("[warn]Active proxy list flushed in memory.[/warn]")
            target_file = Path(default_path) if default_path else global_proxies_file
            if target_file is not None and target_file.exists():
                if Confirm.ask(f"Also empty file {target_file} on disk?", default=False):
                    save_proxies_global(target_file, [])
                    console.print(f"[ok]Emptied {target_file}[/ok]")
                else:
                    console.print("[muted]File left untouched.[/muted]")
            pause()
            return [], default_path

        used_default = stripped == ""
        path_input = clean_path_input(raw_answer, default_path)
        p_path = Path(path_input)
        existed_before = p_path.exists()
        ensure_file(p_path)

        raw_list = _read_proxy_lines(p_path)
        if not raw_list:
            if not existed_before:
                console.print(f"[warn]Created empty file:[/warn] {p_path}")
            else:
                console.print(f"[warn]File is empty:[/warn] {p_path}")
            console.print(
                "[info]Add proxies inside that file or drag & drop a .txt file here (or type 'q' to cancel).[/info]"
            )
            retry = Prompt.ask("Drag a .txt file, press Enter to retry, or 'q' to cancel", default="").strip()
            if retry.lower() in {"q", "quit", "cancel", "b", "back"}:
                return current_proxies, str(p_path)
            if retry.lower() in {"f", "flush", "flush proxy list"}:
                return [], str(p_path)
            if retry:
                default_path = clean_path_input(retry, default_path)
                used_default = False
            continue

        if used_default:
            alive_raw = _filter_alive_raw(raw_list)
            loaded = alive_raw if alive_raw else raw_list
            console.print(f"[ok]Loaded {len(loaded)} proxies from {p_path.name} (file untouched)[/ok]")
            pause()
            return loaded, str(p_path)

        mode = Prompt.ask(
            "[bold]Mode[/bold] [muted](l=load, c=check, f=flush, b=back)[/muted]",
            default="c",
            show_default=False,
        ).strip().lower()

        if mode in {"b", "back"}:
            return current_proxies, str(p_path)

        if mode in {"f", "flush"}:
            if Confirm.ask(f"Also empty file {p_path} on disk?", default=False):
                save_proxies_global(p_path, [])
            return [], str(p_path)

        if mode == "l":
            alive_raw = _filter_alive_raw(raw_list)
            loaded = alive_raw if alive_raw else raw_list
            console.print(f"[ok]Loaded {len(loaded)} proxies from {p_path.name} (file untouched)[/ok]")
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

        alive_raw = [row["raw"] for row in details]
        return alive_raw, str(p_path)