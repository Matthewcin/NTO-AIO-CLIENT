from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any

from rich.prompt import Prompt

_BODY_METHODS = {"POST", "PUT", "PATCH"}


def ask_threads_or_svb(default_threads: int) -> tuple[int, bool]:
    while True:
        raw = Prompt.ask("Threads", default=str(default_threads)).strip()
        if raw in {"001", "002"}:
            return 1, True
        if raw.isdigit():
            val = max(1, min(int(raw), 128))
            return val, False


def ask_svb_combo() -> str:
    while True:
        combo = Prompt.ask("Single combo", default="test@test01.com:test0123").strip()
        if ":" in combo:
            user, pwd = combo.split(":", 1)
            if user.strip() and pwd.strip():
                return f"{user.strip()}:{pwd.strip()}"


@dataclass
class SvbDebuggerLog:
    combo: str
    checker_name: str
    start_ts: float = field(default_factory=time.monotonic)
    chunks: list[str] = field(default_factory=list)
    status: str = "FAIL"

    def block(self, name: str) -> None:
        self.chunks.append(f"<--- Executing Block {name} --->")

    def parsed(self, name: str, value: Any) -> None:
        self.chunks.append(f"Parsed variable | Name: {name} | Value: {value}")

    def function_exec(self, func_name: str, inp: str, outcome: Any) -> None:
        self.chunks.append(f"Executed function {func_name} on input {inp} with outcome {outcome}")

    def request_event(
        self,
        url: str,
        method: str = "GET",
        post_data: str | None = None,
        sent_headers: dict[str, str] | None = None,
        sent_cookies: dict[str, str] | None = None,
        status_code: int | None = None,
        reason: str = "",
        final_url: str | None = None,
        resp_headers: dict[str, str] | None = None,
        recv_cookies: dict[str, str] | None = None,
        body: str | None = None,
    ) -> None:
        http_method = (method or "GET").upper()
        lines = [
            f"Calling URL: {url}",
            f"Method: {http_method}",
        ]
        if http_method in _BODY_METHODS and post_data is not None:
            lines.append(f"Post Data: {post_data}")

        lines.append("Sent Headers:")
        for k, v in (sent_headers or {}).items():
            lines.append(f"{k}: {v}")

        lines.append("Sent Cookies:")
        for k, v in (sent_cookies or {}).items():
            lines.append(f"{k}: {v}")

        if final_url:
            lines.append(f"Address: {final_url}")
        if status_code is not None:
            suffix = f" ({reason})" if reason else ""
            lines.append(f"Response code: {status_code}{suffix}")

        lines.append("Received headers:")
        for k, v in (resp_headers or {}).items():
            lines.append(f"{k}: {v}")

        lines.append("Received cookies:")
        for k, v in (recv_cookies or {}).items():
            lines.append(f"{k}: {v}")

        if body is not None:
            lines.append("Response Source:")
            lines.append(body)

        self.chunks.append("\n".join(lines))

    def record(self, event: dict[str, Any]) -> None:
        kind = event.get("kind")
        if kind == "block":
            self.block(str(event.get("name", "Step")))
        elif kind == "parsed":
            self.parsed(str(event.get("name", "")), event.get("value", ""))
        elif kind == "fn":
            self.function_exec(
                str(event.get("name", "")),
                str(event.get("input", "")),
                event.get("outcome", ""),
            )
        elif kind == "http":
            self.request_event(
                url=str(event.get("url", "")),
                method=str(event.get("method", "GET")),
                post_data=event.get("post_data"),
                sent_headers=event.get("sent_headers"),
                sent_cookies=event.get("sent_cookies"),
                status_code=event.get("status_code"),
                reason=str(event.get("reason", "")),
                final_url=event.get("final_url"),
                resp_headers=event.get("resp_headers"),
                recv_cookies=event.get("recv_cookies"),
                body=event.get("body"),
            )

    def finalize(self, status: str, detail: str = "") -> str:
        elapsed = time.monotonic() - self.start_ts
        self.status = status.upper()
        footer = f"===== DEBUGGER ENDED AFTER {elapsed:.3f} SECOND(S) WITH STATUS: {self.status} ====="
        if detail:
            footer = f"{footer}\nDetail: {detail}"
        self.chunks.append(footer)
        return "\n".join(self.chunks)

    def save(self, out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n\n".join(self.chunks) + "\n", encoding="utf-8")
        return out_path