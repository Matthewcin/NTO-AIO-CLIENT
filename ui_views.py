from __future__ import annotations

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
    Prompt.ask(msg, default="", show_default=False)


def render_dashboard(
    checkers: list[RemoteCheckerItem],
    last_sync: str,
    live_proxies: int,
) -> None:
    console.clear()
    proxy_badge = "[ok]ON[/ok]" if live_proxies > 0 else "[muted]OFF[/muted]"
    console.print(
        Panel(
            Align.center(
                f"[bold cyan]AIO CHECKER[/bold cyan]  •  "
                f"Proxy: {proxy_badge} ({live_proxies})  •  "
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
        "maintenance": "[warn]■ maint[/warn]",
        "broken": "[err]✖ broken[/err]",
    }
    for i, c in enumerate(checkers, start=1):
        table.add_row(
            str(i),
            c.name,
            c.version,
            badges.get(c.status, c.status),
            "[ok]ON[/ok]" if c.tls_enabled else "[muted]OFF[/muted]",
            c.updated_at,
        )
    console.print(table)


def ask_action() -> str:
    options = [
        ("r", "Run checker"),
        ("p", "Proxies"),
        ("s", "Sync catalog"),
        ("u", "Change API URL"),
        ("q", "Quit"),
    ]
    try:
        from prompt_toolkit.shortcuts import choice

        picked = choice(message="Select action", options=options)
        return str(picked).lower()
    except Exception:
        while True:
            raw = Prompt.ask(
                "[bold]Action[/bold] [muted](r/p/s/u/q)[/muted]",
                default="r",
                show_default=False,
            )
            val = raw.strip().lower()
            if val in {"r", "p", "s", "u", "q"}:
                return val
            console.print("[warn]Use r, p, s, u, or q.[/warn]")


def ask_checker_index(checkers: list[RemoteCheckerItem]) -> int:
    if len(checkers) == 1:
        return 0
    options = [(str(i), f"{c.name} ({c.status})") for i, c in enumerate(checkers, start=1)]
    try:
        from prompt_toolkit.shortcuts import choice

        picked = choice(message="Select checker", options=options)
        return int(picked) - 1
    except Exception:
        return IntPrompt.ask("Checker #", default=1) - 1