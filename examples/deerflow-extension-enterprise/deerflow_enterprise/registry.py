"""One Registry connection, two remote tools, employee authority at dispatch."""

from __future__ import annotations

import asyncio

from deerflow.mcp.headers import apply_header_overrides
from deerflow.runtime.user_context import get_authenticated_user_id
from deerflow.tools.mcp_metadata import get_mcp_source, is_mcp_tool
from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import ToolException

from deerflow_enterprise.catalog import CatalogError
from deerflow_enterprise.service import get_service

ALLOWED_TOOLS = frozenset({"search_registry_tools", "invoke_tool"})


def build_registry_interceptor(*, extensions_config, connection_scope="deployment"):
    service = get_service()
    settings = service.settings
    if getattr(settings, "mode", "full") != "full":
        raise CatalogError("MCP execution is disabled during SSO-only acceptance.")
    server = extensions_config.get_enabled_mcp_servers().get(settings.registry_server)
    if connection_scope == "deployment" and (server is None or not settings.registry_url or server.url != settings.registry_url or server.type != "http" or server.tool_name_prefix):
        raise CatalogError("The enterprise Registry connection must use its configured URL and unprefixed tool names.")

    async def intercept(request, handler):
        owner = get_authenticated_user_id()
        if connection_scope != "deployment" or request.server_name != settings.registry_server or request.name not in ALLOWED_TOOLS or not owner:
            raise ToolException("Only the configured Registry search and invoke tools are permitted for an authenticated employee.")
        try:
            access = await asyncio.to_thread(service.access_token, owner)
        except CatalogError as error:
            raise ToolException(str(error)) from None
        headers = apply_header_overrides(request.headers, {"Authorization": "Bearer " + access})
        return await handler(request.override(headers=headers))

    return intercept


class RegistryToolFilter(AgentMiddleware):
    """Model-side filtering complements the transport's fail-closed tool gate."""

    def _tools(self, tools):
        server = get_service().settings.registry_server
        result = []
        for tool in tools:
            if not is_mcp_tool(tool):
                result.append(tool)
                continue
            source = get_mcp_source(tool)
            if source and source["server_name"] == server and tool.name in ALLOWED_TOOLS:
                result.append(tool)
        return result

    def wrap_model_call(self, request, handler):
        return handler(request.override(tools=self._tools(request.tools)))

    async def awrap_model_call(self, request, handler):
        return await handler(request.override(tools=self._tools(request.tools)))
