"""Routes and a run-scoped view for the operator's SkillHub integration."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path

from app.gateway.auth_disabled import AUTH_SOURCE_SESSION
from deerflow.skills.parser import parse_skill_file
from deerflow.skills.projection import remove_transient_thread_skills
from deerflow.skills.storage.user_scoped_skill_storage import UserScopedSkillStorage
from deerflow.skills.types import SkillCategory
from deerflow.utils.file_io import await_drained
from deerflow_extension_api import AgentRunError
from deerflow_extension_api.auth import resolve_principal
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, StrictBool

from deerflow_enterprise.skillhub import SkillHubError, SkillHubNamespaceScope, get_skillhub

router = APIRouter(prefix="/api/skills/skillhub", tags=["enterprise-skills"])


class SelectionRequest(BaseModel):
    enabled: StrictBool


def _owner(request: Request) -> str:
    principal = resolve_principal(request)
    if principal is None or getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        raise HTTPException(403, {"code": "account_required", "message": "Sign in with your enterprise account."})
    return principal.user_id


def _service():
    service = get_skillhub()
    if service is None:
        raise HTTPException(404, {"code": "disabled", "message": "Enterprise skills are disabled."})
    return service


def _error_code(error: SkillHubError) -> str:
    key = error.code.rsplit(".", 1)[-1]
    if ".account." in error.code and key in {"required", "pending", "blocked"}:
        return "account_" + key
    if key in {"account_required", "account_pending", "account_blocked", "disabled"}:
        return key
    return "unavailable" if error.status >= 500 else "skill_unavailable"


def _gateway_error(error: SkillHubError) -> HTTPException:
    code = _error_code(error)
    status = {"account_required": 403, "account_pending": 403, "account_blocked": 403, "disabled": 404, "unavailable": 503, "skill_unavailable": 409}[code]
    return HTTPException(status, {"code": code, "message": error.message})


async def _request_call(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except SkillHubError as error:
        raise _gateway_error(error) from None


@router.get("/status")
async def status(request: Request, response: Response):
    _owner(request)
    response.headers["Cache-Control"] = "private, no-store"
    service = await _request_call(get_skillhub)
    return {
        "enabled": service is not None,
        "login_url": service.login_url + "/login" if service else None,
        "publish_url": service.login_url + "/dashboard/publish" if service else None,
    }


@router.get("/catalog")
async def catalog(
    request: Request,
    response: Response,
    q: str = Query("", max_length=200),
    page: int = Query(0, ge=0, le=10000),
    namespace_scope: SkillHubNamespaceScope | None = Query(None, alias="namespaceScope"),
):
    owner = _owner(request)
    response.headers["Cache-Control"] = "private, no-store"
    service = await _request_call(_service)
    return await _request_call(service.catalog, owner, q, page, namespace_scope)


@router.put("/selection/{namespace}/{slug}")
async def set_selection(namespace: str, slug: str, body: SelectionRequest, request: Request, response: Response):
    owner = _owner(request)
    response.headers["Cache-Control"] = "private, no-store"
    service = await _request_call(_service)
    return await _request_call(service.set_selection, owner, namespace, slug, body.enabled)


def _exact_binding(name, metadata):
    return {"name": name, "version": str(metadata["version"]), "version_id": str(metadata["version_id"]), "fingerprint": str(metadata["fingerprint"])}


def _run_call(fn, *args):
    try:
        service = get_skillhub()
        if service is None:
            raise AgentRunError(403, "Enterprise skills are disabled.")
        return fn(service, *args)
    except SkillHubError as error:
        rejection = _gateway_error(error)
        raise AgentRunError(rejection.status_code, error.message) from None


async def resolve_run_skill(owner: str, name: str, version: str | None = None):
    metadata = await asyncio.to_thread(_run_call, lambda svc: svc.resolve_selection(owner, name, expected_version=version))
    return _exact_binding(name, metadata)


async def list_run_skills(owner: str):
    return await asyncio.to_thread(_run_call, lambda svc: svc.list_enabled(owner))


class RunSkillStorage(UserScopedSkillStorage):
    def __init__(self, owner, config, run_id, skills):
        super().__init__(owner, container_path=config.skills.container_path, app_config=config)
        self.transient_projection_owner = run_id
        self.run_skills = skills

    def load_skills(self, *, enabled_only=False):
        ordinary = super().load_skills(enabled_only=enabled_only)
        if {skill.name for skill in ordinary}.intersection(skill.name for skill in self.run_skills):
            raise AgentRunError(409, "An enterprise skill identifier conflicts with an existing skill.")
        return ordinary + self.run_skills


def _materialize(stack, owner, bindings, run_id, config):
    def prepare(service):
        skills = []
        for selection in bindings:
            name = selection["name"]
            metadata, directory = stack.enter_context(service.prepare(owner, name, expected_version=selection["version"]))
            if _exact_binding(name, metadata) != selection:
                raise AgentRunError(409, "The enterprise skill version changed. Select an available version and retry.")
            path = Path("skillhub") / name
            skill = parse_skill_file(directory / "SKILL.md", SkillCategory.INTEGRATION, relative_path=path)
            if skill is None:
                raise AgentRunError(409, "The enterprise skill package is invalid.")
            skills.append(replace(skill, name=name, enabled=True))
        return RunSkillStorage(owner, config, run_id, skills)

    from deerflow.sandbox import get_sandbox_provider

    if not get_sandbox_provider().supports_agent_skill_isolation:
        raise AgentRunError(503, "The configured sandbox cannot isolate enterprise skills.")
    return _run_call(prepare)


@asynccontextmanager
async def run_skill_scope(owner, bindings, thread_id, run_id, config):
    stack = ExitStack()
    storage = None
    try:
        storage = await await_drained(asyncio.to_thread(_materialize, stack, owner, bindings, run_id, config))
        yield storage
    finally:
        try:
            if storage is not None:
                await await_drained(
                    asyncio.to_thread(
                        remove_transient_thread_skills,
                        storage,
                        thread_id,
                        run_id,
                        tuple(skill.relative_path for skill in storage.run_skills),
                    )
                )
        finally:
            await await_drained(asyncio.to_thread(stack.close))
