"""Single fixed username/password login for hosted deployments.

Enabled only when APP_USERNAME and APP_PASSWORD are set (local dev stays open). A successful
login sets an HMAC-signed session cookie; every HTTP request and the live WebSocket must carry it
(browsers send same-origin cookies on the WebSocket handshake, unlike Basic-auth credentials).

  APP_USERNAME / APP_PASSWORD   the credentials
  SESSION_SECRET                cookie signing key (default: derived from the password, so changing
                                the password logs everyone out)
  SESSION_HOURS                 session lifetime, default 12
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import os
import time
from urllib.parse import parse_qs, quote

COOKIE = "vp_session"
OPEN_PATHS = {"/login", "/logout", "/healthz"}


def _cfg() -> tuple[str, str] | None:
    u, p = os.environ.get("APP_USERNAME"), os.environ.get("APP_PASSWORD")
    return (u, p) if u and p else None


def _secret(password: str) -> bytes:
    s = os.environ.get("SESSION_SECRET")
    return s.encode() if s else hashlib.sha256(b"vp-session|" + password.encode()).digest()


def _sign(user: str, exp: int, password: str) -> str:
    msg = f"{user}|{exp}"
    mac = hmac.new(_secret(password), msg.encode(), hashlib.sha256).hexdigest()
    return f"{msg}|{mac}"


def _valid(token: str, cfg: tuple[str, str]) -> bool:
    try:
        user, exp, mac = token.rsplit("|", 2)
        good = _sign(user, int(exp), cfg[1]).rsplit("|", 1)[1]
        return hmac.compare_digest(mac, good) and user == cfg[0] and int(exp) > time.time()
    except Exception:
        return False


def _cookies(scope) -> dict[str, str]:
    raw = next((v.decode("latin-1") for k, v in scope.get("headers", []) if k == b"cookie"), "")
    out = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out[k] = v
    return out


def _page(error: str = "", nxt: str = "/") -> bytes:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · voiceplayground</title>
<style>
 body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f5f5f4;font:15px system-ui,-apple-system,"Segoe UI",sans-serif;color:#1c1c1c}}
 form{{background:#fff;border:1px solid #e4e4e2;border-radius:12px;padding:28px 28px 24px;width:300px;box-shadow:0 1px 2px #0000000d}}
 h1{{font-size:18px;margin:0 0 18px}} label{{display:block;font-size:13px;color:#555;margin:12px 0 4px}}
 input{{width:100%;box-sizing:border-box;padding:9px 10px;border:1px solid #d4d4d2;border-radius:8px;font:inherit}}
 button{{margin-top:20px;width:100%;padding:10px;border:0;border-radius:8px;background:#2b6fd6;color:#fff;font:inherit;font-weight:600;cursor:pointer}}
 .err{{color:#b42318;font-size:13px;margin:12px 0 0}}
</style></head><body>
<form method="post" action="/login"><h1>voiceplayground</h1>
<input type="hidden" name="next" value="{html.escape(nxt)}">
<label for="u">Username</label><input id="u" name="username" autocomplete="username" autofocus required>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
{err}<button type="submit">Sign in</button></form></body></html>""".encode()


def _safe_next(n: str) -> str:
    return n if n.startswith("/") and not n.startswith("//") else "/"


class LoginMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        cfg = _cfg()
        if cfg is None or scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if scope["type"] == "http" and path in OPEN_PATHS:
            return await self._open(scope, receive, send, cfg)
        if _valid(_cookies(scope).get(COOKIE, ""), cfg):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()  # websocket.connect
            return await send({"type": "websocket.close", "code": 4401})
        if path.startswith("/api/"):
            return await self._respond(send, 401, b'{"detail":"not signed in"}', "application/json")
        nxt = path + (("?" + scope["query_string"].decode()) if scope.get("query_string") else "")
        return await self._respond(send, 302, b"", headers=[(b"location", f"/login?next={quote(nxt)}".encode())])

    async def _open(self, scope, receive, send, cfg):
        path, method = scope["path"], scope["method"]
        if path == "/healthz":
            return await self._respond(send, 200, b"ok", "text/plain")
        if path == "/logout":
            return await self._respond(send, 302, b"", headers=[
                (b"location", b"/login"), (b"set-cookie", f"{COOKIE}=; Path=/; Max-Age=0".encode())])
        qs = parse_qs(scope.get("query_string", b"").decode())
        if method != "POST":
            return await self._respond(send, 200, _page(nxt=_safe_next(qs.get("next", ["/"])[0])), "text/html; charset=utf-8")
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body") or len(body) > 16384:
                break
        form = parse_qs(body.decode("utf-8", "replace"))
        user, pw = form.get("username", [""])[0], form.get("password", [""])[0]
        nxt = _safe_next(form.get("next", ["/"])[0])
        ok = hmac.compare_digest(user.encode(), cfg[0].encode()) & hmac.compare_digest(pw.encode(), cfg[1].encode())
        if not ok:
            await asyncio.sleep(1.0)  # slow down guessing
            return await self._respond(send, 401, _page("Wrong username or password.", nxt), "text/html; charset=utf-8")
        hours = float(os.environ.get("SESSION_HOURS", "12"))
        exp = int(time.time() + hours * 3600)
        secure = "; Secure" if scope.get("scheme") == "https" or _header(scope, b"x-forwarded-proto") == "https" else ""
        cookie = f"{COOKIE}={_sign(cfg[0], exp, cfg[1])}; Path=/; Max-Age={int(hours * 3600)}; HttpOnly; SameSite=Lax{secure}"
        return await self._respond(send, 302, b"", headers=[(b"location", nxt.encode()), (b"set-cookie", cookie.encode())])

    @staticmethod
    async def _respond(send, status, body, ctype=None, headers=None):
        h = list(headers or [])
        if ctype:
            h.append((b"content-type", ctype.encode()))
        h.append((b"content-length", str(len(body)).encode()))
        h.append((b"cache-control", b"no-store"))
        await send({"type": "http.response.start", "status": status, "headers": h})
        await send({"type": "http.response.body", "body": body})


def _header(scope, name: bytes) -> str:
    return next((v.decode() for k, v in scope.get("headers", []) if k == name), "")
