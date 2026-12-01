from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.gateway.external_skills import external_skill_names, run_skill_bindings

ALIAS = "skillhub-" + "a" * 32
SECOND = "skillhub-" + "b" * 32


def test_external_skill_names_only_consider_explicit_current_message_selections():
    message = SimpleNamespace(
        content=[{"type": "text", "text": f"/{ALIAS} analyze this"}],
        additional_kwargs={"skill_references": [SECOND, ALIAS, "../private", "local-skill"]},
    )
    assert external_skill_names(message) == (ALIAS, SECOND)
    message.content = f"reference /{ALIAS}"
    message.additional_kwargs = {}
    assert external_skill_names(message) == ()


def test_run_skill_bindings_require_complete_version_identity():
    binding = {"name": ALIAS, "version": "1.0.0", "version_id": "42", "fingerprint": "abc"}
    assert run_skill_bindings([binding]) == (binding,)
    assert not run_skill_bindings([dict(binding, name="../../secret")])
    assert not run_skill_bindings([dict(binding, version_id="")])


@pytest.mark.asyncio
async def test_resume_uses_current_employee_and_refuses_a_mismatched_pinned_version(monkeypatch):
    from app.gateway import external_skills

    binding = {"name": ALIAS, "version": "1.0.0", "version_id": "42", "fingerprint": "abc"}
    resolve = AsyncMock(return_value=dict(binding, fingerprint="different"))
    monkeypatch.setattr(external_skills, "get_identity_adapter", lambda: SimpleNamespace(resolve_run_skill=resolve))
    request = SimpleNamespace(state=SimpleNamespace(auth_source="session"))
    with pytest.raises(HTTPException, match="enterprise skill changed"):
        await external_skills.admit_external_skills(request, "employee", None, [binding])
    resolve.assert_awaited_once_with("employee", ALIAS, "1.0.0")


@pytest.mark.asyncio
async def test_non_web_requests_cannot_select_managed_skills(monkeypatch):
    from app.gateway import external_skills

    resolve = AsyncMock()
    monkeypatch.setattr(external_skills, "get_identity_adapter", lambda: SimpleNamespace(resolve_run_skill=resolve))
    request = SimpleNamespace(state=SimpleNamespace(auth_source="internal"))
    message = SimpleNamespace(content="hello", additional_kwargs={"skill_references": [ALIAS]})
    with pytest.raises(HTTPException) as error:
        await external_skills.admit_external_skills(request, "employee", message)
    assert error.value.status_code == 403
    resolve.assert_not_awaited()


def test_projection_cleanup_keeps_a_newer_runs_skill_copy(monkeypatch, tmp_path):
    from deerflow.skills import projection

    integrations = tmp_path / "integrations"
    injected = integrations / "skillhub" / ALIAS
    injected.mkdir(parents=True)
    (injected / "SKILL.md").write_text("scoped")
    ordinary = integrations / "other"
    ordinary.mkdir()
    monkeypatch.setattr(projection, "get_thread_skill_projection_paths", lambda *_: SimpleNamespace(public=tmp_path / "public", integrations=integrations))
    projection._write_manifest(tmp_path, "new", transient_owner="run-2")
    relative = (Path("skillhub") / ALIAS,)
    projection.remove_transient_thread_skills(None, "thread", "run-1", relative)
    assert injected.is_dir()
    projection.remove_transient_thread_skills(None, "thread", "run-2", relative)
    assert not injected.exists()
    assert ordinary.is_dir()
