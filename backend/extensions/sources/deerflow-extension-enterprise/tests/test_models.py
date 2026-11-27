import json

import httpx
import pytest

from deerflow_enterprise.models import EmployeeModelAuth


class Service:
    def __init__(self):
        self.calls = []
        self.invalidated = []

    def invalidate(self, reference):
        self.invalidated.append(reference["owner"])

    def grant(self, reference, model_id):
        from types import SimpleNamespace

        self.calls.append((reference["owner"], model_id))
        return SimpleNamespace(api_key="sentinel-" + reference["owner"], model_id=model_id, base_url="https://newapi.example/v1", max_output_tokens=100)


def test_real_openai_sdk_sends_only_current_employee_key():
    from deerflow.runtime.user_context import bind_authenticated_user
    from openai import OpenAI

    observed = []

    def respond(request):
        observed.append((request.headers["Authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": "flash", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})

    service = Service()
    for owner in ["employee-a", "employee-b"]:
        auth = EmployeeModelAuth(service, {"owner": owner}, "flash", "https://newapi.example/v1")
        with bind_authenticated_user(owner), httpx.Client(transport=httpx.MockTransport(respond), auth=auth) as http:
            client = OpenAI(api_key="backend-placeholder", base_url="https://newapi.example/v1", http_client=http, max_retries=0)
            assert client.chat.completions.create(model="flash", messages=[{"role": "user", "content": "hello"}], max_tokens=10).choices[0].message.content == "ok"
    assert [key for key, _ in observed] == ["Bearer sentinel-employee-a", "Bearer sentinel-employee-b"]
    assert [owner for owner, _ in service.calls] == ["employee-a", "employee-b"]


@pytest.mark.asyncio
async def test_async_model_auth_uses_same_owner_boundary():
    from deerflow.runtime.user_context import bind_authenticated_user

    service = Service()
    auth = EmployeeModelAuth(service, {"owner": "employee-a"}, "flash", "https://newapi.example/v1")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"auth": request.headers["Authorization"]})), auth=auth) as client:
        with bind_authenticated_user("employee-a"):
            response = await client.post("https://newapi.example/v1/chat/completions", json={"model": "flash", "max_tokens": 10})
        assert response.json()["auth"] == "Bearer sentinel-employee-a"


def test_foreign_owner_wrong_model_and_excess_output_are_rejected_before_network():
    from deerflow.runtime.user_context import bind_authenticated_user

    service = Service()
    auth = EmployeeModelAuth(service, {"owner": "employee-a"}, "flash", "https://newapi.example/v1")
    with httpx.Client(transport=httpx.MockTransport(lambda request: pytest.fail("Must not reach network")), auth=auth) as client:
        with bind_authenticated_user("employee-b"), pytest.raises(RuntimeError):
            client.post("https://newapi.example/v1/chat/completions", json={"model": "flash"})
        with bind_authenticated_user("employee-a"), pytest.raises(RuntimeError):
            client.post("https://newapi.example/v1/chat/completions", json={"model": "flash", "max_tokens": 101})
        with bind_authenticated_user("employee-a"), pytest.raises(RuntimeError, match="model grant changed"):
            client.post("https://newapi.example/v1/chat/completions", json={"model": "real-flash", "max_tokens": 10})
    assert "sentinel" not in repr(auth)


def test_missing_output_limit_is_refused_before_network():
    from deerflow.runtime.user_context import bind_authenticated_user

    from deerflow_enterprise.catalog import CatalogError

    sent = []
    auth = EmployeeModelAuth(Service(), {"owner": "employee-a"}, "flash", "https://newapi.example/v1")

    def respond(request):
        sent.append(request)
        return httpx.Response(200)

    with bind_authenticated_user("employee-a"), httpx.Client(transport=httpx.MockTransport(respond), auth=auth) as http:
        with pytest.raises(CatalogError):
            http.post("https://newapi.example/v1/chat/completions", json={"model": "flash"})
    assert not sent


@pytest.mark.parametrize("status", [401, 403])
def test_model_access_failure_invalidates_employee_catalog_without_replay(status):
    from deerflow.runtime.user_context import bind_authenticated_user
    from openai import APIStatusError, OpenAI

    service = Service()
    sent = []

    def deny(request):
        sent.append(request)
        return httpx.Response(status, json={"error": {"message": "private-provider-detail"}})

    auth = EmployeeModelAuth(service, {"owner": "employee-a"}, "flash", "https://newapi.example/v1")
    with bind_authenticated_user("employee-a"), httpx.Client(transport=httpx.MockTransport(deny), auth=auth) as http:
        client = OpenAI(api_key="placeholder", base_url="https://newapi.example/v1", http_client=http, max_retries=0)
        with pytest.raises(APIStatusError):
            client.chat.completions.create(model="flash", messages=[{"role": "user", "content": "hello"}], max_tokens=10)
    assert len(sent) == 1
    assert service.invalidated == ["employee-a"]


@pytest.mark.parametrize(("deepseek", "thinking_enabled"), [(False, False), (True, False), (True, True)])
def test_host_factory_and_employee_provider_do_not_serialize_or_send_reference(monkeypatch, deepseek, thinking_enabled):
    from deerflow.config.app_config import AppConfig
    from deerflow.config.model_config import ModelConfig
    from deerflow.models.factory import create_chat_model
    from deerflow.runtime.user_context import bind_authenticated_user

    import deerflow_enterprise.models as provider

    observed = []
    clients = []

    def respond(request):
        observed.append((request.headers["Authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": "flash", "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})

    def http_clients(auth):
        sync = httpx.Client(transport=httpx.MockTransport(respond), auth=auth)
        asynchronous = httpx.AsyncClient(transport=httpx.MockTransport(respond), auth=auth)
        clients.extend([sync, asynchronous])
        return sync, asynchronous

    monkeypatch.setattr(provider, "get_service", lambda: Service())
    monkeypatch.setattr(provider, "_http_clients", http_clients)
    profile = ModelConfig(
        name="flash",
        use="deerflow_enterprise.models:EmployeeChatDeepSeek" if deepseek else "deerflow_enterprise.models:EmployeeChatOpenAI",
        model="flash",
        **({"api_base": "https://newapi.example/v1", "reasoning": {"thinking": "optional", "dialect": "openai_extra_body"}} if deepseek else {"base_url": "https://newapi.example/v1"}),
        api_key="backend-placeholder",
        max_tokens=10,
        context_window=1000,
        summarization_trigger_tokens=650,
        enterprise_ref={"owner": "employee-a"},
        enterprise_model_id="flash",
    )
    config = AppConfig(models=[profile], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    try:
        with bind_authenticated_user("employee-a"):
            model = create_chat_model("flash", thinking_enabled=thinking_enabled, reasoning_effort="high", app_config=config, attach_tracing=False)
            assert model.invoke("hello").content == "ok"
        if deepseek:
            assert observed[0][1]["thinking"] == {"type": "enabled" if thinking_enabled else "disabled"}
            assert "reasoning_effort" not in observed[0][1]
        assert observed[0][0] == "Bearer sentinel-employee-a"
        assert observed[0][1]["model"] == "flash"
        assert "enterprise_ref" not in observed[0][1]
        assert "summarization_trigger_tokens" not in observed[0][1]
        assert "sentinel" not in json.dumps(model.to_json())
    finally:
        clients[0].close()
        import asyncio

        asyncio.run(clients[1].aclose())
