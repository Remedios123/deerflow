"""Employee-owned DeerMem extraction through existing backend/callback hooks."""

from __future__ import annotations

import asyncio

from deerflow.agents.memory.backends.deermem.deer_mem import DeerMem
from deerflow.agents.memory.manager import MemoryCallbacks

from deerflow_enterprise.catalog import CatalogError
from deerflow_enterprise.service import get_service

_AUTHORITY = "__enterprise_memory_authority"


class EnterpriseMemoryCallbacks(MemoryCallbacks):
    def __init__(self, base):
        self._base = base

    def __getattr__(self, name):
        if self._base is not None:
            return getattr(self._base, name)
        return lambda *args, **kwargs: None

    def on_memory_llm_call(self, config, *, user_id, **kwargs):
        if not isinstance(user_id, str) or not user_id:
            raise CatalogError("A background memory call must belong to an employee.")
        reference = get_service().background_reference(user_id)
        config["configurable"] = {**config.get("configurable", {}), _AUTHORITY: reference}
        if self._base is not None:
            self._base.on_memory_llm_call(config, user_id=user_id, **kwargs)

    def on_memory_llm_result(self, invoke_config, **kwargs):
        if self._base is not None:
            self._base.on_memory_llm_result(invoke_config, **kwargs)


class OwnerScopedMemoryModel:
    """A private memory adapter, not a selectable global/default model."""

    def invoke(self, input, config=None, **kwargs):
        from deerflow.config.app_config import get_app_config
        from deerflow.models import create_chat_model

        config = dict(config or {})
        configurable = dict(config.get("configurable") or {})
        reference = configurable.pop(_AUTHORITY, None)
        if not isinstance(reference, dict):
            raise CatalogError("The memory job has no server-issued employee authority.")
        config["configurable"] = configurable
        with get_service().background_scope(reference):
            model = create_chat_model(app_config=get_app_config())
            return model.invoke(input, config=config, **kwargs)

    async def ainvoke(self, input, config=None, **kwargs):
        return await asyncio.to_thread(self.invoke, input, config, **kwargs)


class EnterpriseDeerMem(DeerMem):
    """Keep upstream storage and queues; replace only its host LLM dependency."""

    @classmethod
    def from_config(cls, backend_config=None, *, mode="middleware", **host_hooks):
        values = dict(backend_config or {})
        if values.get("host_llm") is not None or values.get("model"):
            raise CatalogError("Enterprise memory uses employee model grants; remove shared memory model credentials.")
        hooks = dict(host_hooks)
        hooks["host_llm_factory"] = OwnerScopedMemoryModel
        hooks["callbacks"] = EnterpriseMemoryCallbacks(hooks.get("callbacks"))
        return super().from_config(values, mode=mode, **hooks)
