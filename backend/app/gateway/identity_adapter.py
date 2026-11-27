"""Optional operator-installed identity integration at authenticated boundaries.

The adapter is loaded only from a process environment setting, never an HTTP
request or API-writable configuration. An unset setting preserves upstream
behavior. Implementations own their async request scope and OIDC persistence.
"""

from __future__ import annotations

import importlib
import os
from functools import lru_cache


@lru_cache(maxsize=1)
def _load(path: str):
    module, separator, name = path.partition(":")
    if not separator or not module or not name:
        raise RuntimeError("DEER_FLOW_IDENTITY_ADAPTER must be module:factory")
    adapter = getattr(importlib.import_module(module), name)()
    if not all(callable(getattr(adapter, method, None)) for method in ("request_context", "signed_in", "signed_out")):
        raise RuntimeError("The configured identity adapter does not implement the required contract")
    return adapter


def get_identity_adapter():
    path = os.environ.get("DEER_FLOW_IDENTITY_ADAPTER", "").strip()
    return _load(path) if path else None


async def employee_id_for_profile(user) -> str | None:
    if not getattr(user, "oauth_provider", None):
        return None
    lookup = getattr(get_identity_adapter(), "employee_id_for_profile", None)
    return await lookup(user) if callable(lookup) else None


async def call_with_identity_adapter(request, user, call_next):
    from fastapi import HTTPException
    from starlette.responses import JSONResponse

    adapter = get_identity_adapter()
    if adapter is None:
        return await call_next(request)
    try:
        async with adapter.request_context(request, user):
            return await call_next(request)
    except HTTPException as error:
        return JSONResponse(status_code=error.status_code, content={"detail": error.detail}, headers=error.headers)
