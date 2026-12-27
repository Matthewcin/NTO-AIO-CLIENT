from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import ssl
import time
import urllib.error
import urllib.request

from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

try:
    import certifi
except Exception:
    certifi = None

RAM_CRITICAL_MB = 1500


@dataclass
class SystemProfile:
    cpu_cores: int
    ram_free_mb: int | None
    latency_ms: float | None
    down_mbps_est: float | None
    tier: str
    checked_at: str = ""
    ping_status: str = ""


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


def get_ram_free_mb() -> int | None:
    try:
        import psutil  # opcional

        return int(psutil.virtual_memory().available // (1024 * 1024))
    except Exception:
        pass
    if os.name == "nt":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullAvailPhys // (1024 * 1024))
        except Exception:
            return None
    return None


def _measure_latency_ms(
    urls: tuple[str, ...] = (
        "https://cp.cloudflare.com/generate_204",
        "https://connectivitycheck.gstatic.com/generate_204",
        "https://1.1.1.1/cdn-cgi/trace",
    ),
    timeout: float = 2.0,
) -> tuple[float | None, str]:
    op = _opener()
    last_err = "no_probe"
    for url in urls:
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(
                url,
                method="HEAD",
                headers={"User-Agent": "VirusAIO-Probe/1.0"},
            )
            with op.open(req, timeout=timeout) as resp:
                resp.read(0)
            return round((time.monotonic() - t0) * 1000.0, 1), "ok"
        except urllib.error.HTTPError as exc:
            last_err = f"HEAD:{url}:HTTP_{exc.code}"
            if exc.code not in (403, 405, 501):
                continue
        except Exception as exc:
            last_err = f"HEAD:{url}:{type(exc).__name__}"

        t0 = time.monotonic()
        try:
            req = urllib.request.Request(
                url,
                method="GET",
                headers={"Range": "bytes=0-1023", "User-Agent": "VirusAIO-Probe/1.0"},
            )
            with op.open(req, timeout=timeout) as resp:
                resp.read(1024)
            return round((time.monotonic() - t0) * 1000.0, 1), "ok_get"
        except Exception as exc:
            last_err = f"GET:{url}:{type(exc).__name__}"
    return None, last_err


def _measure_download_mbps(
    urls: tuple[str, ...] = (
        "https://speed.cloudflare.com/__down?bytes=524288",
        "https://proof.ovh.net/files/1Mb.dat",
    ),
    max_bytes: int = 524_288,
    min_bytes: int = 262_144,
    timeout: float = 3.0,
) -> float | None:
    op = _opener()
    for url in urls:
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(
                url,
                method="GET",
                headers={
                    "Range": f"bytes=0-{max_bytes - 1}",
                    "User-Agent": "VirusAIO-Probe/1.0",
                },
            )
            with op.open(req, timeout=timeout) as resp:
                data = resp.read(max_bytes)
            elapsed = max(time.monotonic() - t0, 1e-4)
            if len(data) < min_bytes:
                continue
            return round((len(data) * 8) / (elapsed * 1_000_000), 2)
        except Exception:
            continue
    return None


def _compute_tier(
    cores: int,
    ram_free: int | None,
    latency_ms: float | None,
    mbps: float | None,
) -> str:
    score = cores * 2
    if ram_free is not None:
        if ram_free < RAM_CRITICAL_MB:
            score -= 6
        elif ram_free < 4000:
            score -= 2
        elif ram_free >= 8000:
            score += 4
    if latency_ms is not None:
        if latency_ms > 450:
            score -= 4
        elif latency_ms > 200:
            score -= 2
        elif latency_ms < 80:
            score += 3
    if mbps is not None and mbps >= 100:
        score += 2

    if score >= 18:
        return "high"
    if score >= 8:
        return "medium"
    return "low"


def detect_system_profile(probe_network: bool = True) -> SystemProfile:
    cores = max(1, int(os.cpu_count() or 4))
    ram_free = get_ram_free_mb()
    if probe_network:
        latency_ms, ping_status = _measure_latency_ms()
        mbps = _measure_download_mbps()
    else:
        latency_ms, ping_status, mbps = None, "disabled", None
    tier = _compute_tier(cores, ram_free, latency_ms, mbps)
    return SystemProfile(
        cpu_cores=cores,
        ram_free_mb=ram_free,
        latency_ms=latency_ms,
        down_mbps_est=mbps,
        tier=tier,
        checked_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        ping_status=ping_status,
    )


def _save_profile_log(profile: SystemProfile, state_file: Path, log_file: Path | None) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(profile), indent=2), encoding="utf-8")
    tmp.replace(state_file)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        line = (
            f"[{profile.checked_at}] tier={profile.tier} cpu={profile.cpu_cores} "
            f"ram_free_mb={profile.ram_free_mb} latency_ms={profile.latency_ms} "
            f"down_mbps={profile.down_mbps_est} ping_status={profile.ping_status}\n"
        )
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(line)


def _load_profile(state_file: Path) -> SystemProfile | None:
    if not state_file.exists():
        return None
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        return SystemProfile(
            cpu_cores=max(1, int(data.get("cpu_cores") or os.cpu_count() or 4)),
            ram_free_mb=data.get("ram_free_mb"),
            latency_ms=data.get("latency_ms"),
            down_mbps_est=data.get("down_mbps_est"),
            tier=str(data.get("tier") or "medium"),
            checked_at=str(data.get("checked_at") or ""),
            ping_status=str(data.get("ping_status") or ""),
        )
    except Exception:
        return None


def get_profile_for_checker(
    runtime_dir: Path,
    log_dir: Path | None = None,
    *,
    force_refresh: bool = False,
    ram_critical_mb: int = RAM_CRITICAL_MB,
    probe_network: bool = True,
) -> tuple[SystemProfile, bool]:
    """Devuelve (profile, ram_rechecked). Mide una sola vez y solo re-consulta RAM si es crítica."""
    state_file = Path(runtime_dir) / "hw_profile.json"
    log_file = (Path(log_dir) / "hw_advisor.log") if log_dir is not None else None

    if not force_refresh:
        saved = _load_profile(state_file)
        if saved is not None:
            if saved.ram_free_mb is None or saved.ram_free_mb < ram_critical_mb:
                saved.ram_free_mb = get_ram_free_mb()
                saved.tier = _compute_tier(
                    saved.cpu_cores,
                    saved.ram_free_mb,
                    saved.latency_ms,
                    saved.down_mbps_est,
                )
                _save_profile_log(saved, state_file, log_file)
                return saved, True
            return saved, False

    fresh = detect_system_profile(probe_network=probe_network)
    _save_profile_log(fresh, state_file, log_file)
    return fresh, True


def recommend_threads(profile: SystemProfile, tls_enabled: bool = True) -> dict[str, int]:
    base_pool = {
        "low": 32,
        "medium": 64,
        "high": 110,
    }[profile.tier]

    if profile.latency_ms is not None and profile.latency_ms > 400:
        base_pool = int(base_pool * 0.70)
    if profile.down_mbps_est is not None and profile.down_mbps_est < 10:
        base_pool = int(base_pool * 0.85)
    if profile.ram_free_mb is not None and profile.ram_free_mb < RAM_CRITICAL_MB:
        base_pool = int(base_pool * 0.65)
    if tls_enabled:
        base_pool = int(base_pool * 0.70)

    def _for_instances(count: int, per_cap: int) -> int:
        share = max(2, base_pool // count)
        return max(2, min(per_cap, share))

    return {
        "1x_single": _for_instances(1, 50 if tls_enabled else 80),
        "2x_split": _for_instances(2, 30 if tls_enabled else 45),
        "4x_quad": _for_instances(4, 16 if tls_enabled else 25),
    }


def render_thread_advice_panel(
    profile: SystemProfile,
    rec: dict[str, int],
    *,
    tls_enabled: bool = True,
    ram_rechecked: bool = False,
) -> Panel:
    level_label = {
        "low": "Tight / Slow",
        "medium": "Balanced",
        "high": "Strong",
    }.get(profile.tier, "Balanced")

    t1 = int(rec.get("1x_single", 16))
    t2 = int(rec.get("2x_split", 8))
    t4 = int(rec.get("4x_quad", 4))

    ram_txt = f"{profile.ram_free_mb} MB free" if profile.ram_free_mb is not None else "RAM N/A"
    lat_txt = f"{profile.latency_ms} ms ping" if profile.latency_ms is not None else "ping N/A"
    spd_txt = f"{profile.down_mbps_est} Mbps" if profile.down_mbps_est is not None else "speed N/A"
    tls_txt = "TLS ON" if tls_enabled else "TLS OFF"

    summary = Text.from_markup(
        f"[bold white]Rating:[/bold white] {level_label} "
        f"[dim]({profile.cpu_cores} cores, {ram_txt}, {lat_txt}, {spd_txt}, {tls_txt})[/dim]\n"
        f"[bold cyan]Recommended:[/bold cyan] "
        f"[bold green]{t1}[/bold green] threads for 1 checker, "
        f"[bold green]{t2}[/bold green] for 2 checkers, "
        f"[bold green]{t4}[/bold green] for 4 checkers."
    )

    tbl = Table(expand=True, show_header=True, header_style="bold cyan", box=None, pad_edge=False)
    tbl.add_column("Load", style="bold", width=14)
    tbl.add_column("Threads", justify="center", style="bold green", width=12)
    tbl.add_column("Rule", style="dim")

    tbl.add_row("1 checker", f"{t1} threads", "Best safe speed")
    tbl.add_row("2 checkers", f"{t2} threads", "Split total budget")
    tbl.add_row("4 checkers", f"{t4} threads", "Keep TLS stable")

    footer_parts = [
        "Going above recommendation can cause errors.",
        "If ERROR/BAN spikes, lower threads a little bit.",
    ]
    if ram_rechecked and (profile.ram_free_mb is None or profile.ram_free_mb < RAM_CRITICAL_MB):
        footer_parts.append("Low RAM was re-checked.")

    body = Group(
        summary,
        Text(""),
        tbl,
        Text(""),
        Text(" ".join(footer_parts), style="dim"),
    )
    return Panel(
        body,
        title=f"[bold cyan]Thread Advice — {level_label}[/bold cyan]",
        border_style="bright_blue",
    )