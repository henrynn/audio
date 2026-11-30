"""Auth headers for Azure Speech / Azure OpenAI resources (API key or Microsoft Entra)."""
from __future__ import annotations

import asyncio
import threading
import time

from .config import Resource

SCOPES = {
    "speech": "https://cognitiveservices.azure.com/.default",
    "aoai": "https://ai.azure.com/.default",
    "foundry": "https://cognitiveservices.azure.com/.default",  # MAI realtime on services.ai.azure.com
}

_token_cache: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()
_cred = None


def _get_token_sync(scope: str) -> str:
    """Sync DefaultAzureCredential (the async one needs aiohttp); cached per scope."""
    global _cred
    with _lock:
        cached = _token_cache.get(scope)
        if cached and cached[1] - time.time() > 300:
            return cached[0]
        if _cred is None:
            try:
                from azure.identity import DefaultAzureCredential
            except ImportError as e:  # pragma: no cover
                raise RuntimeError("auth: entra requires azure-identity (uv sync --extra entra)") from e
            _cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        tok = _cred.get_token(scope)
        _token_cache[scope] = (tok.token, float(tok.expires_on))
        return tok.token


def credential():
    """Shared sync DefaultAzureCredential (for Speech SDK token_credential=...)."""
    global _cred
    with _lock:
        if _cred is None:
            from azure.identity import DefaultAzureCredential

            _cred = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        return _cred


async def entra_token(scope: str) -> str:
    return await asyncio.to_thread(_get_token_sync, scope)


async def auth_headers(res: Resource) -> dict[str, str]:
    if res.auth == "entra":
        return {"Authorization": f"Bearer {await entra_token(SCOPES[res.kind])}"}
    if res.kind == "speech":
        return {"Ocp-Apim-Subscription-Key": res.key}
    return {"api-key": res.key}
