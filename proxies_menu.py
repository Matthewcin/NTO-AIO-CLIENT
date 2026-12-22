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


def save_proxies_global(proxies_file: Path, proxies: list[str]) -> Path:
    proxies_file.parent.mkdir(parents=True, exist_ok=True)
    cleaned = [p.strip() for p in proxies if p and p.strip()]
    proxies_file.write_text("\n".join(cleaned) + ("\n" if cleaned else ""), encoding="utf-8")
    return proxies_file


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


def _read_proxy_lines(path: Path) -> list[str]:
    return [
        ln.strip()
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


def handle_proxies_menu(
    current_proxies: list[str],
    last_path: str,
    global_proxies_file: Path | None = None,
) -> tuple[list[str], str]:
    default_path = str(Path(last_path)) if last_path else "configs/proxies.txt"

    while True:
        raw_answer = Prompt.ask("Proxies file", default=default_path)
        used_default = raw_answer.strip() == ""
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
            if retry.lower() in {"q", "quit", "cancel"}:
                return current_proxies, str(p_path)
            if retry:
                default_path = clean_path_input(retry, default_path)
                used_default = False
            continue

        if used_default:
            alive = check_proxies(raw_list)
            loaded = alive if alive else raw_list
            save_proxies_global(p_path, loaded)
            if global_proxies_file is not None and global_proxies_file.resolve() != p_path.resolve():
                save_proxies_global(global_proxies_file, loaded)
            console.print(f"[ok]Loaded {len(loaded)} proxies directly from {p_path.name}[/ok]")
            pause()
            return loaded, str(p_path)

        mode = Prompt.ask(
            "[bold]Mode[/bold] [muted](l=load, c=check)[/muted]",
            default="c",
            show_default=False,
        ).strip().lower()

        if mode == "l":
            alive = check_proxies(raw_list)
            loaded = alive if alive else raw_list
            save_proxies_global(p_path, loaded)
            if global_proxies_file is not None and global_proxies_file.resolve() != p_path.resolve():
                save_proxies_global(global_proxies_file, loaded)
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

        alive_list = [row["raw"] for row in details]
        save_proxies_global(p_path, alive_list)
        if global_proxies_file is not None and global_proxies_file.resolve() != p_path.resolve():
            save_proxies_global(global_proxies_file, alive_list)
        return alive_list, str(p_path)