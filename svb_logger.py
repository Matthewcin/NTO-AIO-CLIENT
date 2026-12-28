from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import time
from typing import Any

from rich.prompt import Prompt
from rich.text import Text

_BODY_METHODS = {"POST", "PUT", "PATCH"}
_URL_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
_ALIAS_RE = re.compile(r"##REQUEST\s+\d+\s+[A-Z_]+##")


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
    redact_urls: bool = True
    start_ts: float = field(default_factory=time.monotonic)
    chunks: list[str] = field(default_factory=list)
    capture_names: set[str] = field(default_factory=set)
    status: str = "FAIL"
    _req_counter: int = field(default=0, init=False, repr=False)
    _url_aliases: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def _alias_url(self, url: str, req_num: int, label: str = "URL") -> str:
        clean = (url or "").strip()
        if not clean:
            return ""
        if not self.redact_urls:
            return clean
        key = f"{label}:{clean}"
        if key not in self._url_aliases:
            self._url_aliases[key] = f"##REQUEST {req_num} {label}##"
        return self._url_aliases[key]

    def _redact_text_urls(self, text: str, default_req_num: int | None = None) -> str:
        if not self.redact_urls or not text:
            return text

        def _sub(m: re.Match[str]) -> str:
            url = m.group(0)
            key = f"ANY:{url}"
            if key not in self._url_aliases:
                n = default_req_num if default_req_num is not None else max(1, self._req_counter)
                self._url_aliases[key] = f"##REQUEST {n} URL##"
            return self._url_aliases[key]

        return _URL_RE.sub(_sub, text)

    def block(self, name: str) -> None:
        self.chunks.append(f"<--- Executing Block {name} --->")

    def parsed(self, name: str, value: Any, is_capture: bool = False) -> None:
        if is_capture:
            self.capture_names.add(str(name))
        val_str = self._redact_text_urls(str(value)) if self.redact_urls else str(value)
        self.chunks.append(f"Parsed variable | Name: {name} | Value: {val_str}")

    def capture(self, name: str, value: Any) -> None:
        self.parsed(name, value, is_capture=True)

    def function_exec(self, func_name: str, inp: str, outcome: Any) -> None:
        safe_inp = self._redact_text_urls(str(inp)) if self.redact_urls else str(inp)
        safe_out = self._redact_text_urls(str(outcome)) if self.redact_urls else str(outcome)
        self.chunks.append(
            f"Executed function {func_name} on input {safe_inp} with outcome {safe_out}"
        )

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
        self._req_counter += 1
        req_num = self._req_counter
        http_method = (method or "GET").upper()

        shown_url = self._alias_url(url, req_num, "URL")
        lines = [f"Calling URL: {shown_url}"]
        lines.append(f"Method: {http_method}")
        if http_method in _BODY_METHODS and post_data is not None:
            lines.append(f"Post Data: {self._redact_text_urls(post_data, req_num)}")

        lines.append("Sent Headers:")
        for k, v in (sent_headers or {}).items():
            val = str(v)
            if k.lower().startswith("tls-virusnto-url"):
                val = shown_url
            else:
                val = self._redact_text_urls(val, req_num)
            lines.append(f"{k}: {val}")

        lines.append("Sent Cookies:")
        for k, v in (sent_cookies or {}).items():
            lines.append(f"{k}: {self._redact_text_urls(str(v), req_num)}")

        target_final = final_url or url
        if target_final:
            final_label = "FINAL_URL" if (final_url and final_url != url) else "URL"
            lines.append(f"Address: {self._alias_url(target_final, req_num, final_label)}")

        if status_code is not None:
            suffix = f" ({reason})" if reason else ""
            lines.append(f"Response code: {status_code}{suffix}")

        lines.append("Received headers:")
        for k, v in (resp_headers or {}).items():
            lines.append(f"{k}: {self._redact_text_urls(str(v), req_num)}")

        lines.append("Received cookies:")
        for k, v in (recv_cookies or {}).items():
            lines.append(f"{k}: {self._redact_text_urls(str(v), req_num)}")

        if body is not None:
            lines.append("Response Source:")
            lines.append(self._redact_text_urls(body, req_num))

        self.chunks.append("\n".join(lines))

    def record(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        kind = event.get("kind")
        if kind == "block":
            self.block(str(event.get("name", "Step")))
        elif kind == "parsed":
            self.parsed(
                str(event.get("name", "")),
                event.get("value", ""),
                is_capture=bool(event.get("capture") or event.get("is_capture")),
            )
        elif kind == "capture":
            self.capture(str(event.get("name", "")), event.get("value", ""))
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
        footer = (
            f"===== DEBUGGER ENDED AFTER {elapsed:.3f} SECOND(S) "
            f"WITH STATUS: {self.status} ====="
        )
        if detail:
            safe_detail = self._redact_text_urls(detail) if self.redact_urls else detail
            footer = f"{footer}\nDetail: {safe_detail}"
        self.chunks.append(footer)
        return "\n\n".join(self.chunks)

    def save(self, out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n\n".join(self.chunks) + "\n", encoding="utf-8")
        return out_path

    def render_colored(self) -> Text:
        raw = "\n\n".join(self.chunks)
        out = Text()
        section: str | None = None

        for line in raw.splitlines():
            stripped = line.strip()

            if stripped.startswith("<---") and stripped.endswith("--->"):
                section = None
                out.append(line + "\n", style="bold #ff9f43")
                continue

            if stripped.startswith("=====") and stripped.endswith("====="):
                section = None
                out.append(line + "\n", style="bold cyan")
                continue

            if line.startswith("Parsed variable | Name: "):
                section = None
                name_match = re.match(r"^Parsed variable \| Name:\s*([^|]+)\|", line)
                var_name = name_match.group(1).strip() if name_match else ""
                style = "bold #ff5252" if var_name in self.capture_names else "#fff3a1"
                out.append(line + "\n", style=style)
                continue

            if line.startswith("Received headers:"):
                section = "recv_headers"
                out.append(line + "\n", style="bold #ff5ca8")
                continue

            if line.startswith("Received cookies:"):
                section = "recv_cookies"
                out.append(line + "\n", style="#b87a6b")
                continue

            if line.startswith("Response Source:"):
                section = "source"
                out.append(line + "\n", style="bold #76ff03")
                continue

            if line.startswith(("Sent Headers:", "Sent Cookies:")):
                section = "teal_meta"
                out.append(line + "\n", style="#2ec4b6")
                continue

            if line.startswith(
                ("Calling URL:", "Method:", "Post Data:", "Address:", "Response code:")
            ):
                section = "teal_meta"
                self._append_with_urls(out, line, base_style="#2ec4b6", url_style="#6ec6ff")
                out.append("\n")
                continue

            if section == "recv_headers":
                out.append(line + "\n", style="#f4a4c8")
            elif section == "recv_cookies":
                out.append(line + "\n", style="#f5e6c8")
            elif section == "source":
                self._append_with_urls(
                    out, line, base_style="#b9ff66", url_style="#6ec6ff"
                )
                out.append("\n")
            elif section == "teal_meta":
                self._append_with_urls(out, line, base_style="#2ec4b6", url_style="#6ec6ff")
                out.append("\n")
            else:
                self._append_with_urls(out, line, base_style="#d0d7de", url_style="#6ec6ff")
                out.append("\n")

        return out

    def _append_with_urls(
        self, out: Text, line: str, base_style: str, url_style: str
    ) -> None:
        pattern = _ALIAS_RE if self.redact_urls else _URL_RE
        pos = 0
        for m in pattern.finditer(line):
            if m.start() > pos:
                out.append(line[pos : m.start()], style=base_style)
            out.append(m.group(0), style=url_style)
            pos = m.end()
        if pos < len(line):
            out.append(line[pos:], style=base_style)