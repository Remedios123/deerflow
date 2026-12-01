import json
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet

from deerflow_enterprise.catalog import CatalogClient, CatalogError
from deerflow_enterprise.credentials import CredentialStore
from deerflow_enterprise.service import EnterpriseService, Settings


def configured(tmp_path, handler):
    settings = Settings(resolve_url="https://models.example/resolve", model_hosts={"192.0.2.10"})
    client = CatalogClient(settings.resolve_url, settings.model_hosts, transport=httpx.MockTransport(handler))
    store = CredentialStore(tmp_path, Fernet(Fernet.generate_key()))
    provider = SimpleNamespace(issuer="https://sso.example/realms/staff", client_id="deerflow", client_secret="client-secret", token_endpoint_auth_method="client_secret_post", token_endpoint=None)
    service = EnterpriseService(
        settings, store, client, provider_loader=lambda: provider, transport=httpx.MockTransport(handler), owner_validator=lambda owner: SimpleNamespace(id=owner, disabled=False, oauth_provider="mcp-gateway", oauth_id="subject-a")
    )
    return service, store, provider


def identity(employee="000123"):
    return SimpleNamespace(subject="subject-a", claims={"employee_id": employee}, tokens={"access_token": "staff-access", "refresh_token": "staff-refresh", "expires_in": 600})


def test_foreground_grant_keeps_sealed_request_ip(tmp_path):
    def resolve(request):
        ip = json.loads(request.content)["clientIps"][0]
        return httpx.Response(
            200, json={"state": True, "value": [{"modelId": "flash", "modelValue": "wire-flash", "modelName": "Flash", "baseUrl": "http://192.0.2.10/", "apiKey": "key-" + ip, "maxOutputTokens": 100, "maxContextTokens": 1000}]}
        )

    from deerflow.config.app_config import AppConfig

    service, _, provider = configured(tmp_path, resolve)
    try:
        service.signed_in("owner-a", identity(), provider)
        base = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
        service.record_ip("owner-a", "10.1.1.2")
        reference = service.app_config(base, "owner-a", "10.1.1.2").models[0].enterprise_ref
        service.record_ip("owner-a", "10.1.1.3")
        assert service.grant(reference, "flash").api_key == "key-10.1.1.2"
    finally:
        service.close()


def test_disabled_employee_cannot_reuse_saved_token(tmp_path):
    user = SimpleNamespace(id="owner-a", disabled=False, oauth_provider="mcp-gateway", oauth_id="subject-a")
    service, _, provider = configured(tmp_path, lambda request: pytest.fail("No network is needed"))
    service.owner_validator = lambda owner: user
    try:
        service.signed_in("owner-a", identity(), provider)
        assert service.access_token("owner-a") == "staff-access"
        user.disabled = True
        with pytest.raises(CatalogError):
            service.access_token("owner-a")
    finally:
        service.close()


def test_valid_short_token_without_refresh_is_usable_until_expiry(tmp_path, monkeypatch):
    import deerflow_enterprise.service as module

    now = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: now[0])
    service, _, provider = configured(tmp_path, lambda request: pytest.fail("Unrefreshable token must not trigger network"))
    raw = identity()
    raw.tokens = {"access_token": "staff-access"}
    try:
        service.signed_in("owner-a", raw, provider)
        now[0] = 1001.0
        assert service.access_token("owner-a") == "staff-access"
        now[0] = 1060.0
        with pytest.raises(CatalogError):
            service.access_token("owner-a")
    finally:
        service.close()


def test_sign_in_uses_protected_claim_and_preserves_leading_zero(tmp_path):
    service, store, provider = configured(tmp_path, lambda request: httpx.Response(500))
    try:
        service.signed_in("owner-a", identity(), provider)
        employee = service.employee("owner-a", "10.1.1.2")
        assert employee.account == "000123"
        assert service.access_token("owner-a") == "staff-access"
        assert "staff-access" not in next(tmp_path.glob("*.credential")).read_text()
        service.signed_out("owner-a")
        with pytest.raises(CatalogError):
            service.employee("owner-a", "10.1.1.2")
    finally:
        service.close()


def test_unprotected_username_is_not_an_employee_claim(tmp_path):
    service, _, provider = configured(tmp_path, lambda request: httpx.Response(500))
    raw = identity()
    raw.claims = {"preferred_username": "admin"}
    try:
        with pytest.raises(CatalogError):
            service.signed_in("owner-a", raw, provider)
    finally:
        service.close()


def test_refresh_network_failure_keeps_reusable_grant(tmp_path):
    def fail(request):
        raise httpx.ConnectError("sentinel-private-message")

    service, store, provider = configured(tmp_path, fail)
    try:
        service.signed_in("owner-a", identity(), provider)
        record = store.load("owner-a")
        record["expires_at"] = 0
        store.save("owner-a", record)
        with pytest.raises(CatalogError) as error:
            service.access_token("owner-a")
        assert "sentinel-private-message" not in str(error.value)
        assert store.load("owner-a")["refresh_token"] == "staff-refresh"
    finally:
        service.close()


def test_refresh_invalid_grant_requires_sign_in(tmp_path):
    def handler(request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={"issuer": "https://sso.example/realms/staff", "token_endpoint": "https://sso.example/token"})
        return httpx.Response(400, json={"error": "invalid_grant"})

    service, store, provider = configured(tmp_path, handler)
    try:
        service.signed_in("owner-a", identity(), provider)
        record = store.load("owner-a")
        record["expires_at"] = 0
        store.save("owner-a", record)
        with pytest.raises(CatalogError):
            service.access_token("owner-a")
        assert store.load("owner-a") is None
    finally:
        service.close()


@pytest.mark.parametrize("preset", [None, "deepseek", "vllm"])
def test_request_profiles_have_references_but_never_real_keys(tmp_path, preset):
    from deerflow.config.app_config import AppConfig

    def handler(request):
        assert json.loads(request.content)["userName"] == "000123"
        return httpx.Response(
            200,
            json={
                "state": True,
                "value": [
                    {
                        "modelId": "flash",
                        "modelValue": "real-flash",
                        "modelName": "Flash",
                        "baseUrl": "http://192.0.2.10/",
                        "apiKey": "sentinel-newapi",
                        "maxOutputTokens": 16384,
                        "maxContextTokens": 200000,
                        "autoCompactWindow": 160000,
                        "autocompactPctOverride": 65,
                    }
                ],
            },
        )

    from dataclasses import replace

    service, _, provider = configured(tmp_path, handler)
    if preset:
        service.settings = replace(service.settings, model_reasoning={"flash": preset})
    try:
        service.signed_in("owner-a", identity(), provider)
        original = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
        scoped = service.app_config(original, "owner-a", "10.1.1.2")
        assert original.models == []
        profile = scoped.get_model_config("flash")
        assert profile.model == "flash"
        assert profile.display_name == "Flash"
        if preset:
            assert profile.supports_thinking
            assert not profile.supports_reasoning_effort
            assert profile.reasoning.dialect == ("openai_extra_body" if preset == "deepseek" else "vllm_chat_template")
        else:
            assert not profile.supports_thinking
        assert "sentinel-newapi" not in json.dumps(scoped.model_dump(mode="json"))
        assert scoped.models[0].enterprise_ref["owner"] == "owner-a"
        assert scoped.models[0].summarization_trigger_tokens == 130000
        assert service.grant(scoped.models[0].enterprise_ref, "flash").model_id == "flash"
        forged = {**scoped.models[0].enterprise_ref, "client_ip": "10.2.2.2"}
        with pytest.raises(CatalogError):
            service.grant(forged, "flash")
    finally:
        service.close()


def test_multi_instance_and_multi_worker_are_refused(monkeypatch):
    from deerflow.config.app_config import AppConfig

    from deerflow_enterprise.service import validate_deployment

    config = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"})
    monkeypatch.setenv("GATEWAY_WORKERS", "1")
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("DEER_FLOW_MULTI_INSTANCE", raising=False)
    validate_deployment(config)
    config.deployment.multi_instance = True
    with pytest.raises(CatalogError):
        validate_deployment(config)
    config.deployment.multi_instance = False
    monkeypatch.setenv("DEER_FLOW_MULTI_INSTANCE", "1")
    with pytest.raises(CatalogError):
        validate_deployment(config)
    monkeypatch.setenv("DEER_FLOW_MULTI_INSTANCE", "false")
    monkeypatch.setenv("GATEWAY_WORKERS", "2")
    with pytest.raises(CatalogError):
        validate_deployment(config)


def skillhub_fixture(tmp_path, *, cache_max_bytes=10 * 1024**3, cache_idle_seconds=604800):
    from hashlib import sha256
    from io import BytesIO
    from zipfile import ZipFile

    from deerflow.config.app_config import AppConfig

    from deerflow_enterprise.skillhub import SkillHubService, SkillHubSettings

    class SkillHub:
        def __init__(self):
            self.downloads = []
            self.failures = {}
            self.redirect = None
            self.bad_package = False
            self.now = 1000
            self.current_version = "1.0.0"
            self.default_is_preview = False
            self.acknowledge_namespace_scope = True
            self.search_scopes = []

        def __call__(self, request):
            assert request.url.host == "skillhub.example"
            assert request.url.path.startswith("/skillhub/")
            token = request.headers["authorization"]
            if token in self.failures:
                error_code, status = self.failures[token]
                return httpx.Response(status, json={"code": status, "errorCode": error_code})
            path = request.url.path.removeprefix("/skillhub")
            if path == "/api/web/skills":
                rows = [
                    {
                        "namespace": "team",
                        "slug": slug,
                        "displayName": slug.title(),
                        "summary": "Corporate writing",
                        "publishedVersion": {"status": "PUBLISHED", "version": self.current_version},
                    }
                    for slug in ("writer", "editor", "reviewer")
                ]
                rows.append({"namespace": "team", "slug": "draft", "ownerPreviewVersion": {"status": "SCANNING", "version": "1.0.0"}})
                scope = request.url.params.get("namespaceScope")
                self.search_scopes.append(scope)
                if scope == "PERSONAL":
                    rows = [{**rows[0], "namespace": "personal-1234abcd"}]
                headers = {"X-SkillHub-Namespace-Scope": scope} if scope and self.acknowledge_namespace_scope else {}
                return httpx.Response(200, headers=headers, json={"code": 0, "data": {"items": rows, "total": len(rows), "page": int(request.url.params["page"]), "size": 20}})
            slug = path.split("/")[5]
            if path.endswith("/" + slug):
                data = {"publishedVersion": {"status": "PUBLISHED", "version": self.current_version}}
                return httpx.Response(200, json={"code": 0, "data": data})
            if path.endswith("/resolve") and self.default_is_preview and "version" not in request.url.params:
                return httpx.Response(400, json={"code": 400})
            offset = ("writer", "editor", "reviewer").index(slug) * 10
            version = request.url.params.get("version", self.current_version) if path.endswith("/resolve") else path.split("/")[-2 if path.endswith("/download") else -1]
            version_id = offset + int(version[0])
            content = f"---\nname: {slug}\ndescription: Corporate writing\n---\n\nWrite professionally.\n".encode()
            fingerprint = "sha256:" + sha256(f"SKILL.md:{sha256(content).hexdigest()}\n".encode()).hexdigest()
            if path.endswith("/resolve"):
                return httpx.Response(
                    200,
                    json={"code": 0, "data": {"namespace": "team", "slug": slug, "version": version, "versionId": version_id, "fingerprint": fingerprint}},
                )
            if path.endswith("/download"):
                self.downloads.append((token, slug, version))
                if self.redirect:
                    return httpx.Response(302, headers={"Location": self.redirect})
                package = BytesIO()
                with ZipFile(package, "w") as archive:
                    archive.writestr("SKILL.md", content)
                    if self.bad_package:
                        archive.writestr("references/extra.txt", "Unpublished content")
                return httpx.Response(200, content=package.getvalue())
            info = {"id": version_id, "version": version, "status": "PUBLISHED", "parsedMetadataJson": json.dumps({"name": slug, "description": "Corporate writing"})}
            return httpx.Response(200, json={"code": 0, "data": info})

    upstream = SkillHub()
    app_config = AppConfig(models=[], sandbox={"use": "deerflow.sandbox.local:LocalSandboxProvider"}, skill_scan={"enabled": False}, skill_evolution={"security_fail_closed": False})
    settings = SkillHubSettings(enabled=True, base_url="https://skillhub.example/skillhub/", cache_max_bytes=cache_max_bytes, cache_idle_seconds=cache_idle_seconds)

    def new_service():
        return SkillHubService(settings, tmp_path, lambda owner: f"access-{owner}", transport=httpx.MockTransport(upstream), clock=lambda: upstream.now, app_config=app_config)

    return new_service, upstream


def test_skillhub_catalog_is_scoped_and_requires_upstream_support(tmp_path):
    from deerflow_enterprise.skillhub import SkillHubError

    new_service, upstream = skillhub_fixture(tmp_path)
    service = new_service()
    personal = service.catalog("alice", "writing", 1, "PERSONAL")
    assert [(skill["namespace"], skill["slug"]) for skill in personal["items"]] == [("personal-1234abcd", "writer")]
    assert (personal["page"], personal["total"]) == (1, 1)
    enterprise = service.catalog("alice", "writing", 0, "ENTERPRISE")
    assert {skill["namespace"] for skill in enterprise["items"]} == {"team"}
    assert upstream.search_scopes == ["PERSONAL", "ENTERPRISE"]

    upstream.acknowledge_namespace_scope = False
    with pytest.raises(SkillHubError):
        service.catalog("alice", "writing", 0, "PERSONAL")


def test_skillhub_selection_pins_published_release_per_user_without_downloading(tmp_path):
    from deerflow_enterprise.skillhub import skillhub_name

    new_service, upstream = skillhub_fixture(tmp_path)
    service = new_service()
    result = service.catalog("alice", "writing", 0)
    assert [skill["slug"] for skill in result["items"]] == ["writer", "editor", "reviewer"]
    assert service.set_selection("alice", "team", "writer", True) == {"enabled": True, "pinned_version": "1.0.0"}
    assert upstream.downloads == []
    assert service.list_enabled("bob") == []
    upstream.current_version = "2.0.0"
    restarted = new_service()
    assert restarted.set_selection("alice", "team", "writer", True)["pinned_version"] == "1.0.0"
    metadata = restarted.resolve_selection("alice", skillhub_name("team", "writer"))
    assert metadata["version"] == "1.0.0"
    assert metadata["version_id"] == 1
    assert restarted.catalog("alice", "", 0)["items"][0]["pinned_version"] == "1.0.0"
    assert restarted.set_selection("alice", "team", "writer", False) == {"enabled": False, "pinned_version": None}
    assert restarted.list_enabled("alice") == []


def test_skillhub_rechecks_each_user_before_shared_cache_reuse(tmp_path):
    from deerflow_enterprise.skillhub import SkillHubError, skillhub_name

    new_service, upstream = skillhub_fixture(tmp_path)
    service = new_service()
    for owner in ("alice", "bob"):
        service.set_selection(owner, "team", "writer", True)
    name = skillhub_name("team", "writer")
    with service.prepare("alice", name) as (_, path):
        assert (path / "SKILL.md").is_file()
    with new_service().prepare("bob", name) as (_, path_again):
        assert path_again == path
    assert upstream.downloads == [("Bearer access-alice", "writer", "1.0.0")]
    upstream.failures["Bearer access-bob"] = ("skillhub.enterprise.account.blocked", 403)
    with pytest.raises(SkillHubError) as error:
        with new_service().prepare("bob", name):
            pytest.fail("A denied caller is not allowed to use cached content")
    assert error.value.code == "skillhub.enterprise.account.blocked"
    assert len(upstream.downloads) == 1


def test_skillhub_concurrent_first_use_downloads_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from deerflow_enterprise.skillhub import skillhub_name

    new_service, upstream = skillhub_fixture(tmp_path)
    service = new_service()
    for owner in ("alice", "bob"):
        service.set_selection(owner, "team", "writer", True)
    active = Barrier(2)

    def prepare(owner):
        with new_service().prepare(owner, skillhub_name("team", "writer")) as (_, path):
            active.wait(timeout=15)
            return path

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(set(pool.map(prepare, ["alice", "bob"]))) == 1
    assert len(upstream.downloads) == 1


def test_skillhub_prune_retains_active_leases_then_evicts_idle_data(tmp_path):
    from deerflow_enterprise.skillhub import skillhub_name

    new_service, upstream = skillhub_fixture(tmp_path, cache_idle_seconds=10)
    service = new_service()
    service.set_selection("alice", "team", "writer", True)
    name = skillhub_name("team", "writer")
    with service.prepare("alice", name) as (_, path):
        upstream.now += 11
        new_service().prune()
        assert path.is_dir()
    upstream.now += 11
    new_service().prune()
    assert not path.exists()


def test_skillhub_cache_evicts_least_recently_used_content_at_capacity(tmp_path):
    from deerflow_enterprise.skillhub import skillhub_name

    new_service, upstream = skillhub_fixture(tmp_path, cache_max_bytes=190)
    service = new_service()
    paths = {}
    for slug in ("writer", "editor", "writer", "reviewer"):
        service.set_selection("alice", "team", slug, True)
        with service.prepare("alice", skillhub_name("team", slug)) as (_, path):
            paths[slug] = path
        upstream.now += 1
    assert paths["writer"].is_dir()
    assert not paths["editor"].exists()
    assert paths["reviewer"].is_dir()


@pytest.mark.parametrize("failure", ["fingerprint", "redirect"])
def test_skillhub_failed_package_never_publishes_or_poisons_retry(tmp_path, failure):
    from deerflow_enterprise.skillhub import SkillHubError, skillhub_name

    new_service, upstream = skillhub_fixture(tmp_path)
    service = new_service()
    service.set_selection("alice", "team", "writer", True)
    if failure == "fingerprint":
        upstream.bad_package = True
    else:
        upstream.redirect = "https://unauthorized.example/skill.zip"
    name = skillhub_name("team", "writer")
    with pytest.raises(SkillHubError):
        with service.prepare("alice", name):
            pytest.fail("An unvalidated package must never reach the consumer")
    upstream.redirect = None
    upstream.bad_package = False
    with service.prepare("alice", name) as (_, path):
        assert (path / "SKILL.md").is_file()
    assert len(upstream.downloads) == 2


def test_skillhub_pins_published_version_when_default_points_to_owner_preview(tmp_path):
    new_service, upstream = skillhub_fixture(tmp_path)
    upstream.default_is_preview = True
    service = new_service()
    assert service.catalog("alice", "", 0)["items"][0]["version"] == "1.0.0"
    assert service.set_selection("alice", "team", "writer", True)["pinned_version"] == "1.0.0"
