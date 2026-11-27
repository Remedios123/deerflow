"""NewAPI credentials are injected by HTTP auth, never model configuration."""

from __future__ import annotations

import asyncio
import json

import httpx
from deerflow.models.patched_deepseek import PatchedChatDeepSeek
from deerflow.models.patched_openai import PatchedChatOpenAI
from deerflow.runtime.user_context import get_authenticated_user_id
from openai import APIConnectionError, APIStatusError
from pydantic import BaseModel, Field

from deerflow_enterprise.catalog import CatalogError
from deerflow_enterprise.service import get_service


class EmployeeModelAuth(httpx.Auth):
    requires_request_body = True

    def __init__(self, service, reference: dict, model_id: str, base_url: str):
        self._service = service
        self._reference = dict(reference)
        self._model_id = model_id
        self._base_url = base_url.rstrip("/")

    def _authorize(self, request: httpx.Request):
        if get_authenticated_user_id() != self._reference.get("owner"):
            raise CatalogError("This model call has no matching authenticated employee context.")
        model = self._service.grant(self._reference, self._model_id)
        if model.base_url != self._base_url or str(request.url) != self._base_url + "/chat/completions":
            raise CatalogError("The model endpoint changed; refresh the model list before continuing.")
        try:
            body = json.loads(request.content)
        except (ValueError, UnicodeError):
            raise CatalogError("The model request is invalid.") from None
        if body.get("model") != model.model_id:
            raise CatalogError("The model grant changed; refresh the model list before continuing.")
        if not any(key in body for key in ("max_tokens", "max_completion_tokens")):
            raise CatalogError("An explicit output limit is required by your model grant.")
        for key in ("max_tokens", "max_completion_tokens"):
            if key in body and (type(body[key]) is not int or not 0 < body[key] <= model.max_output_tokens):
                raise CatalogError("The requested output exceeds your model grant.")
        request.headers["Authorization"] = "Bearer " + model.api_key

    def auth_flow(self, request):
        self._authorize(request)
        response = yield request
        if response.status_code in {401, 403}:
            self._service.invalidate(self._reference)

    async def async_auth_flow(self, request):
        await asyncio.to_thread(self._authorize, request)
        response = yield request
        if response.status_code in {401, 403}:
            await asyncio.to_thread(self._service.invalidate, self._reference)


def _http_clients(auth):
    return httpx.Client(auth=auth, timeout=600, follow_redirects=False), httpx.AsyncClient(auth=auth, timeout=600, follow_redirects=False)


class _EmployeeChatModel(BaseModel):
    """Preserve the upstream factory/payload path while keeping keys out of it."""

    enterprise_ref: dict = Field(exclude=True, repr=False)
    enterprise_model_id: str = Field(exclude=True)

    def __init__(self, *, enterprise_ref: dict, enterprise_model_id: str, **kwargs):
        base_url = kwargs.get("base_url") or kwargs.get("api_base") or ""
        auth = EmployeeModelAuth(get_service(), enterprise_ref, enterprise_model_id, str(base_url))
        http, asynchronous = _http_clients(auth)
        # Disallow caller-supplied credential/client overrides. The real key is
        # looked up at dispatch, after owner, model and destination checks.
        kwargs.update(api_key="enterprise-backend-resolved", http_client=http, http_async_client=asynchronous, max_retries=0)
        super().__init__(enterprise_ref=dict(enterprise_ref), enterprise_model_id=enterprise_model_id, **kwargs)

    def _generate(self, *args, **kwargs):
        try:
            return super()._generate(*args, **kwargs)
        except (APIStatusError, APIConnectionError):
            raise CatalogError("The enterprise model request failed; check model access or try again later.") from None

    async def _agenerate(self, *args, **kwargs):
        try:
            return await super()._agenerate(*args, **kwargs)
        except (APIStatusError, APIConnectionError):
            raise CatalogError("The enterprise model request failed; check model access or try again later.") from None

    def _stream(self, *args, **kwargs):
        try:
            yield from super()._stream(*args, **kwargs)
        except (APIStatusError, APIConnectionError):
            raise CatalogError("The enterprise model stream failed; its partial output is not complete.") from None

    async def _astream(self, *args, **kwargs):
        try:
            async for chunk in super()._astream(*args, **kwargs):
                yield chunk
        except (APIStatusError, APIConnectionError):
            raise CatalogError("The enterprise model stream failed; its partial output is not complete.") from None


class EmployeeChatOpenAI(_EmployeeChatModel, PatchedChatOpenAI):
    """OpenAI-compatible transport with the employee credential boundary."""


class EmployeeChatDeepSeek(_EmployeeChatModel, PatchedChatDeepSeek):
    """DeepSeek thinking and tool history with the same credential boundary."""


class EmployeeChatKimi(EmployeeChatDeepSeek):
    """TokenHub Kimi K3 preserves reasoning history and uses its own output cap field."""

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if "max_tokens" in payload:
            payload.setdefault("max_completion_tokens", payload.pop("max_tokens"))
        for name in ("temperature", "top_p", "n", "frequency_penalty", "presence_penalty"):
            payload.pop(name, None)
        return payload
