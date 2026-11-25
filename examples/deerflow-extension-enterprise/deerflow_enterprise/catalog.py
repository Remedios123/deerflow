"""Employee model grants. Credentials never enter public model profiles."""

from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import httpx


class CatalogError(RuntimeError):
    """Fixed, credential-free message safe to surface to the requesting user."""


@dataclass(frozen=True)
class Employee:
    issuer: str
    subject: str
    account: str
    client_ip: str

    def __post_init__(self):
        if not self.issuer or not self.subject or not isinstance(self.account, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", self.account):
            raise CatalogError("A verified enterprise employee identity is required.")
        try:
            address = ipaddress.ip_address(self.client_ip)
        except ValueError:
            raise CatalogError("A valid employee client IP is required.") from None
        object.__setattr__(self, "client_ip", str(address))


@dataclass(frozen=True)
class ModelGrant:
    model_id: str
    display_name: str
    model_value: str
    base_url: str
    api_key: str = field(repr=False)
    max_output_tokens: int
    context_window: int
    compact_tokens: int

    def public(self) -> dict:
        return {"name": self.model_id, "display_name": self.display_name, "model": self.model_value, "context_window": self.context_window, "max_output_tokens": self.max_output_tokens}


def _positive_int(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise CatalogError("The enterprise model service returned invalid model limits.")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or any(ord(c) < 32 for c in value):
        raise CatalogError("The enterprise model service returned invalid model data.")
    return value


def normalize_base_url(value: str, allowed_hosts: set[str]) -> str:
    try:
        url = urlsplit(_text(value))
        _ = url.port
        if url.scheme not in {"http", "https"} or not url.hostname or url.hostname.lower() not in {h.lower() for h in allowed_hosts}:
            raise ValueError
        if url.username is not None or url.password is not None or url.query or url.fragment or "\\" in value:
            raise ValueError
    except (ValueError, TypeError):
        raise CatalogError("The enterprise model endpoint is not permitted by the operator.") from None
    path = url.path.rstrip("/")
    if not path.endswith("/v1"):
        path += "/v1"
    return urlunsplit((url.scheme, url.netloc, path, "", ""))


def parse_models(document: object, allowed_hosts: set[str]) -> tuple[ModelGrant, ...]:
    if not isinstance(document, dict) or document.get("state") is not True or not isinstance(document.get("value"), list):
        raise CatalogError("Your enterprise model authorization is unavailable.")
    result = []
    seen = set()
    for item in document["value"]:
        if not isinstance(item, dict):
            raise CatalogError("The enterprise model service returned invalid model data.")
        name = _text(item.get("modelId"))
        if len(name) > 200 or name in seen:
            raise CatalogError("The enterprise model service returned duplicate or invalid model identifiers.")
        seen.add(name)
        output = _positive_int(item.get("maxOutputTokens"))
        context = _positive_int(item.get("maxContextTokens"))
        if output >= context:
            raise CatalogError("The enterprise model service returned invalid model limits.")
        thresholds = []
        if item.get("autoCompactWindow") is not None:
            thresholds.append(_positive_int(item["autoCompactWindow"]))
        if item.get("autocompactPctOverride") is not None:
            percent = _positive_int(item["autocompactPctOverride"])
            if percent > 100:
                raise CatalogError("The enterprise model service returned invalid compaction limits.")
            thresholds.append(max(1, context * percent // 100))
        threshold = min(thresholds) if thresholds else context * 80 // 100
        api_key = _text(item.get("apiKey"))
        if any(not 32 < ord(character) < 127 for character in api_key):
            raise CatalogError("The enterprise model service returned an invalid API key.")
        result.append(ModelGrant(name, _text(item.get("modelName")), _text(item.get("modelValue")), normalize_base_url(item.get("baseUrl"), allowed_hosts), api_key, output, context, min(threshold, context - output)))
    return tuple(result)


class CatalogClient:
    """Bounded, per-employee/IP cache; synchronous I/O must run off the event loop."""

    def __init__(self, url: str, allowed_hosts: set[str], *, host_header: str | None = None, transport: httpx.BaseTransport | None = None, ttl: float = 60, clock: Callable[[], float] = time.monotonic, capacity: int = 256):
        self._url = url
        self._hosts = frozenset(allowed_hosts)
        self._ttl = ttl
        self._clock = clock
        self._capacity = capacity
        self._cache = OrderedDict()
        self._lock = threading.RLock()
        self._stripes = tuple(threading.Lock() for _ in range(32))
        self._client = httpx.Client(timeout=5, follow_redirects=False, transport=transport, headers={"Host": host_header} if host_header else None)

    def close(self):
        self._client.close()

    def invalidate(self, employee: Employee):
        with self._lock:
            self._cache.pop(employee, None)

    def models(self, employee: Employee) -> tuple[ModelGrant, ...]:
        with self._stripes[hash(employee) % len(self._stripes)]:
            with self._lock:
                cached = self._cache.get(employee)
                if cached and cached[0] > self._clock():
                    self._cache.move_to_end(employee)
                    return cached[1]
            try:
                with self._client.stream("POST", self._url, json={"clientIps": [employee.client_ip], "userAccount": employee.account, "userName": "apex" + employee.account}) as response:
                    if response.status_code != 200:
                        raise CatalogError("Your enterprise model authorization is unavailable.")
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > 1024 * 1024:
                            raise CatalogError("The enterprise model response exceeded its size limit.")
                models = parse_models(json.loads(body), set(self._hosts))
            except (httpx.HTTPError, ValueError, UnicodeError):
                raise CatalogError("Your enterprise model authorization is unavailable.") from None
            with self._lock:
                self._cache[employee] = (self._clock() + self._ttl, models)
                self._cache.move_to_end(employee)
                while len(self._cache) > self._capacity:
                    self._cache.popitem(last=False)
            return models
