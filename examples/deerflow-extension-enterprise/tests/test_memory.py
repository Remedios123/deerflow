from types import SimpleNamespace

import pytest

from deerflow_enterprise.catalog import CatalogError
from deerflow_enterprise.memory import EnterpriseMemoryCallbacks, OwnerScopedMemoryModel


def test_memory_callback_carries_only_server_issued_owner_reference(monkeypatch):
    import deerflow_enterprise.memory as module

    service = SimpleNamespace(background_reference=lambda owner: {"owner": owner, "proof": "sealed-owner-reference"})
    monkeypatch.setattr(module, "get_service", lambda: service)
    config = {"run_name": "memory_agent"}
    EnterpriseMemoryCallbacks(None).on_memory_llm_call(config, user_id="employee-a", thread_id="thread", trace_id=None, model_name=None)
    assert config["configurable"]["__enterprise_memory_authority"]["owner"] == "employee-a"
    assert "api_key" not in repr(config)


def test_unowned_memory_call_is_refused_before_default_model(monkeypatch):
    import deerflow_enterprise.memory as module

    monkeypatch.setattr(module, "get_service", lambda: pytest.fail("No authority must fail before service/model access"))
    with pytest.raises(CatalogError):
        OwnerScopedMemoryModel().invoke("message", config={})


def test_real_deermem_update_resolves_employee_after_browser_context_is_gone(tmp_path, monkeypatch):
    import json

    import deerflow.config.app_config as config_module
    import httpx
    from cryptography.fernet import Fernet
    from deerflow.config.app_config import AppConfig
    from deerflow.runtime.user_context import get_authenticated_user_id
    from langchain_core.messages import AIMessage, HumanMessage

    import deerflow_enterprise.memory as memory_module
    import deerflow_enterprise.models as models_module
    from deerflow_enterprise.catalog import CatalogClient
    from deerflow_enterprise.credentials import CredentialStore
    from deerflow_enterprise.memory import EnterpriseDeerMem
    from deerflow_enterprise.service import EnterpriseService, Settings

    observed = []
    clients = []
    settings = Settings("https://resolve.example/", {"newapi.example"})

    def resolve(request):
        observed.append(("resolve", json.loads(request.content)))
        return httpx.Response(
            200,
            json={"state": True, "value": [{"modelId": "flash", "modelValue": "wire-flash", "modelName": "Flash", "baseUrl": "https://newapi.example/", "apiKey": "sentinel-memory-key", "maxOutputTokens": 100, "maxContextTokens": 1000}]},
        )

    def model_response(request):
        observed.append(("model", request.headers["Authorization"]))
        content = json.dumps({"user": {}, "history": {}, "newFacts": []})
        return httpx.Response(200, json={"id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": "wire-flash", "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})

    def http_clients(auth):
        sync = httpx.Client(transport=httpx.MockTransport(model_response), auth=auth)
        asynchronous = httpx.AsyncClient(transport=httpx.MockTransport(model_response), auth=auth)
        clients.extend([sync, asynchronous])
        return sync, asynchronous

    user = SimpleNamespace(id="owner-a", oauth_provider="mcp-gateway", oauth_id="subject-a", disabled=False, system_role="user")
    service = EnterpriseService(
        settings, CredentialStore(tmp_path / "credentials", Fernet(Fernet.generate_key())), CatalogClient(settings.resolve_url, settings.model_hosts, transport=httpx.MockTransport(resolve)), owner_validator=lambda owner: user
    )
    base = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    monkeypatch.setattr(config_module, "_app_config", base)
    monkeypatch.setattr(config_module, "_app_config_is_custom", True)
    monkeypatch.setattr(memory_module, "get_service", lambda: service)
    monkeypatch.setattr(models_module, "get_service", lambda: service)
    monkeypatch.setattr(models_module, "_http_clients", http_clients)
    service.signed_in("owner-a", SimpleNamespace(subject="subject-a", claims={"employee_id": "000123"}, tokens={"access_token": "staff", "expires_in": 600}), SimpleNamespace(issuer="https://sso.example"))
    service.record_ip("owner-a", "10.1.1.2")
    manager = EnterpriseDeerMem.from_config({"storage_path": str(tmp_path / "memory"), "strict_user_scope": True}, host_llm_factory=lambda: pytest.fail("Shared default model must not be constructed"))
    try:
        assert get_authenticated_user_id() is None
        assert manager._updater.update_memory([HumanMessage(content="Remember that my preferred language is Chinese."), AIMessage(content="I will remember your language preference.")], thread_id="thread-a", user_id="owner-a")
        assert observed[0] == ("resolve", {"clientIps": ["10.1.1.2"], "userAccount": "apex000123", "userName": "000123"})
        assert observed[1] == ("model", "Bearer sentinel-memory-key")
        assert get_authenticated_user_id() is None
    finally:
        manager.close()
        service.close()
        import asyncio

        for client in clients:
            if isinstance(client, httpx.Client):
                client.close()
            else:
                asyncio.run(client.aclose())
