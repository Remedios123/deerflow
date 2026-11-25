from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.gateway.identity_adapter import call_with_identity_adapter, get_identity_adapter


def test_identity_adapter_is_disabled_unless_operator_configures_it(monkeypatch):
    monkeypatch.delenv("DEER_FLOW_IDENTITY_ADAPTER", raising=False)
    assert get_identity_adapter() is None


@pytest.mark.asyncio
async def test_identity_scope_is_entered_and_restored(monkeypatch):
    from app.gateway import identity_adapter as module

    events = []

    @asynccontextmanager
    async def scope(request, user):
        events.append(("enter", user.id))
        try:
            yield
        finally:
            events.append(("exit", user.id))

    monkeypatch.setattr(module, "get_identity_adapter", lambda: SimpleNamespace(request_context=scope))

    async def handler(request):
        events.append(("handler", "owner"))
        return "response"

    assert await call_with_identity_adapter(object(), SimpleNamespace(id="owner"), handler) == "response"
    assert events == [("enter", "owner"), ("handler", "owner"), ("exit", "owner")]


def test_model_compaction_override_is_metadata_not_provider_payload():
    from deerflow.config.app_config import AppConfig
    from deerflow.config.model_config import ModelConfig
    from deerflow.models.factory import create_chat_model

    profile = ModelConfig(name="test", use="langchain_openai:ChatOpenAI", model="test", api_key="dummy", context_window=200000, summarization_trigger_tokens=130000)
    config = AppConfig(sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"}, models=[profile])
    model = create_chat_model("test", app_config=config, attach_tracing=False)
    assert "summarization_trigger_tokens" not in model.model_kwargs
    with pytest.raises(ValueError):
        ModelConfig(name="bad", use="langchain_openai:ChatOpenAI", model="test", summarization_trigger_tokens=0)


def test_custom_mcp_builder_can_receive_connection_scope():
    from deerflow.config.extensions_config import ExtensionsConfig
    from deerflow.mcp.interceptors import build_mcp_tool_interceptors

    received = []

    def builder(*, extensions_config, connection_scope):
        received.append((extensions_config, connection_scope))
        return lambda request, handler: None

    config = ExtensionsConfig.model_validate({"mcpServers": {}, "mcpInterceptors": ["test:builder"]})
    result = build_mcp_tool_interceptors(config, oauth_builder=lambda config: None, user_auth_builder=lambda config: None, context_headers_builder=lambda config: None, connection_scope="personal", resolver=lambda path: builder)
    assert received == [(config, "personal")]
    assert len(result) == 1


def test_identity_adapter_declares_credentials_cipher_consumer(monkeypatch):
    import app.gateway.identity_adapter as module
    from app.gateway.deps import credentials_key_consumers
    from deerflow.config.app_config import AppConfig

    config = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    monkeypatch.setattr(module, "get_identity_adapter", lambda: SimpleNamespace(uses_credentials_cipher=True))
    assert "DEER_FLOW_IDENTITY_ADAPTER" in credentials_key_consumers(config)


def test_required_mcp_gate_cannot_be_omitted_or_silently_skipped():
    from deerflow.config.extensions_config import ExtensionsConfig
    from deerflow.mcp.interceptors import build_mcp_tool_interceptors, require_mcp_tool_interceptor

    release = require_mcp_tool_interceptor("test:required_gate")

    def failed_builder():
        raise RuntimeError("gate construction refused")

    try:
        for raw in ({"mcpServers": {}}, {"mcpServers": {}, "mcpInterceptors": ["test:required_gate"]}):
            config = ExtensionsConfig.model_validate(raw)
            with pytest.raises(RuntimeError):
                build_mcp_tool_interceptors(config, oauth_builder=lambda config: None, user_auth_builder=lambda config: None, context_headers_builder=lambda config: None, resolver=lambda path: failed_builder)
    finally:
        release()
