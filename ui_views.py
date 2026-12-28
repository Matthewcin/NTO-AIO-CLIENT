from __future__ import annotations

from pathlib import Path

from rich.align import Align
from rich.console import Console
from rich.panel import Panel
from rich.prompt import IntPrompt, Prompt
from rich.table import Table
from rich.theme import Theme

from remote_loader import RemoteCheckerItem

THEME = Theme(
    {
        "ok": "bold green",
        "warn": "bold yellow",
        "err": "bold red",
        "info": "cyan",
        "muted": "dim white",
    }
)
console = Console(theme=THEME)


def clean_path_input(raw: str, fallback: str) -> str:
    cleaned = raw.strip().strip('"').strip("'")
    return cleaned or fallback


def pause(msg: str = "Press Enter") -> None:
    try:
        Prompt.ask(msg, default="", show_default=False)
    except KeyboardInterrupt:
        pass


def render_dashboard(
    checkers: list[RemoteCheckerItem],
    last_sync: str,
    live_proxies: int,
    active_combolist: str | None = None,
    combolist_lines: int = 0,
    loaded_combolists_count: int = 0,
) -> None:
    console.clear()
    proxy_badge = "[ok]ON[/ok]" if live_proxies > 0 else "[warn]OFF[/warn]"
    if active_combolist:
        combo_name = Path(active_combolist).name
        combo_badge = f"[ok]{combo_name}[/ok] ({combolist_lines})"
    else:
        combo_badge = "[muted]none[/muted]"

    console.print(
        Panel(
            Align.center(
                f"[bold cyan]AIO CHECKER[/bold cyan]  •  "
                f"Proxy: {proxy_badge} ({live_proxies})  •  "
                f"Loaded: [info]{loaded_combolists_count}[/info]  •  "
                f"Combo: {combo_badge}  •  "
                f"Sync: [ok]{last_sync}[/ok]"
            ),
            border_style="bright_blue",
        )
    )
    table = Table(expand=True, header_style="bold cyan")
    table.add_column("#", width=3, style="muted")
    table.add_column("Name", style="bold")
    table.add_column("Ver", width=8)
    table.add_column("Status", width=13)
    table.add_column("TLS", width=5)
    table.add_column("Updated", width=18)

    badges = {
        "online": "[ok]● online[/ok]",
        "degraded": "[warn]▲ degraded[/warn]",
        "updated": "[warn]■ updated[/warn]",
        "maintenance": "[warn]■ maintenance[/warn]",
        "broken": "[err]✖ broken[/err]",
    }
    for i, c in enumerate(checkers, start=1):
        is_local = bool(getattr(c, "is_local", False))
        name_cell = f"[bold yellow]{c.name}[/bold yellow]" if is_local else c.name
        ver_cell = f"[warn]{c.version}[/warn]" if is_local else c.version
        table.add_row(
            str(i),
            name_cell,
            ver_cell,
            badges.get(c.status, c.status),
            "[ok]ON[/ok]" if c.tls_enabled else "[muted]OFF[/muted]",
            c.updated_at,
        )
    console.print(table)


def ask_action() -> str:
    options = [
        ("r", "Run checker"),
        ("w", "Load Combolist/s"),
        ("p", "Proxies"),
        ("s", "Rescan Checkers"),
        ("u", "Change API URL"),
        ("q", "Quit"),
    ]
    try:
        from prompt_toolkit.shortcuts import choice

        picked = choice(message="Select action", options=options)
        return str(picked).lower()
    except KeyboardInterrupt:
        return "q"
    except Exception:
        while True:
            try:
                raw = Prompt.ask(
                    "[bold]Action[/bold] [muted](r/w/p/s/u/q)[/muted]",
                    default="r",
                    show_default=False,
                )
            except KeyboardInterrupt:
                return "q"
            val = raw.strip().lower()
            if val in {"r", "w", "p", "s", "u", "q"}:
                return val
            console.print("[warn]Use r, w, p, s, u, or q.[/warn]")


def ask_checker_index(checkers: list[RemoteCheckerItem]) -> int:
    if len(checkers) == 1:
        return 0
    options = [(str(i), f"{c.name} ({c.status})") for i, c in enumerate(checkers, start=1)]
    try:
        from prompt_toolkit.shortcuts import choice

        picked = choice(message="Select checker", options=options)
        return int(picked) - 1
    except KeyboardInterrupt:
        return -1
    except Exception:
        try:
            return IntPrompt.ask("Checker #", default=1) - 1
        except KeyboardInterrupt:
            return -1