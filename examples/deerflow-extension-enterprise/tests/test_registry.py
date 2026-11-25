from types import SimpleNamespace

import pytest
from deerflow.config.extensions_config import ExtensionsConfig, McpServerConfig
from deerflow.runtime.user_context import bind_authenticated_user
from deerflow.tools.mcp_metadata import tag_mcp_tool
from langchain_core.tools import StructuredTool, ToolException
from langchain_mcp_adapters.interceptors import MCPToolCallRequest

from deerflow_enterprise.registry import RegistryToolFilter, build_registry_interceptor


def config(url="https://gateway.example/mcpgw/mcp"):
    return ExtensionsConfig(mcp_servers={"registry": McpServerConfig(type="http", url=url, tool_name_prefix=False)}, skills={})


def service(monkeypatch):
    import deerflow_enterprise.registry as module

    fake = SimpleNamespace(settings=SimpleNamespace(registry_server="registry", registry_url="https://gateway.example/mcpgw/mcp"), access_token=lambda owner: "staff-" + owner)
    monkeypatch.setattr(module, "get_service", lambda: fake)
    return fake


@pytest.mark.asyncio
async def test_only_two_registry_tools_receive_employee_credential(monkeypatch):
    service(monkeypatch)
    interceptor = build_registry_interceptor(extensions_config=config(), connection_scope="deployment")

    async def echo(request):
        return request

    with bind_authenticated_user("alice"):
        result = await interceptor(MCPToolCallRequest(name="search_registry_tools", args={}, server_name="registry", headers={"Authorization": "Bearer discovery"}), echo)
    assert result.headers["Authorization"] == "Bearer staff-alice"
    for name in ["list_services", "other_tool"]:
        with bind_authenticated_user("alice"), pytest.raises(ToolException):
            await interceptor(MCPToolCallRequest(name=name, args={}, server_name="registry"), echo)


@pytest.mark.asyncio
async def test_personal_or_rebound_registry_never_receives_employee_token(monkeypatch):
    service(monkeypatch)
    interceptor = build_registry_interceptor(extensions_config=config(), connection_scope="personal")

    async def forbidden(request):
        pytest.fail("A personal connection must not receive enterprise credentials")

    with bind_authenticated_user("alice"), pytest.raises(ToolException):
        await interceptor(MCPToolCallRequest(name="invoke_tool", args={}, server_name="registry"), forbidden)
    with pytest.raises(RuntimeError):
        build_registry_interceptor(extensions_config=config("https://evil.example/mcp"), connection_scope="deployment")


def test_model_tool_filter_preserves_builtin_but_only_two_remote_tools(monkeypatch):
    service(monkeypatch)

    def tool(name, server=None):
        result = StructuredTool.from_function(lambda: "ok", name=name, description="test")
        return tag_mcp_tool(result, server_name=server) if server else result

    request = SimpleNamespace(tools=[tool("read_file"), tool("search_registry_tools", "registry"), tool("invoke_tool", "registry"), tool("list_services", "registry"), tool("invoke_tool", "foreign")])
    request.override = lambda **changes: SimpleNamespace(**changes)
    filtered = RegistryToolFilter().wrap_model_call(request, lambda selected: selected.tools)
    assert [item.name for item in filtered] == ["read_file", "search_registry_tools", "invoke_tool"]
