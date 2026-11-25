from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from deerflow_enterprise.catalog import CatalogClient, CatalogError
from deerflow_enterprise.credentials import CredentialStore
from deerflow_enterprise.service import EnterpriseService, Settings


def test_background_scope_uses_last_verified_ip_and_restores_context(tmp_path, monkeypatch):
    import deerflow.config.app_config as config_module
    from deerflow.config.app_config import AppConfig, get_app_config
    from deerflow.runtime.user_context import get_authenticated_user_id

    bodies = []

    def resolve(request):
        import json

        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"state": True, "value": [{"modelId": "flash", "modelValue": "wire-flash", "modelName": "Flash", "baseUrl": "https://newapi.example/", "apiKey": "sentinel-private", "maxOutputTokens": 100, "maxContextTokens": 1000}]}
        )

    settings = Settings("https://resolve.example/", {"newapi.example"})
    user = SimpleNamespace(id="owner-a", disabled=False, oauth_provider="mcp-gateway", oauth_id="subject-a", system_role="user")
    service = EnterpriseService(settings, CredentialStore(tmp_path, Fernet(Fernet.generate_key())), CatalogClient(settings.resolve_url, settings.model_hosts, transport=httpx.MockTransport(resolve)), owner_validator=lambda owner: user)
    base = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    monkeypatch.setattr(config_module, "_app_config", base)
    monkeypatch.setattr(config_module, "_app_config_is_custom", True)
    try:
        service.signed_in("owner-a", SimpleNamespace(subject="subject-a", claims={"employee_id": "000123"}, tokens={"access_token": "staff", "expires_in": 600}), SimpleNamespace(issuer="https://sso.example"))
        service.record_ip("owner-a", "10.1.1.2")
        reference = service.background_reference("owner-a")
        # A later authenticated browser request changes the known IP. A queued
        # job uses the latest recorded IP, not its stale or server source IP.
        service.record_ip("owner-a", "10.1.1.3")
        with service.background_scope(reference):
            assert get_authenticated_user_id() == "owner-a"
            assert get_app_config().models[0].name == "flash"
            assert bodies[-1]["clientIps"] == ["10.1.1.3"]
        assert get_authenticated_user_id() is None
        assert get_app_config() is base
        service.signed_out("owner-a")
        with pytest.raises(CatalogError):
            with service.background_scope(reference):
                pytest.fail("A signed-out employee must not authorize background calls")
    finally:
        service.close()


def test_background_without_trusted_ip_is_not_fabricated(tmp_path):
    settings = Settings("https://resolve.example/", {"newapi.example"})
    service = EnterpriseService(settings, CredentialStore(tmp_path, Fernet(Fernet.generate_key())), CatalogClient(settings.resolve_url, settings.model_hosts))
    try:
        service.signed_in("owner-a", SimpleNamespace(subject="subject-a", claims={"employee_id": "000123"}, tokens={"access_token": "staff", "expires_in": 600}), SimpleNamespace(issuer="https://sso.example"))
        with pytest.raises(CatalogError):
            service.background_reference("owner-a")
        service.record_ip("owner-a", "127.0.0.1")
        assert service.last_employee("owner-a").client_ip == "127.0.0.1"
    finally:
        service.close()
