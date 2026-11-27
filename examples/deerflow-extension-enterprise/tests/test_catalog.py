import json

import httpx
import pytest

from deerflow_enterprise.catalog import CatalogClient, CatalogError, Employee, parse_models


def entry(**changes):
    return dict(
        modelId="flash",
        modelName="Flash",
        modelValue="real-flash",
        baseUrl="http://192.0.2.10:8810/",
        apiKey="sentinel-alice",
        maxOutputTokens=16384,
        maxContextTokens=200000,
        autoCompactWindow=160000,
        autocompactPctOverride=65,
        **changes,
    )


def test_parse_models_keeps_key_private_and_compaction_conservative():
    model = parse_models({"state": True, "value": [entry()]}, {"192.0.2.10"})[0]
    assert model.model_id == "flash"
    assert model.public()["model"] == "flash"
    assert model.public()["display_name"] == "Flash"
    assert model.base_url == "http://192.0.2.10:8810/v1"
    assert model.compact_tokens == 130000
    assert "sentinel-alice" not in repr(model)
    assert "sentinel-alice" not in json.dumps(model.public())


@pytest.mark.parametrize("url", ["http://evil.example/v1", "http://user:pass@192.0.2.10/", "http://192.0.2.10/?key=secret", "file:///etc/passwd"])
def test_model_endpoint_is_operator_allowlisted(url):
    item = entry()
    item["baseUrl"] = url
    with pytest.raises(CatalogError):
        parse_models({"state": True, "value": [item]}, {"192.0.2.10"})


def test_key_is_not_optional_or_coerced():
    item = entry()
    item["apiKey"] = ""
    with pytest.raises(CatalogError):
        parse_models({"state": True, "value": [item]}, {"192.0.2.10"})


@pytest.mark.parametrize("key", ["sentinel-é", "sentinel secret", "sentinel\x7f", "sentinel\r\nsecret"])
def test_invalid_key_is_rejected_before_http_header_errors_can_expose_it(key):
    item = entry()
    item["apiKey"] = key
    with pytest.raises(CatalogError) as error:
        parse_models({"state": True, "value": [item]}, {"192.0.2.10"})
    assert key not in str(error.value)


def test_duplicate_model_identity_rejected():
    with pytest.raises(CatalogError):
        parse_models({"state": True, "value": [entry(), entry()]}, {"192.0.2.10"})


def test_qwen_compaction_and_existing_v1_path():
    item = entry()
    item.update(maxContextTokens=128000, autoCompactWindow=100000, baseUrl="http://192.0.2.10:8810/v1/")
    model = parse_models({"state": True, "value": [item]}, {"192.0.2.10"})[0]
    assert model.compact_tokens == 83200
    assert model.base_url.endswith("/v1") and not model.base_url.endswith("/v1/v1")


def test_resolve_body_and_user_ip_cache_isolation():
    calls = []

    def respond(request):
        body = json.loads(request.content)
        calls.append(body)
        item = entry()
        item["apiKey"] = "key-" + body["userName"]
        return httpx.Response(200, json={"state": True, "value": [item]})

    client = CatalogClient("https://resolve.example/resolve", {"192.0.2.10"}, transport=httpx.MockTransport(respond))
    alice = Employee("issuer", "subject-a", "000123", "10.1.1.1")
    bob = Employee("issuer", "subject-b", "000124", "10.1.1.1")
    try:
        assert client.models(alice)[0].api_key != client.models(bob)[0].api_key
        client.models(alice)
        assert len(calls) == 2
        assert calls[0] == {"clientIps": ["10.1.1.1"], "userAccount": "apex000123", "userName": "000123"}
        client.models(Employee("issuer", "subject-a", "000123", "10.1.1.2"))
        assert len(calls) == 3
    finally:
        client.close()


def test_resolve_failure_never_exposes_body_or_cached_other_employee():
    client = CatalogClient("https://resolve.example/resolve", {"192.0.2.10"}, transport=httpx.MockTransport(lambda request: httpx.Response(403, text="secret-upstream-body")))
    try:
        with pytest.raises(CatalogError) as error:
            client.models(Employee("issuer", "subject-a", "123", "10.1.1.1"))
        assert "secret-upstream-body" not in str(error.value)
    finally:
        client.close()


def test_request_ip_is_audit_data_and_accepts_loopback():
    assert Employee("issuer", "subject-a", "123", "127.0.0.1").client_ip == "127.0.0.1"
    with pytest.raises(CatalogError):
        Employee("issuer", "subject-a", 123, "10.1.1.1")
