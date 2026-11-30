"""Shared connection settings for the CLI scripts.

  VP_BASE      server URL, default http://127.0.0.1:8000 (e.g. https://<app>.azurecontainerapps.io)
  VP_USER / VP_PASSWORD   sign in first when the server has login enabled
"""
import os

import httpx

BASE = os.environ.get("VP_BASE", "http://127.0.0.1:8000").rstrip("/")
if "://" not in BASE:
    BASE = "http://" + BASE
WS_BASE = BASE.replace("https://", "wss://").replace("http://", "ws://")


def client(timeout: float = 60) -> httpx.Client:
    c = httpx.Client(base_url=BASE, timeout=timeout)
    if os.environ.get("VP_USER") and os.environ.get("VP_PASSWORD"):
        r = c.post("/login", data={"username": os.environ["VP_USER"], "password": os.environ["VP_PASSWORD"]})
        if "vp_session" not in c.cookies:
            raise SystemExit(f"login failed ({r.status_code})")
    return c


def cookie_header(c: httpx.Client) -> dict[str, str]:
    v = c.cookies.get("vp_session")
    return {"Cookie": f"vp_session={v}"} if v else {}
