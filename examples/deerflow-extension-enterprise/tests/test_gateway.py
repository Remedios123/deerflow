import asyncio
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI

from deerflow_enterprise.catalog import CatalogClient
from deerflow_enterprise.credentials import CredentialStore
from deerflow_enterprise.gateway import EnterpriseIdentityAdapter
from deerflow_enterprise.service import EnterpriseService, Settings


@pytest.mark.asyncio
async def test_asgi_model_list_and_detached_task_keep_authenticated_employee_scope(tmp_path, monkeypatch):
    import app.gateway.auth.config as auth_config_module
    import app.gateway.auth_middleware as auth_middleware
    import app.gateway.deps as deps
    import app.gateway.identity_adapter as host_adapter
    import app.gateway.routers.admin_users as admin_users
    import app.gateway.routers.auth as auth_router
    import app.gateway.routers.models as models_router
    import deerflow.config.app_config as config_module
    from app.gateway.auth.config import AuthConfig
    from app.gateway.auth.jwt import create_access_token
    from app.gateway.auth.models import User
    from deerflow.config.app_config import AppConfig, get_app_config
    from deerflow.config.auth_config import OIDCProviderConfig
    from deerflow.runtime.user_context import get_authenticated_user_id

    import deerflow_enterprise.gateway as gateway

    settings = Settings("https://models.example/resolve", {"192.0.2.10"})

    def resolve(request):
        account = json.loads(request.content)["userName"]
        return httpx.Response(
            200,
            json={
                "state": True,
                "value": [{"modelId": "model-" + account, "modelValue": "wire-" + account, "modelName": "Employee model", "baseUrl": "http://192.0.2.10/", "apiKey": "sentinel-" + account, "maxOutputTokens": 100, "maxContextTokens": 1000}],
            },
        )

    service = EnterpriseService(settings, CredentialStore(tmp_path, Fernet(Fernet.generate_key())), CatalogClient(settings.resolve_url, settings.model_hosts, transport=httpx.MockTransport(resolve)))
    users = {name: User(email=f"{name}@example.com", oauth_provider="mcp-gateway", oauth_id="subject-" + name) for name in ("alice", "bob")}
    users["admin"] = User(email="admin@example.com", system_role="admin")
    service.owner_validator = lambda owner: next((user for user in users.values() if str(user.id) == owner), None)
    provider = OIDCProviderConfig(display_name="CAS", issuer="https://sso.example/realms/staff", client_id="test", email_fallback_domain="sso.internal")
    identity_key = f"mcp-gateway\0{provider.issuer}\0{users['alice'].oauth_id}"
    users["alice"].email = f"sso-{hashlib.sha256(identity_key.encode()).hexdigest()[:32]}@sso.internal"
    for name in ("alice", "bob"):
        user = users[name]
        service.signed_in(str(user.id), SimpleNamespace(subject="subject-" + name, claims={"employee_id": name}, tokens={"access_token": "staff-" + name, "expires_in": 600}), provider)
    base = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    base.auth.oidc.providers["mcp-gateway"] = provider
    monkeypatch.setattr(config_module, "_app_config", base)
    monkeypatch.setattr(config_module, "_app_config_is_custom", True)
    monkeypatch.setattr(gateway, "get_service", lambda: service)
    monkeypatch.setattr(host_adapter, "get_identity_adapter", lambda: EnterpriseIdentityAdapter())
    monkeypatch.setattr(auth_middleware, "is_auth_disabled", lambda: False)
    monkeypatch.setattr(auth_config_module, "_auth_config", AuthConfig(jwt_secret="enterprise-asgi-test-secret-at-least-32-characters"))

    async def stored_user(user_id):
        return next((user for user in users.values() if str(user.id) == str(user_id)), None)

    monkeypatch.setattr(deps, "get_local_provider", lambda: SimpleNamespace(get_user=stored_user))
    cookies = {name: create_access_token(str(user.id), token_version=user.token_version) for name, user in users.items()}
    app = FastAPI()
    app.add_middleware(auth_middleware.AuthMiddleware)
    app.include_router(models_router.router)
    app.include_router(auth_router.router)
    app.include_router(admin_users.router)

    async def list_users():
        return list(users.values())

    app.dependency_overrides[admin_users.get_user_repository] = lambda: SimpleNamespace(list_users=list_users)
    release = asyncio.Event()
    tasks = []

    @app.post("/api/runs/owner-test")
    async def start():
        async def detached():
            await release.wait()
            return get_authenticated_user_id(), get_app_config().models[0].name

        tasks.append(asyncio.create_task(detached()))
        return {"ok": True}

    try:
        transport = httpx.ASGITransport(app=app, client=("10.1.1.2", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for name in ("alice", "bob"):
                client.cookies.set("access_token", cookies[name])
                profile = await client.get("/api/v1/auth/me")
                assert profile.status_code == 200, profile.text
                assert profile.json().get("employee_id") == ("alice" if name == "alice" else None)
                assert profile.json()["email"] == users[name].email
                assert "staff-" not in profile.text
                response = await client.get("/api/models")
                assert response.status_code == 200, response.text
                models = response.json()["models"]
                assert [(item["name"], item["model"], item["display_name"]) for item in models] == [("model-" + name, "model-" + name, "Employee model")]
                assert "sentinel-" not in response.text and "proof" not in response.text
                response = await client.post("/api/runs/owner-test")
                assert response.status_code == 200, response.text
            client.cookies.set("access_token", cookies["admin"])
            profile = await client.get("/api/v1/auth/me")
            assert profile.status_code == 200, profile.text
            assert profile.json().get("employee_id") is None
            response = await client.get("/api/models")
            assert response.status_code == 200, response.text
            assert response.json()["models"] == []
            release.set()
            assert await asyncio.gather(*tasks) == [(str(users[name].id), "model-" + name) for name in ("alice", "bob")]
            monkeypatch.setenv("AUTH_TRUSTED_PROXIES", "127.0.0.1")
            # A direct caller cannot choose its IP through a forged header.
            client.cookies.set("access_token", cookies["alice"])
            response = await client.get("/api/models", headers={"X-Real-IP": "10.9.9.9"})
            assert response.status_code == 200, response.text
            assert service.last_employee(str(users["alice"].id)).client_ip == "10.1.1.2"
            proxied = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
            async with httpx.AsyncClient(transport=proxied, base_url="http://test") as proxy:
                proxy.cookies.set("access_token", cookies["alice"])
                response = await proxy.get("/api/models", headers={"X-Real-IP": "10.1.1.3"})
                assert response.status_code == 200, response.text
                assert service.last_employee(str(users["alice"].id)).client_ip == "10.1.1.3"
                response = await proxy.get("/api/models")
                assert response.status_code == 200
                assert service.last_employee(str(users["alice"].id)).client_ip == "127.0.0.1"
            # Scheduler calls have no browser connection. Only an internal token
            # plus a real employee owner can reuse the last browser IP.
            from app.gateway.internal_auth import create_internal_auth_headers

            client.cookies.clear()
            internal = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
            async with httpx.AsyncClient(transport=internal, base_url="http://test") as worker:
                response = await worker.get("/api/models", headers=create_internal_auth_headers(owner_user_id=str(users["alice"].id)))
                assert response.status_code == 200, response.text
                assert response.json()["models"][0]["name"] == "model-alice"
                assert service.last_employee(str(users["alice"].id)).client_ip == "127.0.0.1"
                response = await worker.get("/api/models", headers=create_internal_auth_headers())
                assert response.status_code == 403
            client.cookies.set("access_token", cookies["bob"])
            response = await client.get("/api/v1/admin/users")
            assert response.status_code == 403
            service.signed_out(str(users["alice"].id))
            assert service.store.load(str(users["alice"].id)) is None
            client.cookies.set("access_token", cookies["admin"])
            response = await client.get("/api/v1/admin/users")
            assert response.status_code == 200, response.text
            profiles = {row["id"]: row for row in response.json()}
            assert profiles[str(users["alice"].id)]["employee_id"] == "alice"
            assert profiles[str(users["bob"].id)].get("employee_id") is None
            assert "staff-" not in response.text
        assert get_app_config() is base
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        service.close()
