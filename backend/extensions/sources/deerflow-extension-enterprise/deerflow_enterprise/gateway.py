"""Adapter for the host's optional operator identity boundary."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException

from deerflow_enterprise.catalog import CatalogError
from deerflow_enterprise.credentials import CredentialError
from deerflow_enterprise.service import get_service


async def _employee_client_ip(request):
    from app.gateway.routers.auth import _get_client_ip

    if request.client is None:
        raise CatalogError("The employee client address is unavailable.")
    return await _get_client_ip(request)


class EnterpriseIdentityAdapter:
    uses_credentials_cipher = True

    async def resolve_run_skill(self, owner, name, version=None):
        from deerflow_enterprise.skillhub_gateway import resolve_run_skill

        return await resolve_run_skill(owner, name, version)

    async def list_run_skills(self, owner):
        from deerflow_enterprise.skillhub_gateway import list_run_skills

        return await list_run_skills(owner)

    def run_skill_scope(self, owner, bindings, thread_id, run_id, config):
        from deerflow_enterprise.skillhub_gateway import run_skill_scope

        return run_skill_scope(owner, bindings, thread_id, run_id, config)

    async def signed_in(self, request, user, provider_id, provider_config, identity):
        service = await asyncio.to_thread(get_service)
        if provider_id != service.settings.provider_id:
            return
        try:
            await asyncio.to_thread(service.signed_in, str(user.id), identity, provider_config)
            if request.client is not None:
                try:
                    client_ip = await _employee_client_ip(request)
                    await asyncio.to_thread(service.record_ip, str(user.id), client_ip)
                except CatalogError:
                    # Recording an unavailable source address does not undo a
                    # successfully verified SSO identity.
                    pass
        except (CatalogError, CredentialError):
            raise HTTPException(403, "Enterprise sign-in could not be bound to a verified employee. Contact the administrator.") from None

    async def employee_id_for_profile(self, user) -> str | None:
        from app.gateway.auth.user_provisioning import oidc_placeholder_email
        from deerflow.config.app_config import get_app_config

        service = await asyncio.to_thread(get_service)
        provider_id = user.oauth_provider
        if provider_id != service.settings.provider_id or not user.oauth_id:
            return None
        config = await asyncio.to_thread(get_app_config, use_runtime_override=False)
        provider = config.auth.oidc.providers.get(provider_id)
        if provider is None or not provider.email_fallback_domain:
            return None
        if user.email != oidc_placeholder_email(provider_id, provider.issuer, user.oauth_id, provider.email_fallback_domain):
            return None
        owner = str(user.id)
        try:
            record = await asyncio.to_thread(service.store.profiles.load, owner)
            if record is None:
                record = await asyncio.to_thread(service.store.load, owner)
        except CredentialError:
            return None
        if not record or (record.get("provider"), record.get("issuer"), record.get("subject")) != (provider_id, provider.issuer, user.oauth_id):
            return None
        employee_id = record.get("employee_id")
        return employee_id if isinstance(employee_id, str) and employee_id else None

    async def signed_out(self, request, user):
        if user is not None:
            service = await asyncio.to_thread(get_service)
            await asyncio.to_thread(service.signed_out, str(user.id))

    @asynccontextmanager
    async def request_context(self, request, user):
        from deerflow.config.app_config import get_app_config, pop_current_app_config, push_current_app_config
        from deerflow.runtime.user_context import bind_authenticated_user

        path = request.url.path
        # Account/profile calls remain available if the model service is down.
        # The server-side model provider itself still rejects unbound calls.
        needs_models = any(word in path for word in ("/models", "/runs", "/suggestions", "/input-polish", "/compact", "/goal", "/summaries"))
        try:
            service = await asyncio.to_thread(get_service)
            from app.gateway.auth_disabled import AUTH_SOURCE_INTERNAL

            internal = getattr(request.state, "auth_source", None) == AUTH_SOURCE_INTERNAL
            if internal:
                from app.gateway.deps import get_local_provider
                from app.gateway.internal_auth import get_trusted_internal_owner_user_id

                owner = get_trusted_internal_owner_user_id(request)
                user = await get_local_provider().get_user(owner) if owner else None
            else:
                owner = str(user.id)
            is_admin = user is not None and getattr(user, "system_role", None) == "admin"
            employee_user = user is not None and not getattr(user, "disabled", False) and getattr(user, "oauth_provider", None) == service.settings.provider_id
            if employee_user and not is_admin and not internal and request.client is not None:
                try:
                    client_ip = await _employee_client_ip(request)
                    await asyncio.to_thread(service.record_ip, owner, client_ip)
                except CatalogError:
                    if needs_models:
                        raise
            if needs_models:
                base = await asyncio.to_thread(get_app_config, use_runtime_override=False)
                sso_only = service.settings.mode == "sso_only"
                if sso_only and (request.method not in {"GET", "HEAD"} or not path.rstrip("/").endswith("/models")):
                    raise HTTPException(503, "Model and tool runs are disabled during SSO-only acceptance.")
                if is_admin or sso_only:
                    scoped = base.model_copy(deep=True)
                    scoped.models = []
                    scoped._build_name_indexes()
                else:
                    if not employee_user:
                        raise CatalogError("Use enterprise SSO before using employee models.")
                    if internal:
                        employee = await asyncio.to_thread(service.last_employee, owner)
                        client_ip = employee.client_ip
                    elif request.client is None:
                        raise CatalogError("The employee client address is unavailable.")
                    scoped = await asyncio.to_thread(service.app_config, base, owner, client_ip)
        except (CatalogError, CredentialError):
            raise HTTPException(403, "Your employee models are unavailable. Check enterprise sign-in and model authorization.") from None
        if not needs_models:
            yield
            return
        push_current_app_config(scoped)
        try:
            with bind_authenticated_user(owner):
                yield
        finally:
            pop_current_app_config()
