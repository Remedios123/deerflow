from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI

from deerflow_enterprise.catalog import CatalogClient, CatalogError
from deerflow_enterprise.credentials import CredentialStore
from deerflow_enterprise.service import EnterpriseService, Settings


@pytest.mark.asyncio
async def test_sso_only_catalog_and_profile_do_not_call_model_service(tmp_path, monkeypatch):
    import app.gateway.auth.config as auth_config_module
    import app.gateway.auth_middleware as auth_middleware
    import app.gateway.deps as deps
    import app.gateway.identity_adapter as host_adapter
    import app.gateway.routers.models as models_router
    import deerflow.config.app_config as config_module
    from app.gateway.auth.config import AuthConfig
    from app.gateway.auth.jwt import create_access_token
    from app.gateway.auth.models import User
    from deerflow.config.app_config import AppConfig

    import deerflow_enterprise.gateway as gateway
    from deerflow_enterprise.gateway import EnterpriseIdentityAdapter

    settings = Settings("https://model-auth.example/resolve", {"models.example"}, mode="sso_only")

    def no_model_network(request):
        pytest.fail("SSO-only acceptance must never contact the model service")

    user = User(email="employee@example.com", oauth_provider="mcp-gateway", oauth_id="subject-a")
    owner = str(user.id)
    service = EnterpriseService(settings, CredentialStore(tmp_path, Fernet(Fernet.generate_key())), CatalogClient(settings.resolve_url, settings.model_hosts, transport=httpx.MockTransport(no_model_network)), owner_validator=lambda _: user)
    service.signed_in(owner, SimpleNamespace(subject="subject-a", claims={"employee_id": "000123"}, tokens={"access_token": "staff", "expires_in": 600}), SimpleNamespace(issuer="https://sso.example"))
    base = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    monkeypatch.setattr(config_module, "_app_config", base)
    monkeypatch.setattr(config_module, "_app_config_is_custom", True)
    monkeypatch.setattr(gateway, "get_service", lambda: service)
    monkeypatch.setattr(host_adapter, "get_identity_adapter", lambda: EnterpriseIdentityAdapter())
    monkeypatch.setattr(auth_middleware, "is_auth_disabled", lambda: False)
    monkeypatch.setattr(auth_config_module, "_auth_config", AuthConfig(jwt_secret="sso-only-test-secret-with-at-least-32-characters"))

    async def get_user(user_id):
        return user if user_id == owner else None

    monkeypatch.setattr(deps, "get_local_provider", lambda: SimpleNamespace(get_user=get_user))
    app = FastAPI()
    app.add_middleware(auth_middleware.AuthMiddleware)
    app.include_router(models_router.router)

    @app.get("/api/account-test")
    async def account():
        return {"ok": True}

    @app.post("/api/runs/test")
    async def forbidden_run():
        pytest.fail("An SSO-only deployment must refuse runs before admission")

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1)), base_url="http://test") as client:
            client.cookies.set("access_token", create_access_token(owner, token_version=user.token_version))
            response = await client.get("/api/models")
            assert response.status_code == 200, response.text
            assert response.json()["models"] == []
            assert (await client.get("/api/account-test")).status_code == 200
            assert (await client.post("/api/runs/test")).status_code == 503
        assert service.last_employee(owner).client_ip == "127.0.0.1"
        with pytest.raises(CatalogError):
            service.app_config(base, owner, "127.0.0.1")
    finally:
        service.close()
