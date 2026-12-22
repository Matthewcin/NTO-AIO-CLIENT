from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from rich.prompt import Confirm, Prompt

from notices_store import (
    SeenNotices,
    fetch_warnings,
    load_cache,
    load_warnings_cache,
    save_cache,
    save_warnings_cache,
)
from proxy_checker import check_proxies
from proxies_menu import ensure_file, handle_proxies_menu, save_proxies_global
from remote_loader import fetch_catalog, load_checker_from_raw
from runner_live import pick_default_file, prepare_checker_dirs, run_checker_live
from settings_store import load_settings, save_settings
from svb_logger import SvbDebuggerLog, ask_svb_combo, ask_threads_or_svb
from tls_manager import ensure_tls_gateway, stop_tls_gateway
from ui_views import ask_action, ask_checker_index, clean_path_input, console, pause, render_dashboard

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

CONFIG_DIR = BASE_DIR / "configs"
STATE_FILE = CONFIG_DIR / "state.json"
CACHE_FILE = CONFIG_DIR / "last_index.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
WARNINGS_CACHE_FILE = CONFIG_DIR / "last_warnings.json"
DEFAULT_PROXIES_FILE = CONFIG_DIR / "proxies.txt"
DEFAULT_BASE_URL = "https://nto-aio-backend.onrender.com/api/aio/checkers"
TLS_SCRIPT = BASE_DIR / "TLS.py"


def _is_svb_threads_request(threads: object, svb_mode: bool) -> bool:
    if svb_mode:
        return True
    return str(threads).strip() in {"001", "002"}


def _sort_checkers(items: list) -> list:
    return sorted(
        list(items or []),
        key=lambda it: (
            str(
                getattr(it, "name", None)
                or getattr(it, "title", None)
                or getattr(it, "filename", "")
            )
            .strip()
            .lower(),
            str(getattr(it, "filename", "")).strip().lower(),
        ),
    )


def _read_lines_clean(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [
        ln.strip()
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


def _load_global_proxies(last_proxies_path: str) -> list[str]:
    candidates: list[Path] = []
    if last_proxies_path:
        p = Path(last_proxies_path)
        if "_MEI" not in str(p) or p.exists():
            candidates.append(p)
    if DEFAULT_PROXIES_FILE not in candidates:
        candidates.append(DEFAULT_PROXIES_FILE)

    for candidate in candidates:
        lines = _read_lines_clean(candidate)
        if lines:
            return lines
    return []


def run_aio() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    ensure_file(DEFAULT_PROXIES_FILE)
    seen = SeenNotices(STATE_FILE)
    settings = load_settings(
        SETTINGS_FILE,
        DEFAULT_BASE_URL,
        str(DEFAULT_PROXIES_FILE),
        default_threads=10,
    )
    base_url = settings["base_url"]
    last_proxies = settings["last_proxies"]
    if "_MEI" in str(last_proxies) and not Path(last_proxies).exists():
        last_proxies = str(DEFAULT_PROXIES_FILE)
    last_threads = settings["last_threads"]

    notices, checkers = load_cache(CACHE_FILE, base_url)
    checkers = _sort_checkers(checkers)
    proxies: list[str] = _load_global_proxies(last_proxies)
    last_sync = "cached" if checkers else "pending"
    tls_proc: subprocess.Popen | None = None

    def sync() -> None:
        nonlocal notices, checkers, last_sync
        with console.status("[info]Syncing catalog...[/info]"):
            notices, checkers = fetch_catalog(base_url, "")
            checkers = _sort_checkers(checkers)
            last_sync = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        save_cache(CACHE_FILE, notices, checkers)
        for n in notices:
            seen.show_once(n, "global")
        try:
            global_warnings = fetch_warnings(base_url)
            save_warnings_cache(WARNINGS_CACHE_FILE, global_warnings)
        except Exception:
            global_warnings = load_warnings_cache(WARNINGS_CACHE_FILE)
        for w in global_warnings:
            seen.show_limited(w, "global", max_views=3)

    try:
        sync()
    except Exception as exc:
        console.print(f"[warn]Sync warning:[/warn] {exc}")
        if checkers:
            pause("Loaded cache. Press Enter")

    try:
        while True:
            render_dashboard(checkers, last_sync, len(proxies))
            action = ask_action()

            if action == "q":
                break
            if action == "s":
                try:
                    sync()
                except Exception as exc:
                    console.print(f"[err]Sync failed:[/err] {exc}")
                    pause()
                continue
            if action == "u":
                new_url = Prompt.ask("API URL", default=base_url).strip()
                if new_url:
                    base_url = new_url
                    save_settings(SETTINGS_FILE, base_url, last_proxies, last_threads)
                try:
                    sync()
                except Exception as exc:
                    console.print(f"[err]Sync failed:[/err] {exc}")
                    pause()
                continue
            if action == "p":
                new_proxies, last_proxies = handle_proxies_menu(
                    proxies,
                    last_proxies,
                    global_proxies_file=DEFAULT_PROXIES_FILE,
                )
                if new_proxies:
                    proxies = new_proxies
                    save_proxies_global(DEFAULT_PROXIES_FILE, proxies)
                save_settings(SETTINGS_FILE, base_url, last_proxies, last_threads)
                continue

            if not checkers:
                console.print("[warn]Catalog is empty. Sync first.[/warn]")
                pause()
                continue

            idx = ask_checker_index(checkers)
            if not (0 <= idx < len(checkers)):
                console.print("[err]Out of range.[/err]")
                pause()
                continue

            item = checkers[idx]
            seen.show_once(item.notice, item.filename)

            try:
                with console.status(f"[info]Loading {item.filename}...[/info]"):
                    mod = load_checker_from_raw(item, "")
            except Exception as exc:
                console.print(f"[err]Load failed:[/err] {type(exc).__name__}")
                pause()
                continue

            check_fn = getattr(mod, "check_one", None)
            if not callable(check_fn):
                console.print(f"[err]{item.filename} is missing check_one(item, ctx).[/err]")
                pause()
                continue

            meta = getattr(mod, "META", {})
            slug = meta.get("slug") or item.filename.removesuffix(".py")
            tls_active = bool(meta.get("tls_enabled", item.tls_enabled))
            cfg_dir, res_dir, log_dir = prepare_checker_dirs(BASE_DIR, CONFIG_DIR, slug)

            default_proxy_file = pick_default_file(CONFIG_DIR, cfg_dir, "proxies.txt")
            if not proxies and Path(default_proxy_file).exists():
                raw_local = _read_lines_clean(Path(default_proxy_file))
                if raw_local and Confirm.ask(f"Load {default_proxy_file}?", default=True):
                    with console.status("[info]Checking proxies...[/info]"):
                        checked = check_proxies(raw_local)
                    proxies = checked if checked else raw_local
                    save_proxies_global(DEFAULT_PROXIES_FILE, proxies)

            threads, svb_mode = ask_threads_or_svb(last_threads)
            debug_enabled = _is_svb_threads_request(threads, svb_mode)

            if debug_enabled:
                single_combo = ask_svb_combo()
                proxy = proxies[0] if proxies else None
                dbg = SvbDebuggerLog(combo=single_combo, checker_name=slug)
                dbg.block("Init")
                dbg.parsed("Proxy", proxy or "DIRECT")
                dbg.parsed("TLS_ACTIVE", "ON" if tls_active else "OFF")

                if tls_active:
                    dbg.block("TLS_Gateway")
                    try:
                        with console.status("[info]Starting TLS gateway...[/info]"):
                            tls_proc = ensure_tls_gateway(TLS_SCRIPT, tls_proc)
                        dbg.parsed("TLS_GATEWAY", "UP")
                    except Exception as exc:
                        dbg.parsed("TLS_GATEWAY_ERROR", f"{type(exc).__name__}: {exc}")
                        report = dbg.finalize("error", f"TLS gateway failed: {exc}")
                        out_file = dbg.save(log_dir / "svb_debugger.log")
                        console.print(f"[err]TLS gateway failed:[/err] {exc}")
                        console.print(report, highlight=False, markup=False)
                        console.print(f"[ok]Saved:[/ok] {out_file}")
                        pause()
                        continue

                ctx_cls = getattr(mod, "RunContext", None)
                ctx = None
                if ctx_cls is not None:
                    try:
                        ctx = ctx_cls(proxy=proxy, tls_enabled=tls_active, debug=True)
                    except TypeError:
                        ctx = ctx_cls()
                    try:
                        setattr(ctx, "trace_cb", dbg.record)
                    except Exception:
                        pass

                try:
                    status, detail = check_fn(single_combo, ctx)
                except Exception as exc:
                    status = "error"
                    detail = f"{type(exc).__name__}: {exc}"

                if len(dbg.chunks) <= 3:
                    dbg.parsed("Detail", detail)

                report = dbg.finalize(status, detail)
                out_file = dbg.save(log_dir / "svb_debugger.log")
                console.print(report, highlight=False, markup=False)
                console.print(f"[ok]Saved:[/ok] {out_file}")
                pause("Press Enter to return")
                continue

            last_threads = int(threads)
            save_settings(SETTINGS_FILE, base_url, last_proxies, last_threads)

            default_combo = pick_default_file(CONFIG_DIR, cfg_dir, "combo.txt")
            lines: list[str] = []
            combo_path = Path(default_combo)

            while True:
                raw_combo = Prompt.ask("Combo file", default=str(combo_path))
                combo_input = clean_path_input(raw_combo, str(combo_path))
                combo_path = Path(combo_input)
                existed_before = combo_path.exists()
                ensure_file(combo_path)

                lines = _read_lines_clean(combo_path)
                if lines:
                    break

                if not existed_before:
                    console.print(f"[warn]Created empty combo file:[/warn] {combo_path}")
                else:
                    console.print(f"[warn]Combo file is empty:[/warn] {combo_path}")
                console.print(
                    "[info]Add combos inside that file or drag & drop a .txt file here (or type 'q' to cancel).[/info]"
                )
                retry = Prompt.ask(
                    "Drag a .txt file, press Enter to retry, or 'q' to cancel",
                    default="",
                ).strip()
                if retry.lower() in {"q", "quit", "cancel"}:
                    lines = []
                    break
                if retry:
                    combo_path = Path(clean_path_input(retry, str(combo_path)))

            if not lines:
                pause()
                continue

            if tls_active:
                try:
                    with console.status("[info]Starting TLS gateway...[/info]"):
                        tls_proc = ensure_tls_gateway(TLS_SCRIPT, tls_proc)
                except Exception as exc:
                    console.print(f"[err]TLS gateway failed:[/err] {exc}")
                    pause()
                    continue

            hits, customs = run_checker_live(
                slug=slug,
                lines=lines,
                proxies=proxies,
                threads=int(threads),
                tls_active=tls_active,
                debug=False,
                ctx_cls=getattr(mod, "RunContext", None),
                check_fn=check_fn,
                hits_file=res_dir / "hits.txt",
                custom_file=res_dir / "custom.txt",
                debug_file=log_dir / "debug.log",
                tocheck_file=log_dir / "tocheck.log",
                checkpoint_file=log_dir / "runner_state.json",
                timeout=15,
            )
            console.print(f"[ok]Done. Hits: {hits} | Custom: {customs}[/ok] | [cyan]{res_dir}[/cyan]")
            pause("Press Enter to return")
    finally:
        stop_tls_gateway(tls_proc)


if __name__ == "__main__":
    run_aio()