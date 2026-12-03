"""Exercise private production configuration, ingress, and generated builds."""

import importlib.util
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).parents[3]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_linux_initialization_keeps_credentials_and_enables_full_stack(tmp_path):
    init = load("enterprise_init", "deploy/enterprise/init_config.py")
    init.initialize(
        ROOT,
        tmp_path / "config",
        platform="linux",
        public_origin="https://agents.example.org",
    )
    config = yaml.safe_load((tmp_path / "config/config.yaml").read_text("utf8"))
    assert config["database"]["backend"] == "postgres"
    assert config["database"]["postgres_url"] == "$DATABASE_URL"
    assert (
        config["sandbox"]["use"] == "deerflow.community.aio_sandbox:AioSandboxProvider"
    )
    assert config["sandbox"]["image"] == "$AIO_SANDBOX_IMAGE"
    assert config["sandbox"]["replicas"] == 4
    assert config["recursion_limit"] == config["max_recursion_limit"] == 5000
    assert config["skill_evolution"]["enabled"] is False
    assert config["memory"]["enabled"] and config["scheduler"]["enabled"]
    assert not config["models"]
    assert (
        json.loads((tmp_path / "config/enterprise.json").read_text("utf8")).get(
            "mode", "full"
        )
        == "full"
    )
    site = (tmp_path / "config/site.env").read_text("utf8")
    assert (
        "KEYCLOAK_REDIRECT_URI=https://agents.example.org/api/v1/auth/callback/mcp-gateway"
        in site
    )
    assert "AUTH_TRUSTED_PROXIES=nginx" in site
    keys = (tmp_path / "config/secrets.env").read_bytes()
    assert b"POSTGRES_PASSWORD=" in keys and b"DATABASE_URL=postgresql://" in keys
    with pytest.raises(SystemExit):
        init.initialize(
            ROOT,
            tmp_path / "config",
            platform="linux",
            public_origin="https://agents.example.org",
        )
    assert (tmp_path / "config/secrets.env").read_bytes() == keys


def test_tls_render_preserves_callback_and_pins_edge_scheme(tmp_path):
    renderer = load("enterprise_nginx", "deploy/enterprise/render_nginx.py")
    output = tmp_path / "nginx.conf"
    renderer.render(
        ROOT / "docker/nginx/nginx.conf", output, tls_host="agents.example.org"
    )
    text = output.read_text("utf8")
    assert "listen 2026 ssl default_server;" in text
    assert "server_name agents.example.org;" in text
    assert "ssl_certificate /etc/nginx/tls/fullchain.pem;" in text
    assert "location = /" in text and "return 302 /login;" in text
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in text
    assert "proxy_set_header X-Forwarded-Proto $forwarded_proto;" not in text
    assert "location /api/v1/auth/" in text or "location /api/" in text
    with pytest.raises(ValueError):
        renderer.render(
            ROOT / "docker/nginx/nginx.conf",
            output,
            tls_host="bad.example; include evil;",
        )


def test_compose_has_only_tls_ingress_and_explicit_persistent_storage(tmp_path):
    module = load("enterprise_compose", "deploy/enterprise/linux/render_compose.py")
    output = tmp_path / "compose.yaml"
    module.render(ROOT, Path("/data/deerflow"), output)
    services = yaml.safe_load(output.read_text("utf8"))["services"]
    assert set(services) == {"nginx", "frontend", "gateway", "redis", "postgres"}
    assert services["nginx"]["ports"] == ["${BIND_HOST:-0.0.0.0}:443:2026"]
    assert all(
        not service.get("ports")
        for name, service in services.items()
        if name != "nginx"
    )
    gateway = services["gateway"]
    assert "/var/run/docker.sock:/var/run/docker.sock" in gateway["volumes"]
    assert (
        gateway["environment"]["DEER_FLOW_IDENTITY_ADAPTER"]
        == "deerflow_enterprise.gateway:EnterpriseIdentityAdapter"
    )
    assert (
        gateway["environment"]["DEER_FLOW_HOST_BASE_DIR"]
        == "/data/deerflow/data/gateway"
    )
    assert (
        gateway["environment"]["DEER_FLOW_ENTERPRISE_CONFIG"]
        == "/etc/deerflow/enterprise.json"
    )
    assert gateway["environment"]["AUTH_TRUSTED_PROXIES"] == "nginx"
    assert gateway["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert services["postgres"]["volumes"] == [
        "/data/deerflow/data/postgres:/var/lib/postgresql/data"
    ]
    assert not any("REPLACE" in str(v) for v in gateway["volumes"])


def test_build_generator_reuses_upstream_images_and_builds_only_enterprise_backend(
    tmp_path,
):
    module = load("enterprise_build", "deploy/enterprise/linux/prepare_build.py")
    module.prepare(ROOT, tmp_path)
    backend = (tmp_path / "backend.Dockerfile").read_text("utf8")
    assert "FROM ${UPSTREAM_BACKEND_IMAGE}" in backend
    assert "COPY backend /app/backend" in backend
    assert (
        "uv sync --locked --no-dev --group extensions --extra postgres --extra redis"
        in backend
    )
    assert not (tmp_path / "frontend.Dockerfile").exists()
    assert "apt-get" not in backend and "npm install" not in backend
    assert "TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache" in backend
    assert "o200k_base" in backend
    images = json.loads(
        (ROOT / "deploy/enterprise/linux/upstream-images.json").read_text("utf8")
    )
    assert images["frontend"]["image"].startswith(
        "ghcr.io/bytedance/deer-flow-frontend:sha-"
    )
    assert images["frontend"]["revision"] == images["backend"]["revision"]


def test_explicit_default_https_port_is_normalized_before_private_files(tmp_path):
    init = load("enterprise_init_port", "deploy/enterprise/init_config.py")
    init.initialize(
        ROOT, tmp_path, platform="linux", public_origin="https://agents.example.org:443"
    )
    site = (tmp_path / "site.env").read_text("utf8")
    assert "DEER_FLOW_PUBLIC_ORIGIN=https://agents.example.org\n" in site
    assert ":443/api/v1/auth/callback" not in site


@pytest.mark.parametrize(
    "index",
    [
        "https://user:private-password@pypi.example.org/simple",
        "https://pypi.example.org/simple?token=private-password",
    ],
)
def test_index_credentials_are_rejected_before_build_metadata(tmp_path, index):
    module = load(
        "enterprise_build_secrets", "deploy/enterprise/linux/prepare_build.py"
    )
    with pytest.raises(ValueError, match="public HTTPS") as caught:
        module.prepare(ROOT, tmp_path, index_url=index)
    assert "private-password" not in str(caught.value)
    assert not (tmp_path / "backend.Dockerfile").exists()


def test_tls_preflight_rejects_another_hostname(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    bash = (
        shutil.which("bash")
        if os.name != "nt"
        else str(Path(shutil.which("git")).parents[1] / "bin/bash.exe")
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "agents.example.org")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("agents.example.org")]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "fullchain.pem", tmp_path / "privkey.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    command = [
        bash,
        (ROOT / "deploy/enterprise/linux/deploy.sh").as_posix(),
        "verify-tls",
        cert_file.as_posix(),
        key_file.as_posix(),
    ]
    correct = subprocess.run(
        [*command, "agents.example.org"], capture_output=True, text=True
    )
    assert correct.returncode == 0, correct.stderr
    wrong = subprocess.run(
        [*command, "another.example.org"], capture_output=True, text=True
    )
    assert wrong.returncode != 0
