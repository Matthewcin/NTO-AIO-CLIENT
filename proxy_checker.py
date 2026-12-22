from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import socket
import urllib.parse


def normalize_proxy(raw: str, default_scheme: str = "http") -> str | None:
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    if "://" in line:
        parsed = urllib.parse.urlparse(line)
        if not parsed.hostname or not parsed.port:
            return None
        return line
    parts = line.split(":")
    if len(parts) == 2:
        host, port = parts
        return f"{default_scheme}://{host}:{port}"
    if len(parts) == 4:
        host, port, user, pwd = parts
        return f"{default_scheme}://{user}:{pwd}@{host}:{port}"
    return None


def _probe_tcp(proxy_url: str, timeout: float = 3.0) -> str | None:
    parsed = urllib.parse.urlparse(proxy_url)
    host = parsed.hostname
    port = parsed.port
    if not host or not port:
        return None
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return proxy_url
    except OSError:
        return None


def check_proxies(
    raw_list: list[str],
    workers: int = 32,
    timeout: float = 3.0,
    default_scheme: str = "http",
) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_list:
        url = normalize_proxy(raw, default_scheme=default_scheme)
        if url and url not in seen:
            seen.add(url)
            normalized.append(url)

    if not normalized:
        return []

    alive: list[str] = []
    with ThreadPoolExecutor(max_workers=min(workers, len(normalized))) as pool:
        futures = [pool.submit(_probe_tcp, url, timeout) for url in normalized]
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                alive.append(res)

    order = {url: i for i, url in enumerate(normalized)}
    alive.sort(key=lambda u: order.get(u, 0))
    return alive