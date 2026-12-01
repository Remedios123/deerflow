"""Gateway admission for operator-provided, explicitly selected run skills."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from deerflow_extension_api import AgentRunError
from fastapi import HTTPException

from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from app.gateway.identity_adapter import get_identity_adapter
from deerflow.skills.slash import parse_slash_skill_reference

RUN_SKILLS_METADATA = "deerflow_external_skills"
_ALIAS = re.compile(r"skillhub-[0-9a-f]{32}\Z")
_FIELDS = ("name", "version", "version_id", "fingerprint")


def _managed_name(value: object) -> bool:
    return isinstance(value, str) and _ALIAS.fullmatch(value) is not None


def external_skill_names(message: Any | None) -> tuple[str, ...]:
    if message is None:
        return ()
    content = message.content
    if isinstance(content, list):
        content = "\n".join(block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str))
    slash = parse_slash_skill_reference(content) if isinstance(content, str) else None
    references = message.additional_kwargs.get("skill_references", [])
    candidates = ([slash.name] if slash else []) + (references if isinstance(references, list) else [])
    return tuple(dict.fromkeys(value for value in candidates if _managed_name(value)))


def run_skill_bindings(raw: object) -> tuple[dict[str, str], ...]:
    if not isinstance(raw, list) or len(raw) > 16:
        return ()
    items = []
    for row in raw:
        if not isinstance(row, Mapping) or not _managed_name(row.get("name")) or any(not isinstance(row.get(key), str) or not row[key] or len(row[key]) > 256 for key in _FIELDS):
            return ()
        items.append({key: row[key] for key in _FIELDS})
    return tuple(items)


def _failure(message: str, status: int = 409) -> HTTPException:
    return HTTPException(status, {"code": "external_skill_unavailable", "message": message})


async def admit_external_skills(request, owner: str | None, message, previous: object = None) -> tuple:
    names = external_skill_names(message)
    bindings = run_skill_bindings(previous)
    if previous is not None and not bindings:
        raise _failure("The enterprise skill selection for this run could not be restored.")
    if not bindings and not names:
        return ()
    if len(names) > 16:
        raise _failure("Select at most 16 enterprise skills per message.", 422)
    resolve = getattr(get_identity_adapter(), "resolve_run_skill", None)
    if not owner or getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION or not callable(resolve):
        raise _failure("Enterprise skills require an authenticated web session.", 403)
    try:
        if bindings:
            for item in bindings:
                if item != await resolve(owner, item["name"], item["version"]):
                    raise _failure("The selected enterprise skill changed. Select an available version and try again.")
            return bindings
        return tuple([await resolve(owner, name) for name in names])
    except AgentRunError as error:
        raise _failure(str(error), error.status_code) from None


async def list_external_skills(request, user) -> list[dict]:
    if user is None or getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        return []
    lookup = getattr(get_identity_adapter(), "list_run_skills", None)
    if not callable(lookup):
        return []
    try:
        return await lookup(str(user.id))
    except AgentRunError:
        return []
