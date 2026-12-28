from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from ui_views import console

REFRESH_INTERVAL_SECONDS = 30.0


class ProxyPool:
    def __init__(self, proxies: list[str] | None, ban_ttl: float = 180.0) -> None:
        self._proxies = [p.strip() for p in (proxies or []) if p and p.strip()]
        self._ban_ttl = float(ban_ttl)
        self._lock = threading.Lock()
        self._idx = 0
        self._banned_until: dict[str, float] = {}
        self._dead_for_run: set[str] = set()

    def size(self) -> int:
        return len(self._proxies)

    def acquire(self, exclude: set[str] | None = None) -> str | None:
        with self._lock:
            if not self._proxies:
                return None
            now = time.monotonic()
            excluded = exclude or set()
            total = len(self._proxies)

            for _ in range(total):
                proxy = self._proxies[self._idx % total]
                self._idx += 1
                if proxy in self._dead_for_run or proxy in excluded:
                    continue
                if self._banned_until.get(proxy, 0.0) <= now:
                    self._banned_until.pop(proxy, None)
                    return proxy

            candidates = [
                p for p in self._proxies if p not in self._dead_for_run and p not in excluded
            ]
            if candidates:
                return min(candidates, key=lambda p: self._banned_until.get(p, 0.0))

            return self._proxies[0]

    def penalize_429(self, proxy: str | None, *, permanent_for_run: bool = True) -> None:
        if not proxy:
            return
        with self._lock:
            if permanent_for_run:
                self._dead_for_run.add(proxy)
            else:
                self._banned_until[proxy] = time.monotonic() + self._ban_ttl


def _clear_screen() -> None:
    try:
        console.clear()
    except Exception:
        pass
    if os.name == "nt":
        os.system("cls")


def prepare_checker_dirs(base_dir: Path, config_dir: Path, slug: str) -> tuple[Path, Path, Path]:
    cfg = config_dir / slug
    res = base_dir / "results" / slug
    logs = base_dir / "logs" / slug
    cfg.mkdir(parents=True, exist_ok=True)
    res.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    return cfg, res, logs


def pick_default_file(config_dir: Path, cfg_dir: Path, filename: str) -> str:
    per_checker = cfg_dir / filename
    if per_checker.exists():
        return str(per_checker)
    shared = config_dir / filename
    if shared.exists():
        return str(shared)
    return str(per_checker)


def combo_fingerprint(lines: list[str]) -> str:
    h = hashlib.sha256()
    for ln in lines:
        h.update(ln.encode("utf-8", errors="replace"))
        h.update(b"\n")
    return h.hexdigest()


def load_checkpoint(state_path: Path) -> dict[str, Any] | None:
    if not state_path.exists():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_checkpoint(state_path: Path, payload: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(state_path)


def clear_checkpoint(state_path: Path) -> None:
    try:
        if state_path.exists():
            state_path.unlink()
    except Exception:
        pass


def ask_resume_runner(state: dict[str, Any]) -> str:
    """Returns 'resume', 'keep', or 'new'."""
    done = int(state.get("done", 0))
    total = int(state.get("total", 0))
    updated = str(state.get("updated_at") or "").strip()
    suffix = f" ({done}/{total} done" + (f", {updated}" if updated else "") + ")"
    message = f"Resume runner?{suffix}"

    options = [
        ("y", "Yes"),
        ("s", "No, save for future check"),
        ("n", "Create new runner"),
    ]
    try:
        from prompt_toolkit.shortcuts import choice

        picked = choice(message=message, options=options)
        mapping = {"y": "resume", "s": "keep", "n": "new"}
        return mapping.get(str(picked).lower(), "resume")
    except Exception:
        while True:
            raw = (
                Prompt.ask(
                    f"{message} [y=Yes / s=No, save for future check / n=Create new runner]",
                    default="y",
                )
                .strip()
                .lower()
            )
            if raw in {"y", "yes", "resume"}:
                return "resume"
            if raw in {"s", "save", "keep", "no"}:
                return "keep"
            if raw in {"n", "new"}:
                return "new"


def _safe_log(safe_path: Path | None, msg: str, echo_stdout: bool = False) -> None:
    if safe_path is None:
        return
    ts = time.strftime("%H:%M:%S")
    line = f"[{ts}][T:{threading.get_ident()}] {msg}\n"
    try:
        safe_path.parent.mkdir(parents=True, exist_ok=True)
        with safe_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    except Exception:
        pass
    if echo_stdout:
        print(line, end="", flush=True)


def _build_context(
    ctx_cls: Any,
    proxy: str | None,
    tls_active: bool,
    debug: bool,
    timeout: int,
    trace_cb: Any,
    proxy_pool: ProxyPool | None = None,
) -> Any:
    if ctx_cls is None:
        return None
    try:
        sig = inspect.signature(ctx_cls)
        kwargs: dict[str, Any] = {}
        params = sig.parameters
        if "proxy" in params:
            kwargs["proxy"] = proxy
        if "tls_enabled" in params:
            kwargs["tls_enabled"] = tls_active
        if "debug" in params:
            kwargs["debug"] = debug
        if "timeout" in params:
            kwargs["timeout"] = timeout
        if "trace_cb" in params:
            kwargs["trace_cb"] = trace_cb
        if "proxy_pool" in params:
            kwargs["proxy_pool"] = proxy_pool
        ctx = ctx_cls(**kwargs)
    except Exception:
        try:
            ctx = ctx_cls(proxy=proxy, tls_enabled=tls_active, debug=debug)
        except TypeError:
            ctx = ctx_cls()
    if getattr(ctx, "trace_cb", None) is None and trace_cb is not None:
        try:
            setattr(ctx, "trace_cb", trace_cb)
        except Exception:
            pass
    if proxy_pool is not None and hasattr(ctx, "proxy_pool"):
        try:
            setattr(ctx, "proxy_pool", proxy_pool)
        except Exception:
            pass
    return ctx


def _format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return "--:--"
    mins, secs = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h{mins:02d}m"
    return f"{mins:02d}m{secs:02d}s"


def _is_tls_gateway_conn_error(detail: str) -> bool:
    low = (detail or "").lower()
    return ("127.0.0.1:8082" in low or "port=8082" in low) and (
        "connectionerror" in low or "max retries exceeded" in low or "connection refused" in low
    )


def run_checker_live(
    slug: str,
    lines: list[str],
    proxies: list[str],
    threads: int,
    tls_active: bool,
    debug: bool,
    ctx_cls,
    check_fn,
    hits_file: Path,
    custom_file: Path,
    debug_file: Path,
    timeout: int = 15,
    tocheck_file: Path | None = None,
    checkpoint_file: Path | None = None,
) -> tuple[int, int]:
    total = len(lines)
    workers = max(1, int(threads))
    lock = threading.Lock()
    ui_lock = threading.Lock()
    io_lock = threading.Lock()
    recovery_lock = threading.Lock()
    start_ts = time.monotonic()

    hits_file = Path(hits_file)
    custom_file = Path(custom_file)
    debug_file = Path(debug_file)
    hits_file.parent.mkdir(parents=True, exist_ok=True)
    custom_file.parent.mkdir(parents=True, exist_ok=True)
    debug_file.parent.mkdir(parents=True, exist_ok=True)
    resolved_tocheck = Path(tocheck_file) if tocheck_file is not None else (hits_file.parent / "tocheck.log")
    resolved_tocheck.parent.mkdir(parents=True, exist_ok=True)
    resolved_ckpt = Path(checkpoint_file) if checkpoint_file is not None else (debug_file.parent / "runner_state.json")

    combo_hash = combo_fingerprint(lines)
    completed_indices: set[int] = set()
    initial_counts = {
        "done": 0,
        "hits": 0,
        "custom": 0,
        "fail": 0,
        "ban": 0,
        "tocheck": 0,
        "errors": 0,
    }

    existing_ckpt = load_checkpoint(resolved_ckpt)
    if (
        existing_ckpt
        and existing_ckpt.get("slug") == slug
        and existing_ckpt.get("combo_hash") == combo_hash
        and int(existing_ckpt.get("total", -1)) == total
        and int(existing_ckpt.get("done", 0)) < total
    ):
        decision = ask_resume_runner(existing_ckpt)
        if decision == "keep":
            console.print("[warn]Checkpoint kept for future check.[/warn]")
            return int(existing_ckpt.get("hits", 0)), int(existing_ckpt.get("custom", 0))
        if decision == "new":
            clear_checkpoint(resolved_ckpt)
            for out_path in (hits_file, custom_file, resolved_tocheck):
                try:
                    out_path.write_text("", encoding="utf-8")
                except Exception:
                    pass
        else:
            raw_done = existing_ckpt.get("completed_indices") or []
            completed_indices = {int(i) for i in raw_done if isinstance(i, int) and 0 <= i < total}
            saved_counts = existing_ckpt.get("counts") if isinstance(existing_ckpt.get("counts"), dict) else {}
            for k in initial_counts:
                initial_counts[k] = int(saved_counts.get(k, existing_ckpt.get(k, 0)))
            initial_counts["done"] = max(initial_counts["done"], len(completed_indices))

    safe_mode = bool(debug or os.getenv("NTO_SAFE_MODE") == "1")
    no_live = os.getenv("NTO_SAFE_NO_LIVE") == "1"
    safe_log_path = debug_file.parent / "safe_exec.log" if safe_mode else None

    tls_fallbacks_start = 0
    recover_fn = None
    get_fallbacks_fn = None
    if tls_active:
        try:
            import tls_manager as _tls_mgr

            recover_fn = getattr(_tls_mgr, "recover_tls_gateway", None)
            get_fallbacks_fn = getattr(_tls_mgr, "get_tls_fallback_count", None)
            if callable(get_fallbacks_fn):
                tls_fallbacks_start = int(get_fallbacks_fn())
        except Exception:
            pass

    _safe_log(
        safe_log_path,
        f"START slug={slug} total={total} resumed={len(completed_indices)} workers={workers} "
        f"proxies={len(proxies)} tls={tls_active} debug={debug} no_live={no_live}",
        echo_stdout=no_live,
    )

    counts = {
        **initial_counts,
        "active": 0,
        "submitted": 0,
    }
    in_flight_meta: dict[int, tuple[float, str]] = {}
    events: list[tuple[str, str, str]] = []
    proxy_enabled = len(proxies) > 0
    proxy_pool = ProxyPool(proxies) if (proxy_enabled and not debug) else None
    cancel_ev = threading.Event()
    interrupted = False
    last_ckpt_ts = 0.0
    consecutive_gw_errors = 0
    last_gw_recover_ts = 0.0
    tls_script_path = Path(os.getcwd()) / "TLS.py"

    def append_line(path: Path, text: str) -> None:
        with io_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()

    def write_checkpoint_locked(force: bool = False) -> None:
        nonlocal last_ckpt_ts
        now = time.monotonic()
        if not force and (now - last_ckpt_ts) < 2.0:
            return
        last_ckpt_ts = now
        payload = {
            "slug": slug,
            "combo_hash": combo_hash,
            "total": total,
            "done": counts["done"],
            "hits": counts["hits"],
            "custom": counts["custom"],
            "counts": {k: counts[k] for k in initial_counts},
            "completed_indices": sorted(completed_indices),
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        }
        try:
            save_checkpoint(resolved_ckpt, payload)
        except Exception:
            pass

    def make_trace_cb(idx: int, line: str):
        if not safe_mode:
            return None

        def _trace(event: dict[str, Any]) -> None:
            if not isinstance(event, dict):
                return
            kind = event.get("kind", "ev")
            if kind == "http":
                msg = (
                    f"idx={idx} trace:http {event.get('method')} {event.get('url')} "
                    f"-> {event.get('status_code')}"
                )
            elif kind == "block":
                msg = f"idx={idx} trace:block {event.get('name')}"
            elif kind == "parsed":
                msg = f"idx={idx} trace:parsed {event.get('name')}={event.get('value')}"
            else:
                return
            _safe_log(safe_log_path, msg, echo_stdout=no_live)
            if debug:
                append_line(debug_file, f"[{time.strftime('%H:%M:%S')}] {line} | {msg}\n")

        return _trace

    def push_event(status: str, line: str, detail: str) -> None:
        ts = time.strftime("%H:%M:%S")
        short_detail = str(detail or "").strip().replace("\n", " ")[:70]
        events.append((ts, status, f"{line} | {short_detail}" if short_detail else line))
        del events[:-7]

    def build_progress_bar(done: int, cpm: float, active: int, errors: int) -> Text:
        term_w = max(48, int(getattr(console, "width", 80) or 80))
        meta_txt = f"Active: {active} • Err: {errors} • ETA: "
        remaining = max(0, total - done)
        eta_sec = (remaining / (cpm / 60.0)) if (cpm > 0.05 and remaining > 0) else (0.0 if remaining == 0 else None)
        eta_str = _format_eta(eta_sec)
        pct = (done / total) if total > 0 else 1.0
        pct_str = f" {pct * 100:5.1f}%"

        bar_w = max(12, term_w - len(meta_txt) - len(eta_str) - len(pct_str) - 10)
        done_cells = min(bar_w, int(round(pct * bar_w)))
        proj_items = min(remaining, int(round(cpm))) if cpm > 0 else 0
        proj_pct = (proj_items / total) if total > 0 else 0.0
        proj_cells = min(bar_w - done_cells, int(round(proj_pct * bar_w)))
        rem_cells = max(0, bar_w - done_cells - proj_cells)

        bar = Text()
        if done_cells > 0:
            bar.append("█" * done_cells, style="bold cyan")
        if proj_cells > 0:
            bar.append("█" * proj_cells, style="grey37")
        if rem_cells > 0:
            bar.append("─" * rem_cells, style="grey19")
        bar.append(f"{pct_str}  ", style="bold white")
        bar.append(meta_txt, style="dim")
        bar.append(eta_str, style="bold cyan")
        return bar

    def build_view() -> Panel:
        with lock:
            elapsed = max(time.monotonic() - start_ts, 0.001)
            cpm = (counts["done"] / elapsed) * 60.0
            done = counts["done"]
            hits = counts["hits"]
            custom = counts["custom"]
            fail = counts["fail"]
            ban = counts["ban"]
            tocheck = counts["tocheck"]
            errors = counts["errors"]
            active = counts["active"]
            ev_copy = list(events)

        pct_int = int((done / total) * 100) if total else 100

        stats_tbl = Table(expand=True, show_header=True, header_style="bold cyan")
        stats_tbl.add_column("HITS", justify="center", style="bold green")
        stats_tbl.add_column("CUSTOM", justify="center", style="bold #ffaf5f")
        stats_tbl.add_column("FAIL", justify="center", style="bold #ff6b6b")
        stats_tbl.add_column("BAN", justify="center", style="bold #d787ff")
        stats_tbl.add_column("TOCHECK", justify="center", style="bold yellow")
        stats_tbl.add_column("CPM", justify="center", style="bold cyan")
        stats_tbl.add_column("PROXY", justify="center")
        stats_tbl.add_column("THREADS", justify="center", style="bold white")
        stats_tbl.add_column("PROGRESS", justify="center", style="bold white")

        stats_tbl.add_row(
            str(hits),
            str(custom),
            str(fail),
            str(ban),
            str(tocheck),
            f"{cpm:.1f}",
            "[bold green]ON[/bold green]" if proxy_enabled else "[dim]OFF[/dim]",
            str(workers),
            f"{done}/{total} ({pct_int}%)",
        )

        ev_lines = []
        for ts, st, msg in ev_copy:
            if st == "hit":
                ev_lines.append(Text.from_markup(f"[dim][{ts}][/dim] [bold green][HIT][/bold green] {msg}"))
            elif st == "custom":
                ev_lines.append(Text.from_markup(f"[dim][{ts}][/dim] [bold #ffaf5f][CUSTOM][/bold #ffaf5f] {msg}"))
            elif st == "ban":
                ev_lines.append(Text.from_markup(f"[dim][{ts}][/dim] [bold #d787ff][BAN][/bold #d787ff] {msg}"))
            elif st == "tocheck":
                ev_lines.append(Text.from_markup(f"[dim][{ts}][/dim] [bold yellow][TOCHECK][/bold yellow] {msg}"))
            else:
                ev_lines.append(Text.from_markup(f"[dim][{ts}][/dim] [bold #ff6b6b][{st.upper()}][/bold #ff6b6b] {msg}"))

        if not ev_lines:
            ev_lines.append(Text("Stopping..." if cancel_ev.is_set() else "Waiting for results...", style="dim"))

        progress_row = build_progress_bar(done, cpm, active, errors)
        legend = Text.from_markup(
            "[bold cyan]■[/bold cyan] Done   [grey37]■[/grey37] ~1m Est.   "
            f"[dim]TLS: {'ON' if tls_active else 'OFF'}[/dim]"
            + ("   [bold yellow]STOPPING (Ctrl+C)[/bold yellow]" if cancel_ev.is_set() else "")
        )
        body = Group(
            stats_tbl,
            Text(""),
            Text("Recent account reactions:", style="bold cyan"),
            *ev_lines,
            Text(""),
            progress_row,
            legend,
        )
        return Panel(body, title=f"[bold cyan]Running {slug}[/bold cyan]", border_style="bright_blue")

    last_ui_ts = 0.0

    def refresh_ui(live_obj: Live | None, force: bool = False, hard_refresh: bool = False) -> None:
        nonlocal last_ui_ts
        if live_obj is None:
            return
        with ui_lock:
            now = time.monotonic()
            if not force and (now - last_ui_ts) < 0.2:
                return
            if hard_refresh:
                _clear_screen()
            view = build_view()
            live_obj.update(view, refresh=True)
            last_ui_ts = now

    def maybe_recover_tls(detail: str) -> None:
        nonlocal consecutive_gw_errors, last_gw_recover_ts
        if not tls_active or not callable(recover_fn):
            return
        if not _is_tls_gateway_conn_error(detail):
            with recovery_lock:
                consecutive_gw_errors = 0
            return
        with recovery_lock:
            consecutive_gw_errors += 1
            now = time.monotonic()
            if consecutive_gw_errors < 5 or (now - last_gw_recover_ts) < 4.0:
                return
            last_gw_recover_ts = now
            consecutive_gw_errors = 0
        try:
            recover_fn(tls_script_path, None)
        except Exception:
            pass

    def worker(idx: int, line: str) -> None:
        if cancel_ev.is_set():
            return
        t0 = time.monotonic()
        if proxy_pool is not None:
            proxy = proxy_pool.acquire()
        elif proxy_enabled:
            proxy = proxies[idx % len(proxies)]
        else:
            proxy = None

        ctx = _build_context(
            ctx_cls=ctx_cls,
            proxy=proxy,
            tls_active=tls_active,
            debug=debug,
            timeout=timeout,
            trace_cb=make_trace_cb(idx, line),
            proxy_pool=proxy_pool,
        )

        with lock:
            counts["active"] += 1
            in_flight_meta[idx] = (t0, line)

        norm = "error"
        detail = ""
        try:
            result = check_fn(line, ctx)
            if isinstance(result, (tuple, list)) and len(result) >= 2:
                status, detail = result[0], str(result[1])
            else:
                status, detail = "error", f"invalid_return:{result!r}"
            norm = str(status).strip().lower()
        except Exception as exc:
            norm = "error"
            detail = f"{type(exc).__name__}: {exc}"
        finally:
            with lock:
                counts["active"] = max(0, counts["active"] - 1)
                in_flight_meta.pop(idx, None)

        if cancel_ev.is_set():
            return

        maybe_recover_tls(detail)

        is_hit = norm in {"hit", "success", "valid", "good"}
        is_custom = norm in {"custom", "free", "2fa", "mfa"}
        is_ban = norm in {"ban", "banned", "blocked", "captcha", "ratelimit", "rate_limit"}
        is_tocheck = norm in {"tocheck", "retry", "pending", "unknown"}
        is_error = norm not in {"fail", "invalid", "bad"} and not (is_hit or is_custom or is_ban or is_tocheck)
        final_norm = "hit" if is_hit else ("custom" if is_custom else norm)

        if is_hit:
            append_line(hits_file, f"{line} | {detail}\n")
        elif is_custom:
            append_line(custom_file, f"{line} | {detail}\n")
        elif is_tocheck:
            append_line(resolved_tocheck, f"[{time.strftime('%H:%M:%S')}] {line} | {detail}\n")

        if debug:
            append_line(debug_file, f"[{final_norm}] {line} -> {detail}\n")

        with lock:
            completed_indices.add(idx)
            counts["done"] += 1
            if is_hit:
                counts["hits"] += 1
            elif is_custom:
                counts["custom"] += 1
            elif is_ban:
                counts["ban"] += 1
            elif is_tocheck:
                counts["tocheck"] += 1
            else:
                if is_error:
                    counts["errors"] += 1
                counts["fail"] += 1
            push_event(final_norm, line, detail)
            write_checkpoint_locked(force=False)

    stop_ev = threading.Event()

    def ticker(live_obj: Live | None) -> None:
        last_hard_refresh = time.monotonic()
        while not stop_ev.wait(0.25):
            now = time.monotonic()
            hard_refresh = (now - last_hard_refresh) >= REFRESH_INTERVAL_SECONDS
            if hard_refresh:
                last_hard_refresh = now
            refresh_ui(live_obj, force=hard_refresh, hard_refresh=hard_refresh)

    max_inflight = max(workers * 4, workers)
    pending_lines = [(i, ln) for i, ln in enumerate(lines) if i not in completed_indices]

    def run_pool(live_obj: Live | None) -> bool:
        pool = ThreadPoolExecutor(max_workers=workers)
        pending: set[Future[Any]] = set()
        was_interrupted = False
        try:
            line_iter = iter(pending_lines)

            for _ in range(max_inflight):
                try:
                    idx, ln = next(line_iter)
                except StopIteration:
                    break
                with lock:
                    counts["submitted"] += 1
                pending.add(pool.submit(worker, idx, ln))

            while pending:
                done_set, pending = wait(pending, return_when=FIRST_COMPLETED)
                for fut in done_set:
                    try:
                        fut.result()
                    except Exception:
                        pass
                refresh_ui(live_obj, force=False)

                while len(pending) < max_inflight:
                    try:
                        idx, ln = next(line_iter)
                    except StopIteration:
                        break
                    with lock:
                        counts["submitted"] += 1
                    pending.add(pool.submit(worker, idx, ln))
        except KeyboardInterrupt:
            was_interrupted = True
            cancel_ev.set()
            for fut in pending:
                fut.cancel()
            refresh_ui(live_obj, force=True, hard_refresh=True)
        finally:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=False)
            with lock:
                write_checkpoint_locked(force=True)
        return was_interrupted

    if no_live:
        t = threading.Thread(target=ticker, args=(None,), daemon=True)
        t.start()
        try:
            interrupted = run_pool(None)
        finally:
            stop_ev.set()
            t.join(timeout=1.0)
    else:
        _clear_screen()
        with Live(
            build_view(),
            console=console,
            screen=True,
            transient=False,
            refresh_per_second=4,
            auto_refresh=False,
        ) as live:
            t = threading.Thread(target=ticker, args=(live,), daemon=True)
            t.start()
            try:
                interrupted = run_pool(live)
            finally:
                stop_ev.set()
                t.join(timeout=1.0)
                refresh_ui(live, force=True, hard_refresh=False)
        _clear_screen()

    with lock:
        hits_out, custom_out, done_out = counts["hits"], counts["custom"], counts["done"]
        if not interrupted and done_out >= total:
            clear_checkpoint(resolved_ckpt)
        else:
            write_checkpoint_locked(force=True)

    tls_fallbacks_delta = 0
    if tls_active and callable(get_fallbacks_fn):
        try:
            tls_fallbacks_delta = max(0, int(get_fallbacks_fn()) - tls_fallbacks_start)
        except Exception:
            tls_fallbacks_delta = 0

    _safe_log(
        safe_log_path,
        f"END interrupted={interrupted} done={done_out}/{total} hits={hits_out} "
        f"custom={custom_out} tls_fallbacks={tls_fallbacks_delta}",
        echo_stdout=no_live,
    )
    if tls_active:
        console.print(f"[dim]TLS fallback/recovery count: {tls_fallbacks_delta}[/dim]")
    if interrupted:
        console.print(f"[warn]Stopped by user (Ctrl+C). Checked {done_out}/{total}. Saved for future check.[/warn]")
    return hits_out, custom_out