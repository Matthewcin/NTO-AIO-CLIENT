import logging
import json
import os
import re
import secrets
import string
import threading
import time
from collections import OrderedDict
from email.utils import formatdate

import requests
from flask import Flask, request, Response
import tls_client
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
import pyfiglet

console = Console()
app = Flask(__name__)
logging.getLogger("werkzeug").setLevel(logging.ERROR)

PORT = 8082
AUTH_URL = "https://tusitio.com/api/check_license"

SID_ALPHABET = string.ascii_uppercase + string.digits
SID_LENGTH = 16

# ============================================================================
# LOGGING (apagado por defecto para producción; activa con TLS_LOG=1)
# ============================================================================
LOG_ENABLED = os.getenv("TLS_LOG", "1") == "1"
COOKIE_HEADER_ON = os.getenv("TLS_COOKIE_HEADER", "1") == "1"

# ============================================================================
# CONFIGURACIÓN DE SESIONES POR "SID"
# ============================================================================
SESSION_TTL = 60      # segundos de inactividad antes de expirar
SWEEP_INTERVAL = 15   # cada cuánto barrer sesiones expiradas

# ============================================================================
# IDENTIFICADORES SOPORTADOS
# ============================================================================
SUPPORTED_IDENTIFIERS = {
    # Desktop Chrome
    "chrome_103", "chrome_104", "chrome_105", "chrome_106", "chrome_107",
    "chrome_108", "chrome_109", "chrome_110", "chrome_111", "chrome_112",
    "chrome_113", "chrome_114", "chrome_115", "chrome_116", "chrome_117",
    "chrome_118", "chrome_119", "chrome_120", "chrome_121", "chrome_122",
    "chrome_123", "chrome_124",
    # Firefox
    "firefox_102", "firefox_104", "firefox_105", "firefox_106",
    "firefox_108", "firefox_110", "firefox_117", "firefox_120",
    # Opera
    "opera_89", "opera_90", "opera_91",
    # Safari desktop
    "safari_15_6_1", "safari_16_0", "safari_16_5", "safari_17_0",
    # Safari iOS
    "safari_ios_15_5", "safari_ios_15_6", "safari_ios_16_0", "safari_ios_17_0",
    # Safari iPad
    "safari_ipad_15_6",
    # OkHttp (apps Android / Android TV)
    "okhttp4_android_7", "okhttp4_android_8", "okhttp4_android_9",
    "okhttp4_android_10", "okhttp4_android_11", "okhttp4_android_12",
    "okhttp4_android_13",
    # iOS apps
    "mms_ios_1", "mms_ios_2",
    "mesh_ios_1", "mesh_ios_2",
    # Otros
    "cloudscraper", "zalando",
}

PROFILES = {
    # Mobile
    "mobile_android":    "okhttp4_android_12",
    "mobile_android_13": "okhttp4_android_13",
    "mobile_ios":        "safari_ios_17_0",
    "mobile_ios_16":     "safari_ios_16_0",
    "ipad":              "safari_ipad_15_6",
    # TV / Streaming boxes
    "android_tv":        "okhttp4_android_13",
    "firetv":            "okhttp4_android_11",
    # Desktop
    "desktop_chrome":    "chrome_124",
    "desktop_firefox":   "firefox_120",
    "desktop_safari":    "safari_17_0",
    "desktop_opera":     "opera_91",
    "cloudscraper":      "cloudscraper",
}

DEFAULT_IDENTIFIER = "chrome_124"

# ============================================================================
# CACHE DE SESIONES POR SID (TTL 60s, thread-safe)
# ============================================================================
session_cache = {}
session_cache_lock = threading.Lock()


def generate_sid(length: int = SID_LENGTH) -> str:
    return "".join(secrets.choice(SID_ALPHABET) for _ in range(length))


def print_banner():
    console.clear()
    ascii_art = pyfiglet.figlet_format("VirusNTO", font="slant")
    text = Text(ascii_art, style="bold cyan")
    panel = Panel(
        text,
        title="[bold white]Universal TLS Gateway v3.1[/bold white]",
        subtitle="[green]Per-SID isolated sessions (auto-SID enabled)[/green]",
        border_style="cyan",
        expand=False,
    )
    console.print(panel)
    console.print(f"[dim]Listening on port: {PORT}[/dim]")
    console.print(f"[dim]Default identifier: {DEFAULT_IDENTIFIER}[/dim]")
    console.print(f"[dim]Session TTL: {SESSION_TTL}s (sweep every {SWEEP_INTERVAL}s)[/dim]")
    console.print(f"[dim]Profiles: {', '.join(PROFILES.keys())}[/dim]\n")


def check_license(api_key):
    if not api_key:
        return True
    try:
        resp = requests.get(AUTH_URL, params={"key": api_key}, timeout=5)
        return resp.status_code == 200
    except Exception:
        return True


# ============================================================================
# RESOLUCIÓN DEL IDENTIFICADOR
# ============================================================================
def guess_identifier_from_ua(ua):
    if not ua:
        return None
    u = ua.lower()

    if "okhttp" in u or "android" in u:
        m = re.search(r"android (\d+)", u)
        if m:
            v = int(m.group(1))
            if v >= 13:
                return "okhttp4_android_13"
            if v >= 12:
                return "okhttp4_android_12"
            if v >= 11:
                return "okhttp4_android_11"
            if v >= 10:
                return "okhttp4_android_10"
            if v >= 9:
                return "okhttp4_android_9"
        return "okhttp4_android_12"

    if any(k in u for k in ["cfnetwork", "darwin", "iphone", "ipad"]):
        if "ipad" in u:
            return "safari_ipad_15_6"
        return "safari_ios_17_0"

    m = re.search(r"chrome/(\d+)", u)
    if m:
        v = int(m.group(1))
        for supported in (
            124, 123, 122, 121, 120, 119, 118, 117, 116, 115,
            114, 113, 112, 111, 110, 109, 108, 107, 106, 105,
            104, 103,
        ):
            if v >= supported:
                return f"chrome_{supported}"
        return "chrome_124"

    m = re.search(r"firefox/(\d+)", u)
    if m:
        v = int(m.group(1))
        for supported in (120, 117, 110, 108, 106, 105, 104, 102):
            if v >= supported:
                return f"firefox_{supported}"
        return "firefox_120"

    if "safari/" in u and "version/" in u:
        return "safari_17_0"

    if "opr/" in u or "opera" in u:
        return "opera_91"

    return None


def resolve_identifier(chid_header, user_agent):
    if chid_header:
        raw = chid_header.strip()
        if raw in PROFILES:
            return PROFILES[raw], f"profile:{raw}"
        if raw.lower() == "auto":
            guessed = guess_identifier_from_ua(user_agent)
            if guessed:
                return guessed, "auto"
            return DEFAULT_IDENTIFIER, "auto-fallback"
        low = raw.lower()
        if low in SUPPORTED_IDENTIFIERS:
            return low, "direct"
        return low, "unknown-try"

    guessed = guess_identifier_from_ua(user_agent)
    if guessed:
        return guessed, "auto"
    return DEFAULT_IDENTIFIER, "default"


# ============================================================================
# HELPERS
# ============================================================================
def parse_proxy_string(proxy_str):
    if not proxy_str:
        return None
    proxy_str = proxy_str.strip()
    if "://" in proxy_str:
        return proxy_str
    # host:port:user:pass
    if proxy_str.count(":") == 3 and "@" not in proxy_str:
        host, port, user, pwd = proxy_str.split(":", 3)
        return f"http://{user}:{pwd}@{host}:{port}"
    # host:port
    return f"http://{proxy_str}"


def _apply_session_proxy(session, proxy_auth):
    fmt = parse_proxy_string(proxy_auth)
    if fmt:
        session.proxies = {"http": fmt, "https": fmt}
    else:
        session.proxies = {}
    return fmt


def build_cookie_header(cookie):
    parts = [f"{cookie.name}={cookie.value}", f"Path={cookie.path or '/'}"]
    if cookie.secure:
        parts.append("Secure")
    if cookie.has_nonstandard_attr("HttpOnly") or cookie._rest.get("HttpOnly"):
        parts.append("HttpOnly")
    if cookie.expires:
        try:
            parts.append(f"Expires={formatdate(cookie.expires, usegmt=True)}")
        except Exception:
            pass
    ss = cookie._rest.get("SameSite")
    if ss:
        parts.append(f"SameSite={ss}")
    return "; ".join(parts)


def _create_session(identifier, proxy_auth, force_http1):
    session = None
    try:
        session = tls_client.Session(
            client_identifier=identifier,
            random_tls_extension_order=True,
            force_http1=force_http1,
        )
    except Exception as e:
        if LOG_ENABLED:
            console.print(
                f"[yellow]⚠ Identifier '{identifier}' not supported "
                f"({type(e).__name__}). Falling back to {DEFAULT_IDENTIFIER}.[/]"
            )
        try:
            session = tls_client.Session(
                client_identifier=DEFAULT_IDENTIFIER,
                random_tls_extension_order=True,
                force_http1=force_http1,
            )
        except Exception:
            session = tls_client.Session(client_identifier=DEFAULT_IDENTIFIER)

    _apply_session_proxy(session, proxy_auth)
    return session


def get_session(sid, identifier, proxy_auth, force_http1):
    now = time.monotonic()
    with session_cache_lock:
        entry = session_cache.get(sid)
        if entry and (now - entry["last_used"]) < SESSION_TTL:
            entry["last_used"] = now
            sess = entry["session"]
            _apply_session_proxy(sess, proxy_auth)
            return sess, entry["lock"]

        session = _create_session(identifier, proxy_auth, force_http1)
        lock = threading.Lock()
        session_cache[sid] = {
            "session": session,
            "lock": lock,
            "last_used": now,
        }
        return session, lock


def _session_sweeper():
    while True:
        time.sleep(SWEEP_INTERVAL)
        now = time.monotonic()
        with session_cache_lock:
            expired = [
                sid for sid, entry in session_cache.items()
                if (now - entry["last_used"]) >= SESSION_TTL
            ]
            for sid in expired:
                del session_cache[sid]
            if expired and LOG_ENABLED:
                console.print(f"[dim]Sweeper removed {len(expired)} expired session(s)[/dim]")


threading.Thread(target=_session_sweeper, daemon=True).start()


def log_request_rich(method, target_url, status_code, browser_id, tag=""):
    if not LOG_ENABLED or method == "OPTIONS":
        return
    style = (
        "bold green" if 200 <= status_code < 300
        else ("bold yellow" if 300 <= status_code < 400 else "bold red")
    )
    try:
        host = target_url.split("/")[2]
        path = "/" + "/".join(target_url.split("/")[3:]).split("?")[0]
        if len(path) > 45:
            path = path[:45] + "..."
    except Exception:
        host, path = target_url[:30], ""
    prefix = f"[dim]({tag})[/] " if tag else ""
    console.print(f"{prefix}[{style}]{status_code}[/] [{method}] {host}{path} [dim]({browser_id})[/]")


# ============================================================================
# ENDPOINTS DE DIAGNÓSTICO
# ============================================================================
@app.route("/health", methods=["GET"])
def health():
    now = time.monotonic()
    with session_cache_lock:
        active = sum(1 for v in session_cache.values() if (now - v["last_used"]) < SESSION_TTL)
        total = len(session_cache)
    return {
        "status": "ok",
        "default_identifier": DEFAULT_IDENTIFIER,
        "profiles": PROFILES,
        "session_ttl": SESSION_TTL,
        "sweep_interval": SWEEP_INTERVAL,
        "sessions_total": total,
        "sessions_active": active,
        "log_enabled": LOG_ENABLED,
    }


@app.route("/identifiers", methods=["GET"])
def list_identifiers():
    live = []
    dead = []
    for ident in sorted(SUPPORTED_IDENTIFIERS):
        try:
            tls_client.Session(client_identifier=ident)
            live.append(ident)
        except Exception:
            dead.append(ident)
    return {
        "profiles": PROFILES,
        "live": live,
        "dead": dead,
        "default": DEFAULT_IDENTIFIER,
    }


@app.route("/sessions", methods=["GET"])
def list_sessions():
    now = time.monotonic()
    with session_cache_lock:
        data = [
            {
                "sid": sid,
                "idle_seconds": round(now - entry["last_used"], 2),
                "expires_in": round(SESSION_TTL - (now - entry["last_used"]), 2),
            }
            for sid, entry in session_cache.items()
            if (now - entry["last_used"]) < SESSION_TTL
        ]
    return {"count": len(data), "sessions": data}


# ============================================================================
# PROXY PRINCIPAL
# ============================================================================
@app.route("/", defaults={"path": ""},
           methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH", "HEAD"])
@app.route("/<path:path>",
           methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH", "HEAD"])
def proxy_handler(path):
    if request.method == "OPTIONS":
        return Response("", status=204)

    headers_incoming = request.headers

    target_url = headers_incoming.get("tls-virusnto-url")
    if not target_url:
        return "Error: Missing tls-virusnto-url", 400

    # SID: si no viene o está vacío, se genera automáticamente (16 chars alfanuméricos).
    sid_raw = headers_incoming.get("tls-virusnto-sid")
    if sid_raw and sid_raw.strip():
        sid = sid_raw.strip()
        sid_tag = f"sid:{sid[:8]}"
    else:
        sid = generate_sid(SID_LENGTH)
        sid_tag = f"auto-sid:{sid[:8]}"

    method = headers_incoming.get("tls-virusnto-method", request.method)
    chid_header = headers_incoming.get("tls-virusnto-chid")
    proxy_auth = headers_incoming.get("tls-virusnto-proxy")
    h1_order_str = headers_incoming.get("tls-virusnto-h1order")
    force_http1 = headers_incoming.get("tls-virusnto-force-http1") == "true"
    no_redirects = headers_incoming.get("tls-virusnto-no-redirects", "true") == "true"
    user_agent = headers_incoming.get("user-agent") or headers_incoming.get("User-Agent")

    identifier, tag = resolve_identifier(chid_header, user_agent)

    session, sess_lock = get_session(sid, identifier, proxy_auth, force_http1)

    req_headers = {}
    req_cookies = {}
    forbidden = {
        "host", "content-length", "connection", "accept-encoding",
        "x-virusnto-key",
        "tls-virusnto-url", "tls-virusnto-method", "tls-virusnto-chid",
        "tls-virusnto-proxy", "tls-virusnto-h1order",
        "tls-virusnto-force-http1", "tls-virusnto-no-redirects",
        "tls-virusnto-sid",
    }

    for k, v in headers_incoming.items():
        if k.lower() == "cookie":
            for pair in v.split(";"):
                pair = pair.strip()
                if "=" in pair:
                    n, val = pair.split("=", 1)
                    req_cookies[n.strip()] = val.strip()
        elif k.lower() not in forbidden:
            req_headers[k] = v

    # Garantiza que el header de respuesta refleje el SID usado/generado
    if h1_order_str:
        order = [h.strip().lower() for h in h1_order_str.split(",") if h.strip()]
        ordered = OrderedDict()
        remaining = dict(req_headers)
        for name in order:
            for k in list(remaining.keys()):
                if k.lower() == name:
                    ordered[k] = remaining.pop(k)
                    break
        for k, v in remaining.items():
            ordered[k] = v
        req_headers = ordered

    try:
        body = request.get_data()
        kwargs = dict(
            method=method,
            url=target_url,
            headers=req_headers,
            cookies=req_cookies,
            timeout_seconds=30,
            allow_redirects=not no_redirects,
        )
        if body:
            kwargs["data"] = body

        with sess_lock:
            response = session.execute_request(**kwargs)

        proxy_flag = "proxy:ON" if (proxy_auth and proxy_auth.strip()) else "proxy:OFF"
        log_request_rich(
            method, target_url, response.status_code,
            identifier, f"{tag} {sid_tag} {proxy_flag}"
        )

        flask_resp = Response(response.content, status=response.status_code)
        flask_resp.headers["tls-virusnto-sid"] = sid

        excluded = {
            "content-encoding", "content-length", "transfer-encoding",
            "connection", "set-cookie",
        }
        for k, v in response.headers.items():
            if k.lower() not in excluded:
                flask_resp.headers[k] = v

        sent_names = set()
        cookie_map = {}

        for cookie in response.cookies:
            flask_resp.headers.add("Set-Cookie", build_cookie_header(cookie))
            sent_names.add(cookie.name)
            cookie_map[cookie.name] = cookie.value

        with sess_lock:
            for cookie in session.cookies:
                if cookie.name not in sent_names:
                    flask_resp.headers.add("Set-Cookie", build_cookie_header(cookie))
                    cookie_map[cookie.name] = cookie.value

        if COOKIE_HEADER_ON and cookie_map:
            flask_resp.headers["X-VirusNTO-Cookies"] = json.dumps(cookie_map)

        if "x-csrf-token" in response.headers:
            flask_resp.headers["x-csrf-token"] = response.headers["x-csrf-token"]

        return flask_resp

    except Exception as e:
        with session_cache_lock:
            session_cache.pop(sid, None)
        console.print(f"[bold red]ERROR[/bold red] [dim]({sid_tag})[/dim] {type(e).__name__}: {e}")
        return f"Proxy Error: {type(e).__name__}: {e}", 500


if __name__ == "__main__":
    print_banner()
    app.run(host="0.0.0.0", port=PORT, threaded=True)