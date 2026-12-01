"""Operator-installed enterprise identity and model integration for DeerFlow."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import suppress

from deerflow_extension_api import AgentScope, MiddlewarePlacement, Placement, extension

logger = logging.getLogger(__name__)


class EnterpriseMiddleware:
    def contribute_middlewares(self, app_store, ctx):
        from deerflow_enterprise.registry import RegistryToolFilter

        return [MiddlewarePlacement(RegistryToolFilter(), Placement.MODEL_PHYSICAL, AgentScope.BOTH)]


class EnterpriseLifecycle:
    async def start(self, deps):
        from deerflow.config.extensions_config import get_extensions_config

        from deerflow_enterprise.registry import build_registry_interceptor
        from deerflow_enterprise.service import get_service

        if os.environ.get("DEER_FLOW_IDENTITY_ADAPTER") != "deerflow_enterprise.gateway:EnterpriseIdentityAdapter":
            raise RuntimeError("The enterprise extension requires its operator-configured identity adapter.")
        self.service = await asyncio.to_thread(get_service)
        from app.gateway.deps import get_local_provider

        loop = asyncio.get_running_loop()

        async def owner_record(owner):
            return await get_local_provider().get_user(owner)

        def validate_owner(owner):
            future = asyncio.run_coroutine_threadsafe(owner_record(owner), loop)
            try:
                return future.result(timeout=5)
            except Exception:
                future.cancel()
                from deerflow_enterprise.catalog import CatalogError

                raise CatalogError("The background employee account check is unavailable.") from None

        self.service.owner_validator = validate_owner
        config = await asyncio.to_thread(get_extensions_config)
        if config is None:
            raise RuntimeError("Configure the enterprise MCP security policy.")
        paths = (config.model_extra or {}).get("mcpInterceptors", [])
        if "deerflow_enterprise.registry:build_registry_interceptor" not in paths:
            raise RuntimeError("The enterprise Registry interceptor is required.")
        enabled = set(config.get_enabled_mcp_servers())
        if self.service.settings.mode == "sso_only":
            if enabled:
                raise RuntimeError("Disable all MCP servers during SSO-only acceptance.")
        else:
            if enabled != {self.service.settings.registry_server}:
                raise RuntimeError("Configure exactly one enterprise Registry MCP server.")
            await asyncio.to_thread(build_registry_interceptor, extensions_config=config, connection_scope="deployment")
        from deerflow.mcp.interceptors import require_mcp_tool_interceptor

        self._release_gate = require_mcp_tool_interceptor("deerflow_enterprise.registry:build_registry_interceptor")
        from deerflow_enterprise.skillhub import get_skillhub

        skillhub = await asyncio.to_thread(get_skillhub)
        if skillhub is not None:
            self._skillhub_cleaner = asyncio.create_task(self._prune_skillhub(skillhub), name="enterprise-skillhub-cache")

    @staticmethod
    async def _prune_skillhub(skillhub):
        from deerflow.utils.file_io import await_drained

        while True:
            try:
                await await_drained(asyncio.to_thread(skillhub.prune))
            except Exception:
                logger.warning("Enterprise skill cache cleanup failed", exc_info=True)
            await asyncio.sleep(24 * 60 * 60)

    async def stop(self):
        from deerflow_enterprise.service import get_service
        from deerflow_enterprise.skillhub import get_skillhub

        if hasattr(self, "_skillhub_cleaner"):
            self._skillhub_cleaner.cancel()
            with suppress(asyncio.CancelledError):
                await self._skillhub_cleaner
        get_skillhub.cache_clear()
        if hasattr(self, "service"):
            await asyncio.to_thread(self.service.close)
            get_service.cache_clear()
        if hasattr(self, "_release_gate"):
            self._release_gate()


@extension(api="0.2.0", name="enterprise")
def install(registry, config):
    from deerflow_enterprise.skillhub_gateway import router

    registry.routers([router])
    registry.middlewares(EnterpriseMiddleware())
    registry.service(EnterpriseLifecycle())
