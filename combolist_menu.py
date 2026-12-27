from __future__ import annotations

from pathlib import Path
import re

from rich.prompt import Prompt
from rich.table import Table

from ui_views import clean_path_input, console, pause


def ensure_combolist_dir(combolist_dir: Path) -> Path:
    combolist_dir.mkdir(parents=True, exist_ok=True)
    return combolist_dir


def list_combolists(combolist_dir: Path) -> list[Path]:
    ensure_combolist_dir(combolist_dir)
    files = [
        p
        for p in combolist_dir.iterdir()
        if p.is_file() and p.suffix.lower() == ".txt"
    ]
    return sorted(files, key=lambda p: p.name.lower())


def count_combolist_lines(path: Path) -> int:
    try:
        return sum(
            1
            for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        )
    except Exception:
        return 0


def _normalize_path_str(p: Path) -> str:
    try:
        return str(p.resolve())
    except Exception:
        return str(p)


def normalize_loaded_combolists(paths: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths or []:
        s = str(raw or "").strip()
        if not s:
            continue
        p = Path(clean_path_input(s, ""))
        if not p.exists() or not p.is_file():
            continue
        norm = _normalize_path_str(p)
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            out.append(norm)
    return out


def _split_input_paths(raw: str) -> list[str]:
    text = raw.strip()
    if not text:
        return []
    quoted = re.findall(r'"([^"]+)"|\'([^\']+)\'', text)
    if quoted and len("".join(sum(quoted, ()))) > len(text) * 0.5:
        return [a or b for a, b in quoted if (a or b).strip()]
    if ";" in text or "|" in text:
        return [part.strip() for part in re.split(r"[;|]+", text) if part.strip()]
    return [text]


def _render_loaded_table(
    combolist_dir: Path,
    loaded: list[str],
    active_combolist: str | None = None,
) -> None:
    console.clear()
    table = Table(
        expand=True,
        header_style="bold cyan",
        title=f"Loaded Combolists  •  dir: {combolist_dir}",
    )
    table.add_column("#", width=4, style="dim")
    table.add_column("File", style="bold")
    table.add_column("Lines", width=10, justify="right")
    table.add_column("State", width=10)

    active_norm = _normalize_path_str(Path(active_combolist)) if active_combolist else ""

    if loaded:
        for i, raw_p in enumerate(loaded, start=1):
            p = Path(raw_p)
            p_norm = _normalize_path_str(p)
            exists = p.exists() and p.is_file()
            lines_cnt = count_combolist_lines(p) if exists else 0
            is_active = bool(active_norm and p_norm.lower() == active_norm.lower())
            state = (
                "[ok]ACTIVE[/ok]"
                if is_active
                else ("[muted]loaded[/muted]" if exists else "[err]missing[/err]")
            )
            table.add_row(str(i), p.name, str(lines_cnt), state)
        console.print(table)
    else:
        console.print(
            f"[warn]No combolists loaded yet.[/warn] Drop .txt files into [cyan]{combolist_dir}[/cyan] "
            "or load one/more paths below (none are auto-selected)."
        )


def handle_combolist_menu(
    combolist_dir: Path,
    current_combolist: str | None = None,
    loaded_combolists: list[str] | None = None,
) -> tuple[str | None, list[str]]:
    """Loads one or more combolists WITHOUT auto-selecting any by default.

    Returns (active_combolist, updated_loaded_combolists).
    """
    dir_files = list_combolists(combolist_dir)
    loaded = normalize_loaded_combolists(loaded_combolists)
    active = current_combolist

    while True:
        _render_loaded_table(combolist_dir, loaded, active)
        if dir_files:
            names = ", ".join(f"{i}:{f.name}" for i, f in enumerate(dir_files, start=1))
            console.print(f"[muted]In combolist/: {names}[/muted]")
        console.print(
            "[muted]a = load all in dir  •  d# = load dir file  •  drag/paste path(s) to load  •  "
            "u# = use/select for run  •  x# = remove  •  c = clear active  •  b = back[/muted]"
        )
        try:
            choice = Prompt.ask("Combolists", default="b").strip()
        except KeyboardInterrupt:
            return active, loaded

        lower = choice.lower()
        if lower in {"b", "back", "0", ""}:
            return active, loaded

        if lower in {"c", "clear", "none"}:
            active = None
            console.print("[info]Active combolist cleared (none selected).[/info]")
            pause()
            continue

        if lower == "a":
            added = 0
            existing = {x.lower() for x in loaded}
            for f in dir_files:
                norm = _normalize_path_str(f)
                if norm.lower() not in existing:
                    loaded.append(norm)
                    existing.add(norm.lower())
                    added += 1
            console.print(f"[ok]Loaded {added} file(s) (none auto-selected).[/ok]")
            pause()
            continue

        if lower.startswith("d") and lower[1:].isdigit():
            idx = int(lower[1:]) - 1
            if 0 <= idx < len(dir_files):
                norm = _normalize_path_str(dir_files[idx])
                if norm.lower() not in {x.lower() for x in loaded}:
                    loaded.append(norm)
                console.print(f"[ok]Loaded:[/ok] {dir_files[idx].name} (not auto-selected)")
            else:
                console.print("[err]Invalid dir index.[/err]")
            pause()
            continue

        if lower.startswith("u") and lower[1:].isdigit():
            idx = int(lower[1:]) - 1
            if 0 <= idx < len(loaded):
                p = Path(loaded[idx])
                if not p.exists():
                    console.print(f"[err]File missing:[/err] {p}")
                else:
                    active = _normalize_path_str(p)
                    console.print(f"[ok]Active combolist set to:[/ok] {p.name}")
            else:
                console.print("[err]Invalid loaded index.[/err]")
            pause()
            continue

        if lower.startswith("x") and lower[1:].isdigit():
            idx = int(lower[1:]) - 1
            if 0 <= idx < len(loaded):
                removed = loaded.pop(idx)
                if active and _normalize_path_str(Path(active)).lower() == removed.lower():
                    active = None
                console.print(f"[info]Removed:[/info] {Path(removed).name}")
            else:
                console.print("[err]Invalid index.[/err]")
            pause()
            continue

        if choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(loaded):
                p = Path(loaded[idx])
                if not p.exists():
                    console.print(f"[err]File missing:[/err] {p}")
                else:
                    active = _normalize_path_str(p)
                    console.print(f"[ok]Selected for run:[/ok] {p.name}")
            else:
                console.print("[err]Invalid number.[/err]")
            pause()
            continue

        parts = _split_input_paths(choice)
        added = 0
        missing: list[str] = []
        existing = {x.lower() for x in loaded}
        for part in parts:
            cand = Path(clean_path_input(part, ""))
            if cand.exists() and cand.is_file():
                norm = _normalize_path_str(cand)
                if norm.lower() not in existing:
                    loaded.append(norm)
                    existing.add(norm.lower())
                    added += 1
            else:
                missing.append(part)

        if added:
            console.print(f"[ok]Loaded {added} combolist(s) (none auto-selected).[/ok]")
        if missing:
            console.print(f"[err]Not found:[/err] {', '.join(missing)}")
        pause()


def pick_combolist_for_run(
    combolist_dir: Path,
    current_combolist: str | None = None,
    loaded_combolists: list[str] | None = None,
) -> tuple[str | None, bool, list[str]]:
    """Prompts the user to pick one of the loaded combolists (or manual path).

    Returns (selected_path_or_None_for_manual, cancelled, updated_loaded_combolists).
    """
    ensure_combolist_dir(combolist_dir)
    loaded = normalize_loaded_combolists(loaded_combolists)
    dir_files = list_combolists(combolist_dir)

    if not loaded and not dir_files:
        return None, False, loaded

    while True:
        _render_loaded_table(combolist_dir, loaded, current_combolist)
        if dir_files:
            names = ", ".join(f"{i}:{f.name}" for i, f in enumerate(dir_files, start=1))
            console.print(f"[muted]Available in combolist/: {names}  (use 'a' to load all)[/muted]")
        console.print(
            "[muted]Enter # to run  •  a = load all in dir  •  m = manual path  •  b = back[/muted]"
        )
        try:
            choice = Prompt.ask("Select combolist", default="b").strip()
        except KeyboardInterrupt:
            return current_combolist, True, loaded

        lower = choice.lower()
        if lower in {"b", "back", "0", ""}:
            return current_combolist, True, loaded
        if lower in {"m", "manual"}:
            return None, False, loaded
        if lower == "a":
            existing = {x.lower() for x in loaded}
            for f in dir_files:
                norm = _normalize_path_str(f)
                if norm.lower() not in existing:
                    loaded.append(norm)
                    existing.add(norm.lower())
            continue

        if choice.isdigit():
            idx = int(choice) - 1
            if 0 <= idx < len(loaded):
                picked = Path(loaded[idx])
                lines_cnt = count_combolist_lines(picked)
                if lines_cnt <= 0:
                    console.print(f"[warn]{picked.name} has 0 valid lines.[/warn]")
                    pause()
                    continue
                return _normalize_path_str(picked), False, loaded
            console.print("[err]Invalid number.[/err]")
            pause()
            continue

        candidate = Path(clean_path_input(choice, ""))
        if candidate.exists() and candidate.is_file():
            norm = _normalize_path_str(candidate)
            if norm.lower() not in {x.lower() for x in loaded}:
                loaded.append(norm)
            return norm, False, loaded

        console.print(f"[err]File not found:[/err] {candidate}")
        pause()