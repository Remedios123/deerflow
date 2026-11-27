import json
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from deerflow_enterprise.catalog import CatalogClient, CatalogError
from deerflow_enterprise.credentials import CredentialStore
from deerflow_enterprise.service import EnterpriseService, Settings


def configured(tmp_path, handler):
    settings = Settings(resolve_url="https://models.example/resolve", model_hosts={"192.0.2.10"})
    client = CatalogClient(settings.resolve_url, settings.model_hosts, transport=httpx.MockTransport(handler))
    store = CredentialStore(tmp_path, Fernet(Fernet.generate_key()))
    provider = SimpleNamespace(issuer="https://sso.example/realms/staff", client_id="deerflow", client_secret="client-secret", token_endpoint_auth_method="client_secret_post", token_endpoint=None)
    service = EnterpriseService(
        settings, store, client, provider_loader=lambda: provider, transport=httpx.MockTransport(handler), owner_validator=lambda owner: SimpleNamespace(id=owner, disabled=False, oauth_provider="mcp-gateway", oauth_id="subject-a")
    )
    return service, store, provider


def identity(employee="000123"):
    return SimpleNamespace(subject="subject-a", claims={"employee_id": employee}, tokens={"access_token": "staff-access", "refresh_token": "staff-refresh", "expires_in": 600})


def test_foreground_grant_keeps_sealed_request_ip(tmp_path):
    def resolve(request):
        ip = json.loads(request.content)["clientIps"][0]
        return httpx.Response(
            200, json={"state": True, "value": [{"modelId": "flash", "modelValue": "wire-flash", "modelName": "Flash", "baseUrl": "http://192.0.2.10/", "apiKey": "key-" + ip, "maxOutputTokens": 100, "maxContextTokens": 1000}]}
        )

    from deerflow.config.app_config import AppConfig

    service, _, provider = configured(tmp_path, resolve)
    try:
        service.signed_in("owner-a", identity(), provider)
        base = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
        service.record_ip("owner-a", "10.1.1.2")
        reference = service.app_config(base, "owner-a", "10.1.1.2").models[0].enterprise_ref
        service.record_ip("owner-a", "10.1.1.3")
        assert service.grant(reference, "flash").api_key == "key-10.1.1.2"
    finally:
        service.close()


def test_disabled_employee_cannot_reuse_saved_token(tmp_path):
    user = SimpleNamespace(id="owner-a", disabled=False, oauth_provider="mcp-gateway", oauth_id="subject-a")
    service, _, provider = configured(tmp_path, lambda request: pytest.fail("No network is needed"))
    service.owner_validator = lambda owner: user
    try:
        service.signed_in("owner-a", identity(), provider)
        assert service.access_token("owner-a") == "staff-access"
        user.disabled = True
        with pytest.raises(CatalogError):
            service.access_token("owner-a")
    finally:
        service.close()


def test_valid_short_token_without_refresh_is_usable_until_expiry(tmp_path, monkeypatch):
    import deerflow_enterprise.service as module

    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    service, _, provider = configured(tmp_path, lambda request: pytest.fail("Unrefreshable token must not trigger network"))
    raw = identity()
    raw.tokens = {"access_token": "staff-access"}
    try:
        service.signed_in("owner-a", raw, provider)
        now[0] = 1001.0
        assert service.access_token("owner-a") == "staff-access"
        now[0] = 1060.0
        with pytest.raises(CatalogError):
            service.access_token("owner-a")
    finally:
        service.close()


def test_sign_in_uses_protected_claim_and_preserves_leading_zero(tmp_path):
    service, store, provider = configured(tmp_path, lambda request: httpx.Response(500))
    try:
        service.signed_in("owner-a", identity(), provider)
        employee = service.employee("owner-a", "10.1.1.2")
        assert employee.account == "000123"
        assert service.access_token("owner-a") == "staff-access"
        assert "staff-access" not in next(tmp_path.glob("*.credential")).read_text()
        service.signed_out("owner-a")
        with pytest.raises(CatalogError):
            service.employee("owner-a", "10.1.1.2")
    finally:
        service.close()


def test_unprotected_username_is_not_an_employee_claim(tmp_path):
    service, _, provider = configured(tmp_path, lambda request: httpx.Response(500))
    raw = identity()
    raw.claims = {"preferred_username": "admin"}
    try:
        with pytest.raises(CatalogError):
            service.signed_in("owner-a", raw, provider)
    finally:
        service.close()


def test_refresh_network_failure_keeps_reusable_grant(tmp_path):
    def fail(request):
        raise httpx.ConnectError("sentinel-private-message")

    service, store, provider = configured(tmp_path, fail)
    try:
        service.signed_in("owner-a", identity(), provider)
        record = store.load("owner-a")
        record["expires_at"] = 0
        store.save("owner-a", record)
        with pytest.raises(CatalogError) as error:
            service.access_token("owner-a")
        assert "sentinel-private-message" not in str(error.value)
        assert store.load("owner-a")["refresh_token"] == "staff-refresh"
    finally:
        service.close()


def test_refresh_invalid_grant_requires_sign_in(tmp_path):
    def handler(request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={"issuer": "https://sso.example/realms/staff", "token_endpoint": "https://sso.example/token"})
        return httpx.Response(400, json={"error": "invalid_grant"})

    service, store, provider = configured(tmp_path, handler)
    try:
        service.signed_in("owner-a", identity(), provider)
        record = store.load("owner-a")
        record["expires_at"] = 0
        store.save("owner-a", record)
        with pytest.raises(CatalogError):
            service.access_token("owner-a")
        assert store.load("owner-a") is None
    finally:
        service.close()


@pytest.mark.parametrize("preset", [None, "deepseek", "vllm"])
def test_request_profiles_have_references_but_never_real_keys(tmp_path, preset):
    from deerflow.config.app_config import AppConfig

    def handler(request):
        assert json.loads(request.content)["userName"] == "000123"
        return httpx.Response(
            200,
            json={
                "state": True,
                "value": [
                    {
                        "modelId": "flash",
                        "modelValue": "real-flash",
                        "modelName": "Flash",
                        "baseUrl": "http://192.0.2.10/",
                        "apiKey": "sentinel-newapi",
                        "maxOutputTokens": 16384,
                        "maxContextTokens": 200000,
                        "autoCompactWindow": 160000,
                        "autocompactPctOverride": 65,
                    }
                ],
            },
        )

    from dataclasses import replace

    service, _, provider = configured(tmp_path, handler)
    if preset:
        service.settings = replace(service.settings, model_reasoning={"flash": preset})
    try:
        service.signed_in("owner-a", identity(), provider)
        original = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
        scoped = service.app_config(original, "owner-a", "10.1.1.2")
        assert original.models == []
        profile = scoped.get_model_config("flash")
        assert profile.model == "flash"
        assert profile.display_name == "Flash"
        if preset:
            assert profile.supports_thinking
            assert not profile.supports_reasoning_effort
            assert profile.reasoning.dialect == ("openai_extra_body" if preset == "deepseek" else "vllm_chat_template")
        else:
            assert not profile.supports_thinking
        assert "sentinel-newapi" not in json.dumps(scoped.model_dump(mode="json"))
        assert scoped.models[0].enterprise_ref["owner"] == "owner-a"
        assert scoped.models[0].summarization_trigger_tokens == 130000
        assert service.grant(scoped.models[0].enterprise_ref, "flash").model_id == "flash"
        forged = {**scoped.models[0].enterprise_ref, "client_ip": "10.2.2.2"}
        with pytest.raises(CatalogError):
            service.grant(forged, "flash")
    finally:
        service.close()


def test_multi_instance_and_multi_worker_are_refused(monkeypatch):
    from deerflow.config.app_config import AppConfig

    from deerflow_enterprise.service import validate_deployment

    config = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    monkeypatch.setenv("GATEWAY_WORKERS", "1")
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("DEER_FLOW_MULTI_INSTANCE", raising=False)
    validate_deployment(config)
    config.deployment.multi_instance = True
    with pytest.raises(CatalogError):
        validate_deployment(config)
    config.deployment.multi_instance = False
    monkeypatch.setenv("DEER_FLOW_MULTI_INSTANCE", "1")
    with pytest.raises(CatalogError):
        validate_deployment(config)
    monkeypatch.setenv("DEER_FLOW_MULTI_INSTANCE", "false")
    monkeypatch.setenv("GATEWAY_WORKERS", "2")
    with pytest.raises(CatalogError):
        validate_deployment(config)
