"""Backend-owned employee sessions and non-secret runtime model profiles."""

from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from deerflow_enterprise.catalog import CatalogClient, CatalogError, Employee
from deerflow_enterprise.credentials import CredentialError, CredentialStore, DeploymentCipher
from deerflow_enterprise.skillhub import SkillHubSettings

_TENCENT_REASONING_PRESETS = {
    "tencent-deepseek-v4-pro": "deepseek",
    "tencent-deepseek-v4.1-flash": "deepseek",
    "tencent-kimi-k3": "kimi-k3",
    "tencent-glm-5.3": "glm-5.3",
}


@dataclass(frozen=True)
class Settings:
    resolve_url: str
    model_hosts: set[str]
    provider_id: str = "mcp-gateway"
    employee_claim: str = "employee_id"
    registry_server: str = "registry"
    registry_url: str | None = None
    resolve_host_header: str | None = None
    mode: str = "full"
    model_reasoning: dict[str, str] = field(default_factory=dict)
    skillhub: SkillHubSettings = field(default_factory=SkillHubSettings)

    def __post_init__(self):
        if not isinstance(self.model_reasoning, dict) or any(not name or preset not in ("deepseek", "vllm", "kimi-k3", "glm-5.3") for name, preset in self.model_reasoning.items()):
            raise CatalogError("Enter a supported reasoning preset for each configured model ID.")
        if self.mode not in {"full", "sso_only"}:
            raise CatalogError("Enterprise mode must be full or sso_only.")

    @classmethod
    def from_file(cls, path: Path):
        try:
            raw = json.loads(path.read_text(encoding="utf8"))
            if not isinstance(raw, dict) or set(raw) - set(cls.__dataclass_fields__):
                raise ValueError
            raw["model_hosts"] = set(raw["model_hosts"])
            if "skillhub" in raw:
                raw["skillhub"] = SkillHubSettings(**raw["skillhub"])
            settings = cls(**raw)
            url = urlsplit(settings.resolve_url)
            if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
                raise ValueError
            if not settings.model_hosts:
                raise ValueError
            return settings
        except (OSError, ValueError, TypeError, KeyError):
            raise CatalogError("Enterprise configuration is missing or invalid.") from None


def _provider(settings: Settings):
    from deerflow.config.app_config import get_app_config

    provider = get_app_config(use_runtime_override=False).auth.oidc.providers.get(settings.provider_id)
    if provider is None:
        raise CatalogError("The enterprise sign-in provider is not configured.")
    return provider


def _token_text(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise CatalogError("Your enterprise sign-in has expired; sign in again.")
    return value


class EnterpriseService:
    """One worker per deployment; all I/O entrypoints run on worker threads."""

    def __init__(self, settings: Settings, store: CredentialStore, catalog: CatalogClient, *, provider_loader=None, transport=None, owner_validator=None):
        self.settings = settings
        self.store = store
        self.catalog = catalog
        self._provider_loader = provider_loader or (lambda: _provider(settings))
        self._http = httpx.Client(timeout=5, follow_redirects=False, transport=transport)
        self._locks = tuple(threading.RLock() for _ in range(32))
        self.owner_validator = owner_validator

    def close(self):
        self.catalog.close()
        self._http.close()

    def signed_in(self, owner: str, identity, provider):
        tokens = identity.tokens or {}
        account = identity.claims.get(self.settings.employee_claim)
        # A protected employee claim is mandatory. Never substitute username,
        # browser data, a synthesized email, or a numeric conversion.
        Employee(provider.issuer, identity.subject, account, "10.0.0.1")
        token = _token_text(tokens.get("access_token"))
        expiry = tokens.get("expires_in", 60)
        if type(expiry) is not int or expiry <= 0:
            raise CatalogError("The enterprise provider returned an invalid token lifetime.")
        refresh = tokens.get("refresh_token")
        if refresh is not None:
            refresh = _token_text(refresh)
        binding = {"owner": owner, "issuer": provider.issuer, "subject": identity.subject, "employee_id": account, "provider": self.settings.provider_id}
        with self._locks[hash(owner) % len(self._locks)]:
            self.store.profiles.save(owner, binding)
            self.store.save(owner, {**binding, "access_token": token, "refresh_token": refresh, "expires_at": time.time() + expiry})

    def signed_out(self, owner: str):
        with self._locks[hash(owner) % len(self._locks)]:
            self.store.delete(owner)

    def _record(self, owner: str) -> dict:
        record = self.store.load(owner)
        if record is None or record.get("provider") != self.settings.provider_id:
            raise CatalogError("Sign in with your enterprise account before using enterprise models or tools.")
        return record

    def employee(self, owner: str, client_ip: str) -> Employee:
        record = self._record(owner)
        return Employee(record["issuer"], record["subject"], record["employee_id"], client_ip)

    def _live_owner(self, owner: str, record: dict):
        if self.owner_validator is None:
            raise CatalogError("Employee account validation is not ready.")
        try:
            user = self.owner_validator(owner)
        except Exception:
            raise CatalogError("The employee account could not be validated.") from None
        if user is None or str(user.id) != owner or getattr(user, "disabled", False) or getattr(user, "oauth_provider", None) != self.settings.provider_id or getattr(user, "oauth_id", None) != record["subject"]:
            raise CatalogError("The employee account is unavailable.")
        return user

    def record_ip(self, owner: str, client_ip: str):
        with self._locks[hash(owner) % len(self._locks)]:
            record = self._record(owner)
            employee = Employee(record["issuer"], record["subject"], record["employee_id"], client_ip)
            if record.get("last_client_ip") != employee.client_ip:
                record["last_client_ip"] = employee.client_ip
                record["last_ip_verified_at"] = time.time()
                self.store.save(owner, record)

    def last_employee(self, owner: str) -> Employee:
        record = self._record(owner)
        if not record.get("last_client_ip"):
            raise CatalogError("A request source IP has not been recorded; sign in or make an authenticated request first.")
        return Employee(record["issuer"], record["subject"], record["employee_id"], record["last_client_ip"])

    def background_reference(self, owner: str) -> dict:
        employee = self.last_employee(owner)
        return self.store.seal_reference({"owner": owner, "issuer": employee.issuer, "subject": employee.subject}, purpose="enterprise-background-owner-v1")

    @contextmanager
    def background_scope(self, reference: dict):
        from deerflow.config.app_config import get_app_config, pop_current_app_config, push_current_app_config
        from deerflow.runtime.user_context import bind_authenticated_user, reset_current_user, set_current_user

        try:
            self.store.verify_reference(reference, purpose="enterprise-background-owner-v1")
        except CredentialError:
            raise CatalogError("The background employee authority is invalid.") from None
        owner = reference["owner"]
        employee = self.last_employee(owner)
        if reference["issuer"] != employee.issuer or reference["subject"] != employee.subject or self.owner_validator is None:
            raise CatalogError("The background employee authority is no longer available.")
        user = self.owner_validator(owner)
        if user is None or str(user.id) != owner or getattr(user, "disabled", False) or getattr(user, "oauth_provider", None) != self.settings.provider_id or getattr(user, "oauth_id", None) != employee.subject:
            raise CatalogError("The background employee account is unavailable.")
        scoped = self.app_config(get_app_config(use_runtime_override=False), owner, employee.client_ip)
        if not scoped.models:
            raise CatalogError("No model is authorized for the background employee.")
        user_token = set_current_user(user)
        try:
            with bind_authenticated_user(owner):
                push_current_app_config(scoped)
                try:
                    from app.gateway.authz import authorize_model_use

                    authorize_model_use(user, scoped.models[0].name, is_internal=False, app_config=scoped)
                    yield scoped
                finally:
                    pop_current_app_config()
        finally:
            reset_current_user(user_token)

    def grant(self, reference: dict, model_id: str):
        if self.settings.mode != "full":
            raise CatalogError("Model calls are disabled during SSO-only acceptance.")
        try:
            self.store.verify_reference(reference)
        except CredentialError:
            raise CatalogError("The employee model reference is invalid; start a new run.") from None
        self.access_token(reference["owner"], for_model=True)
        employee = self.employee(reference["owner"], reference["client_ip"])
        if employee.issuer != reference["issuer"] or employee.subject != reference["subject"] or employee.account != reference["account"]:
            raise CatalogError("Your enterprise identity changed; start a new run.")
        for model in self.catalog.models(employee):
            if model.model_id == model_id:
                return model
        raise CatalogError("This model is no longer authorized for your account.")

    def invalidate(self, reference: dict):
        try:
            self.store.verify_reference(reference)
            employee = self.employee(reference["owner"], reference["client_ip"])
            self.catalog.invalidate(employee)
        except (CredentialError, CatalogError):
            # A simultaneous sign-out has already revoked this reference.
            return

    def access_token(self, owner: str, *, for_model: bool = False) -> str:
        with self._locks[hash(owner) % len(self._locks)]:
            record = self._record(owner)
            user = self._live_owner(owner, record)
            if for_model and getattr(user, "system_role", None) == "admin":
                raise CatalogError("Administrator accounts do not run employee models.")
            refresh = record.get("refresh_token")
            if record["expires_at"] > time.time() + (60 if refresh else 0):
                return _token_text(record["access_token"])
            if not refresh:
                raise CatalogError("Your enterprise sign-in has expired; sign in again.")
            provider = self._provider_loader()
            if provider.issuer != record["issuer"]:
                raise CatalogError("The enterprise provider changed; sign in again.")
            try:
                endpoint = provider.token_endpoint
                if not endpoint:
                    response = self._http.get(provider.issuer.rstrip("/") + "/.well-known/openid-configuration")
                    if response.status_code != 200 or len(response.content) > 256 * 1024:
                        raise CatalogError("Enterprise sign-in renewal is temporarily unavailable.")
                    metadata = response.json()
                    if metadata.get("issuer") != provider.issuer:
                        raise CatalogError("The enterprise provider metadata is invalid.")
                    endpoint = metadata.get("token_endpoint")
                target = urlsplit(endpoint)
                issuer = urlsplit(provider.issuer)
                if target.scheme not in {"https", "http"} or target.scheme != issuer.scheme or target.hostname != issuer.hostname or target.username is not None or target.fragment:
                    raise CatalogError("The enterprise token endpoint is not permitted.")
                payload = {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": provider.client_id}
                auth = None
                if provider.token_endpoint_auth_method == "client_secret_basic":
                    auth = httpx.BasicAuth(provider.client_id, provider.client_secret or "")
                elif provider.token_endpoint_auth_method == "client_secret_post":
                    payload["client_secret"] = provider.client_secret or ""
                response = self._http.post(endpoint, data=payload, auth=auth)
                if len(response.content) > 256 * 1024:
                    raise CatalogError("Enterprise sign-in renewal is temporarily unavailable.")
                data = response.json()
                if not isinstance(data, dict):
                    raise CatalogError("Enterprise sign-in renewal is temporarily unavailable.")
                if response.status_code in {400, 401} and data.get("error") == "invalid_grant":
                    self.store.delete(owner)
                    raise CatalogError("Your enterprise sign-in has expired; sign in again.")
                if response.status_code != 200:
                    raise CatalogError("Enterprise sign-in renewal is temporarily unavailable.")
                record["access_token"] = _token_text(data.get("access_token"))
                if data.get("refresh_token"):
                    record["refresh_token"] = _token_text(data["refresh_token"])
                expiry = data.get("expires_in", 60)
                if type(expiry) is not int or expiry <= 0:
                    raise CatalogError("The enterprise provider returned an invalid token lifetime.")
                record["expires_at"] = time.time() + expiry
                self.store.save(owner, record)
                return record["access_token"]
            except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                # Network/provider failures preserve the encrypted refresh chain.
                raise CatalogError("Enterprise sign-in renewal is temporarily unavailable.") from None

    def app_config(self, base, owner: str, client_ip: str):
        from deerflow.config.model_config import ModelConfig

        if self.settings.mode != "full":
            raise CatalogError("Model calls are disabled during SSO-only acceptance.")
        self.access_token(owner, for_model=True)
        employee = self.employee(owner, client_ip)
        reference = self.store.seal_reference({"owner": owner, "issuer": employee.issuer, "subject": employee.subject, "account": employee.account, "client_ip": employee.client_ip})
        profiles = []
        for model in self.catalog.models(employee):
            preset = self.settings.model_reasoning.get(model.model_id, _TENCENT_REASONING_PRESETS.get(model.model_id))
            options = {"use": "deerflow_enterprise.models:EmployeeChatOpenAI", "base_url": model.base_url}
            if preset in ("deepseek", "kimi-k3", "glm-5.3"):
                reasoning = {"thinking": "optional" if preset == "deepseek" else "required", "dialect": "none" if preset == "kimi-k3" else "openai_extra_body"}
                if preset == "glm-5.3":
                    reasoning["history"] = "preserve"
                model_class = "EmployeeChatKimi" if preset == "kimi-k3" else "EmployeeChatDeepSeek"
                options = {"use": f"deerflow_enterprise.models:{model_class}", "api_base": model.base_url, "reasoning": reasoning}
            elif preset == "vllm":
                options["reasoning"] = {"thinking": "optional", "dialect": "vllm_chat_template"}
            profiles.append(
                ModelConfig(
                    name=model.model_id,
                    display_name=model.display_name,
                    model=model.model_id,
                    api_key="enterprise-backend-resolved",
                    max_tokens=model.max_output_tokens,
                    context_window=model.context_window,
                    summarization_trigger_tokens=model.compact_tokens,
                    enterprise_ref=reference,
                    enterprise_model_id=model.model_id,
                    max_retries=0,
                    **options,
                )
            )
        scoped = base.model_copy(deep=True)
        scoped.models = profiles
        scoped._build_name_indexes()
        # Utility model settings must never reference a globally shared key.
        for name in ("title", "summarization", "suggestions", "input_polish"):
            item = getattr(scoped, name, None)
            if item is not None and hasattr(item, "model_name"):
                item.model_name = None
        return scoped


def validate_deployment(config):
    from deerflow.config.deployment_config import multi_instance_declaration

    try:
        workers = [int(os.environ.get(variable, "1")) for variable in ("GATEWAY_WORKERS", "WEB_CONCURRENCY")]
    except ValueError:
        raise CatalogError("Gateway worker counts must be positive integers.") from None
    if any(count != 1 for count in workers) or multi_instance_declaration(config) is not None:
        raise CatalogError("The enterprise integration currently requires one Gateway instance with one worker.")


@lru_cache(maxsize=1)
def get_service() -> EnterpriseService:
    from deerflow.config.app_config import get_app_config
    from deerflow.config.paths import get_paths

    settings_path = os.environ.get("DEER_FLOW_ENTERPRISE_CONFIG")
    if not settings_path:
        raise CatalogError("DEER_FLOW_ENTERPRISE_CONFIG must point to operator-controlled enterprise settings.")
    validate_deployment(get_app_config(use_runtime_override=False))
    settings = Settings.from_file(Path(settings_path))
    store = CredentialStore(get_paths().base_dir / "enterprise" / "credentials", DeploymentCipher())
    catalog = CatalogClient(settings.resolve_url, settings.model_hosts, host_header=settings.resolve_host_header)
    return EnterpriseService(settings, store, catalog)
