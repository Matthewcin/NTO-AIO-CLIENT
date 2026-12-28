from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from rich.prompt import Confirm, Prompt

from combolist_menu import (
    count_combolist_lines,
    ensure_combolist_dir,
    handle_combolist_menu,
    normalize_loaded_combolists,
    pick_combolist_for_run,
)
from hw_advisor import (
    get_profile_for_checker,
    recommend_threads,
    render_thread_advice_panel,
)
from local_loader import discover_local_checkers, ensure_local_checkers_dir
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
from settings_store import load_settings, save_settings
from svb_logger import SvbDebuggerLog, ask_svb_combo, ask_threads_or_svb
from tls_manager import ensure_tls_gateway, stop_tls_gateway
from ui_views import (
    ask_action,
    ask_checker_index,
    clean_path_input,
    console,
    pause,
    render_dashboard,
)

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

CONFIG_DIR = BASE_DIR / "configs"
COMBOLIST_DIR = BASE_DIR / "combolist"
CHECKERS_DIR = BASE_DIR / "checkers"
RUNTIME_DIR = Path(tempfile.gettempdir()) / "virusnto_aio_runtime"
STATE_FILE = RUNTIME_DIR / "state.json"
CACHE_FILE = RUNTIME_DIR / "last_index.json"
WARNINGS_CACHE_FILE = RUNTIME_DIR / "last_warnings.json"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
DEFAULT_PROXIES_FILE = BASE_DIR / "proxies.txt"
DEFAULT_BASE_URL = "https://nto-aio-backend.onrender.com/api/aio/checkers"
TLS_SCRIPT = BASE_DIR / "TLS.py"


def _clear_screen() -> None:
    try:
        console.clear()
    except Exception:
        pass
    if os.name == "nt":
        os.system("cls")


def _is_back_token(value: str) -> bool:
    return value.strip().lower() in {"b", "back", "0"}


def _is_cancel_combo_token(value: str) -> bool:
    return value.strip().lower() in {"b", "back", "q", "quit", "cancel"}


def _is_svb_threads_request(threads: object, svb_mode: bool) -> bool:
    if svb_mode:
        return True
    return str(threads).strip() in {"001", "002"}


def _sanitize_slug(raw: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", str(raw or "checker").strip())
    return cleaned.strip(" ._") or "checker"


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


def _merge_checkers(remote_items: list, local_items: list) -> list:
    local_by_file = {
        str(getattr(it, "filename", "")).strip().lower(): it
        for it in (local_items or [])
    }
    merged = []
    for it in (remote_items or []):
        fname = str(getattr(it, "filename", "")).strip().lower()
        if fname in local_by_file:
            continue
        merged.append(it)
    merged.extend(local_items or [])
    return _sort_checkers(merged)


def _read_lines_clean(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [
        ln.strip()
        for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines()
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


def _ask_proxy_mode(loaded_count: int, default_mode: str = "auto") -> str | None:
    console.print(
        f"[info]Proxies for this run[/info] (loaded: {loaded_count}): "
        "[bold]a[/bold]=auto  •  [bold]1[/bold]=ON  •  [bold]0[/bold]=OFF (direct)  •  [bold]b[/bold]=back"
    )
    while True:
        try:
            raw = Prompt.ask("Proxy mode", default=default_mode).strip().lower()
        except KeyboardInterrupt:
            return None
        if raw in {"b", "back"}:
            return None
        if raw in {"a", "auto"}:
            return "auto"
        if raw in {"1", "on", "y", "yes", "true"}:
            return "on"
        if raw in {"0", "off", "n", "no", "false"}:
            return "off"
        console.print("[warn]Use a (auto), 1 (ON), 0 (OFF), or b (back).[/warn]")


def _cleanup_empty_checker_config_dir(cfg_dir: Path) -> None:
    if cfg_dir == CONFIG_DIR or not cfg_dir.exists() or not cfg_dir.is_dir():
        return
    try:
        if not any(cfg_dir.iterdir()):
            cfg_dir.rmdir()
    except Exception:
        pass


def _maybe_run_auto_update() -> None:
    if not getattr(sys, "frozen", False):
        return
    try:
        from rich.progress import Progress
        from updater import check_for_update, download_update, launch_swap_and_exit

        with console.status("[info]Checking for updates...[/info]"):
            upd = check_for_update()
        if upd is None:
            return
        console.print(f"[ok]Update available:[/ok] v{upd.version}")
        if upd.notes:
            console.print(f"[dim]{upd.notes}[/dim]")
        if not Confirm.ask("Download and install now?", default=True):
            return
        with Progress() as progress:
            progress.add_task("Downloading update...", total=None)
            staged = download_update(upd, RUNTIME_DIR)
        console.print("[info]Restarting to apply update...[/info]")
        launch_swap_and_exit(staged)
    except SystemExit:
        raise
    except Exception as exc:
        console.print(f"[warn]Update check skipped:[/warn] {type(exc).__name__}: {exc}")


def run_aio() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    ensure_combolist_dir(COMBOLIST_DIR)
    ensure_local_checkers_dir(CHECKERS_DIR)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    ensure_file(DEFAULT_PROXIES_FILE)

    _maybe_run_auto_update()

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
    loaded_combolists: list[str] = normalize_loaded_combolists(
        settings.get("loaded_combolists")
    )

    notices, remote_checkers = load_cache(CACHE_FILE, base_url)
    local_checkers = discover_local_checkers(CHECKERS_DIR)
    checkers = _merge_checkers(remote_checkers, local_checkers)
    proxies: list[str] = _load_global_proxies(last_proxies)
    active_combolist: str | None = None
    last_sync = "cached" if remote_checkers else ("local" if local_checkers else "pending")
    tls_proc: subprocess.Popen | None = None

    def persist_settings() -> None:
        save_settings(
            SETTINGS_FILE,
            base_url,
            last_proxies,
            last_threads,
            loaded_combolists=loaded_combolists,
        )

    def sync() -> None:
        nonlocal notices, remote_checkers, checkers, last_sync
        with console.status("[info]Syncing catalog...[/info]"):
            notices, remote_checkers = fetch_catalog(base_url, "")
            local_now = discover_local_checkers(CHECKERS_DIR)
            checkers = _merge_checkers(remote_checkers, local_now)
            last_sync = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        save_cache(CACHE_FILE, notices, remote_checkers)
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
    except KeyboardInterrupt:
        console.print("[ok]Thanks for Using VirusAIO :)[/ok]")
        return
    except Exception as exc:
        console.print(f"[warn]Sync warning:[/warn] {exc}")
        checkers = _merge_checkers(remote_checkers, discover_local_checkers(CHECKERS_DIR))
        if checkers:
            pause("Loaded cache/local. Press Enter")

    try:
        while True:
            _clear_screen()
            checkers = _merge_checkers(remote_checkers, discover_local_checkers(CHECKERS_DIR))
            combo_lines = 0
            if active_combolist and Path(active_combolist).exists():
                combo_lines = count_combolist_lines(Path(active_combolist))
            else:
                active_combolist = None
            render_dashboard(
                checkers,
                last_sync,
                len(proxies),
                active_combolist=active_combolist,
                combolist_lines=combo_lines,
                loaded_combolists_count=len(loaded_combolists),
            )
            try:
                action = ask_action()
            except KeyboardInterrupt:
                break

            if action == "q":
                break
            if action == "w":
                active_combolist, loaded_combolists = handle_combolist_menu(
                    COMBOLIST_DIR,
                    active_combolist,
                    loaded_combolists=loaded_combolists,
                )
                persist_settings()
                continue
            if action == "s":
                try:
                    sync()
                except KeyboardInterrupt:
                    break
                except Exception as exc:
                    console.print(f"[err]Sync failed:[/err] {exc}")
                    pause()
                continue
            if action == "u":
                try:
                    new_url = Prompt.ask(
                        "API URL (or 'b' to go back)", default=base_url
                    ).strip()
                except KeyboardInterrupt:
                    continue
                if _is_back_token(new_url):
                    continue
                if new_url:
                    base_url = new_url
                    persist_settings()
                try:
                    sync()
                except KeyboardInterrupt:
                    break
                except Exception as exc:
                    console.print(f"[err]Sync failed:[/err] {exc}")
                    pause()
                continue
            if action == "p":
                try:
                    new_proxies, last_proxies = handle_proxies_menu(
                        proxies,
                        last_proxies,
                        global_proxies_file=DEFAULT_PROXIES_FILE,
                    )
                except KeyboardInterrupt:
                    continue
                proxies = new_proxies
                persist_settings()
                continue

            if not checkers:
                console.print("[warn]Catalog is empty. Sync first.[/warn]")
                pause()
                continue

            try:
                idx = ask_checker_index(checkers)
            except KeyboardInterrupt:
                continue
            if idx is None or idx < 0:
                continue
            if not (0 <= idx < len(checkers)):
                console.print("[err]Out of range.[/err]")
                pause()
                continue

            item = checkers[idx]
            if not getattr(item, "is_local", False):
                seen.show_once(item.notice, item.filename)

            try:
                with console.status(f"[info]Loading {item.filename}...[/info]"):
                    mod = load_checker_from_raw(item, "")
            except Exception as exc:
                console.print(f"[err]Load failed:[/err] {type(exc).__name__}: {exc}")
                pause()
                continue

            check_fn = getattr(mod, "check_one", None)
            if not callable(check_fn):
                console.print(
                    f"[err]{item.filename} is missing check_one(item, ctx).[/err]"
                )
                pause()
                continue

            meta = getattr(mod, "META", {})
            raw_slug = meta.get("slug") or item.filename.removesuffix(".py")
            slug = _sanitize_slug(raw_slug)
            tls_active = bool(meta.get("tls_enabled", item.tls_enabled))
            cfg_dir, res_dir, log_dir = prepare_checker_dirs(BASE_DIR, CONFIG_DIR, slug)
            _cleanup_empty_checker_config_dir(cfg_dir)

            try:
                profile, ram_rechecked = get_profile_for_checker(RUNTIME_DIR, log_dir)
                rec = recommend_threads(profile, tls_enabled=tls_active)
                console.print(
                    render_thread_advice_panel(
                        profile,
                        rec,
                        tls_enabled=tls_active,
                        ram_rechecked=ram_rechecked,
                    )
                )
                console.print(f"[dim]HW log: {log_dir / 'hw_advisor.log'}[/dim]")
            except Exception as exc:
                console.print(f"[warn]HW advisor skipped:[/warn] {type(exc).__name__}: {exc}")

            proxy_mode = _ask_proxy_mode(len(proxies), default_mode="auto")
            if proxy_mode is None:
                continue

            run_proxies: list[str]
            if proxy_mode == "off":
                if tls_active:
                    console.print(
                        f"[warn]TLS is ON for {item.name}:[/warn] running without proxies can cause blocks or 429."
                    )
                    try:
                        if not Confirm.ask("Continue without proxies?", default=False):
                            continue
                    except KeyboardInterrupt:
                        continue
                run_proxies = []
            else:
                need_proxies = (proxy_mode == "on") or (tls_active and len(proxies) < 1)
                if need_proxies and len(proxies) < 1:
                    default_proxy_file = pick_default_file(
                        CONFIG_DIR, CONFIG_DIR, "proxies.txt"
                    )
                    raw_local = (
                        _read_lines_clean(Path(default_proxy_file))
                        if Path(default_proxy_file).exists()
                        else []
                    )
                    console.print(
                        f"[warn]Proxies required for {item.name}:[/warn] you need at least [bold]1 proxy[/bold] loaded."
                    )
                    try:
                        if raw_local and Confirm.ask(
                            f"Load {len(raw_local)} proxy(ies) from {default_proxy_file}?",
                            default=True,
                        ):
                            with console.status("[info]Checking proxies...[/info]"):
                                checked = check_proxies(raw_local)
                            proxies = checked if checked else raw_local
                            persist_settings()
                        elif Confirm.ask("Open Proxies menu now?", default=True):
                            new_proxies, last_proxies = handle_proxies_menu(
                                proxies,
                                last_proxies,
                                global_proxies_file=DEFAULT_PROXIES_FILE,
                            )
                            proxies = new_proxies
                            persist_settings()
                    except KeyboardInterrupt:
                        continue
                    if len(proxies) < 1:
                        console.print(
                            "[err]Cancelled: at least 1 proxy is required.[/err]"
                        )
                        pause()
                        continue
                run_proxies = list(proxies)

            try:
                threads, svb_mode = ask_threads_or_svb(last_threads)
            except KeyboardInterrupt:
                continue
            if str(threads).strip().lower() in {"b", "back"}:
                continue

            debug_enabled = _is_svb_threads_request(threads, svb_mode)

            if debug_enabled:
                try:
                    single_combo = ask_svb_combo()
                except KeyboardInterrupt:
                    continue
                if _is_cancel_combo_token(single_combo):
                    continue
                proxy = run_proxies[0] if run_proxies else None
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
                        err_detail = f"TLS gateway failed: {exc}"
                        dbg.finalize("error", err_detail)
                        out_file = dbg.save(log_dir / "svb_debugger.log")
                        console.print(f"[err]TLS gateway failed:[/err] {exc}")
                        console.print(dbg.render_colored())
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

                _clear_screen()
                try:
                    status, detail = check_fn(single_combo, ctx)
                except KeyboardInterrupt:
                    status = "error"
                    detail = "Cancelled by user"
                except Exception as exc:
                    status = "error"
                    detail = f"{type(exc).__name__}: {exc}"

                if len(dbg.chunks) <= 3:
                    dbg.parsed("Detail", detail)

                dbg.finalize(status, detail)
                out_file = dbg.save(log_dir / "svb_debugger.log")
                console.print(dbg.render_colored())
                console.print(f"[ok]Saved:[/ok] {out_file}")
                pause("Press Enter to return")
                continue

            last_threads = int(threads)
            persist_settings()

            picked_combo, cancelled, loaded_combolists = pick_combolist_for_run(
                COMBOLIST_DIR,
                active_combolist,
                loaded_combolists=loaded_combolists,
            )
            persist_settings()
            if cancelled:
                continue

            lines: list[str] = []
            go_back = False

            if picked_combo:
                active_combolist = picked_combo
                combo_path = Path(picked_combo)
                lines = _read_lines_clean(combo_path)
                if not lines:
                    console.print(f"[warn]Selected combolist is empty:[/warn] {combo_path}")
                    pause()
                    continue
                console.print(
                    f"[info]Using combolist:[/info] {combo_path.name} ({len(lines)} lines)"
                )
            else:
                combo_path = Path(pick_default_file(CONFIG_DIR, CONFIG_DIR, "combo.txt"))
                while True:
                    try:
                        raw_combo = Prompt.ask(
                            "Combo file (or 'b' to go back)", default=str(combo_path)
                        )
                    except KeyboardInterrupt:
                        go_back = True
                        break
                    if _is_cancel_combo_token(raw_combo):
                        go_back = True
                        break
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
                        "[info]Add combos inside that file or drag & drop a .txt file here (or type 'b' to go back).[/info]"
                    )
                    try:
                        retry = Prompt.ask(
                            "Drag a .txt file, press Enter to retry, or 'b' to go back",
                            default="",
                        ).strip()
                    except KeyboardInterrupt:
                        go_back = True
                        break
                    if _is_cancel_combo_token(retry):
                        go_back = True
                        break
                    if retry:
                        combo_path = Path(clean_path_input(retry, str(combo_path)))

            if go_back:
                continue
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

            hits_file = res_dir / "hits.txt"
            custom_file = res_dir / "custom.txt"
            tocheck_file = res_dir / "tocheck.log"
            debug_file = log_dir / "debug.log"
            checkpoint_file = log_dir / "runner_state.json"

            _clear_screen()
            try:
                hits, customs = run_checker_live(
                    slug=slug,
                    lines=lines,
                    proxies=run_proxies,
                    threads=int(threads),
                    tls_active=tls_active,
                    debug=False,
                    ctx_cls=getattr(mod, "RunContext", None),
                    check_fn=check_fn,
                    hits_file=hits_file,
                    custom_file=custom_file,
                    debug_file=debug_file,
                    tocheck_file=tocheck_file,
                    checkpoint_file=checkpoint_file,
                    timeout=15,
                )
            except KeyboardInterrupt:
                console.print("\n[warn]Run interrupted by user.[/warn]")
                pause("Press Enter to return")
                continue
            _clear_screen()
            console.print(
                f"[ok]Done. Hits: {hits} | Custom: {customs}[/ok] | [cyan]{res_dir}[/cyan]"
            )
            pause("Press Enter to return")
    except KeyboardInterrupt:
        pass
    finally:
        stop_tls_gateway(tls_proc)
        console.print("[ok]Thanks for Using VirusAIO :)[/ok]")


if __name__ == "__main__":
    try:
        run_aio()
    except KeyboardInterrupt:
        console.print("[ok]Thanks for Using VirusAIO :)[/ok]")