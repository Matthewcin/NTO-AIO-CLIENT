from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import subprocess


from rich.prompt import Confirm, IntPrompt, Prompt

from notices_store import (
    SeenNotices,
    fetch_warnings,
    load_cache,
    load_warnings_cache,
    save_cache,
    save_warnings_cache,
)
from proxy_checker import check_proxies
from proxies_menu import ensure_file, handle_proxies_menu
from remote_loader import fetch_catalog, load_checker_from_raw
from runner_live import pick_default_file, prepare_checker_dirs, run_checker_live
from tls_manager import ensure_tls_gateway, stop_tls_gateway
from ui_views import ask_action, ask_checker_index, clean_path_input, console, pause, render_dashboard
from settings_store import load_settings, save_settings
from svb_logger import SvbDebuggerLog, ask_svb_combo, ask_threads_or_svb

BASE_DIR = Path(__file__).resolve().parent
CONFIG_DIR = BASE_DIR / "configs"
STATE_FILE = CONFIG_DIR / "state.json"
CACHE_FILE = CONFIG_DIR / "last_index.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
WARNINGS_CACHE_FILE = CONFIG_DIR / "last_warnings.json"
DEFAULT_PROXIES_FILE = CONFIG_DIR / "proxies.txt"
DEFAULT_BASE_URL = "https://nto-aio-backend.onrender.com/api/aio/checkers"
TLS_SCRIPT = BASE_DIR / "TLS.py"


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
    last_threads = settings["last_threads"]
    notices, checkers = load_cache(CACHE_FILE, base_url)
    proxies: list[str] = []
    last_sync = "cached" if checkers else "pending"
    tls_proc: subprocess.Popen | None = None

    def sync() -> None:
        nonlocal notices, checkers, last_sync
        with console.status("[info]Syncing catalog...[/info]"):
            notices, checkers = fetch_catalog(base_url, "")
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
                proxies, last_proxies = handle_proxies_menu(proxies, last_proxies)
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
                raw_local = [
                    ln.strip()
                    for ln in Path(default_proxy_file).read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ]
                if raw_local and Confirm.ask(f"Load {default_proxy_file}?", default=True):
                    with console.status("[info]Checking proxies...[/info]"):
                        proxies = check_proxies(raw_local)

            threads, svb_mode = ask_threads_or_svb(last_threads)

            if svb_mode:
                single_combo = ask_svb_combo()
                if tls_active:
                    try:
                        with console.status("[info]Starting TLS gateway...[/info]"):
                            tls_proc = ensure_tls_gateway(TLS_SCRIPT, tls_proc)
                    except Exception as exc:
                        console.print(f"[err]TLS gateway failed:[/err] {exc}")
                        pause()
                        continue

                proxy = proxies[0] if proxies else None
                dbg = SvbDebuggerLog(combo=single_combo, checker_name=slug)
                dbg.block("Init")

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

                if len(dbg.chunks) <= 1:
                    dbg.parsed("Proxy", proxy or "DIRECT")
                    dbg.parsed("TLS", "ON" if tls_active else "OFF")
                    dbg.parsed("Detail", detail)

                report = dbg.finalize(status, detail)
                out_file = dbg.save(log_dir / "svb_debugger.log")
                console.print(report, highlight=False, markup=False)
                console.print(f"[ok]Saved:[/ok] {out_file}")
                pause("Press Enter to return")
                continue

            last_threads = threads
            save_settings(SETTINGS_FILE, base_url, last_proxies, last_threads)

            default_combo = pick_default_file(CONFIG_DIR, cfg_dir, "combo.txt")
            combo_input = clean_path_input(Prompt.ask("Combo file", default=default_combo), default_combo)
            combo_path = Path(combo_input)
            if not combo_path.exists():
                ensure_file(combo_path)
                console.print(f"[warn]Created empty combo file:[/warn] {combo_path}")
                pause()
                continue

            debug = Confirm.ask("Debug log?", default=False)

            if tls_active:
                try:
                    with console.status("[info]Starting TLS gateway...[/info]"):
                        tls_proc = ensure_tls_gateway(TLS_SCRIPT, tls_proc)
                except Exception as exc:
                    console.print(f"[err]TLS gateway failed:[/err] {exc}")
                    pause()
                    continue

            lines = [ln.strip() for ln in combo_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            hits, customs = run_checker_live(
                slug=slug,
                lines=lines,
                proxies=proxies,
                threads=threads,
                tls_active=tls_active,
                debug=debug,
                ctx_cls=getattr(mod, "RunContext", None),
                check_fn=check_fn,
                hits_file=res_dir / "hits.txt",
                custom_file=res_dir / "custom.txt",
                debug_file=log_dir / "debug.log",
                timeout=15,
            )
            console.print(f"[ok]Done. Hits: {hits} | Custom: {customs}[/ok] | [cyan]{res_dir}[/cyan]")
            pause("Press Enter to return")
    finally:
        stop_tls_gateway(tls_proc)


if __name__ == "__main__":
    run_aio()