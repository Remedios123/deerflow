"""Derive a production deployment from the pinned upstream Compose file."""

from __future__ import annotations

import argparse
from pathlib import Path

import yaml


def render(source: Path, home: Path, output: Path):
    root = home.as_posix().rstrip("/")
    if not root.startswith("/data/") or any(c in root for c in "\n\r:$"):
        raise ValueError("Deployment home must be an absolute path beneath /data")
    document = yaml.safe_load((source / "docker/docker-compose.yaml").read_text("utf8"))
    services = document["services"]
    del services["provisioner"]
    for service in services.values():
        service.pop("container_name", None)
        service.pop("build", None)
    nginx = services["nginx"]
    nginx["image"] = "${NGINX_IMAGE:-public.ecr.aws/docker/library/nginx:1.31.2-alpine}"
    nginx["ports"] = ["${BIND_HOST:-0.0.0.0}:443:2026"]
    nginx["volumes"] = [
        f"{root}/config/nginx.conf:/etc/nginx/nginx.conf.template:ro",
        f"{root}/config/tls:/etc/nginx/tls:ro",
    ]
    frontend = services["frontend"]
    frontend["image"] = "${FRONTEND_IMAGE:?Set FRONTEND_IMAGE in images.env}"
    frontend.pop("env_file", None)
    services["redis"]["image"] = (
        "${REDIS_IMAGE:-public.ecr.aws/docker/library/redis:7-alpine}"
    )
    services["redis"]["volumes"] = [f"{root}/data/redis:/data"]
    gateway = services["gateway"]
    gateway["image"] = "${GATEWAY_IMAGE:?Set GATEWAY_IMAGE in images.env}"
    gateway["command"] = (
        'sh -c "cd backend && PYTHONPATH=. exec uv run --no-sync uvicorn app.gateway.app:app --host 0.0.0.0 --port 8001 --workers 1 --timeout-graceful-shutdown 10 --no-proxy-headers"'
    )
    env = dict(item.split("=", 1) for item in gateway["environment"])
    env.update(
        {
            "DEER_FLOW_IDENTITY_ADAPTER": "deerflow_enterprise.gateway:EnterpriseIdentityAdapter",
            "DEER_FLOW_ENTERPRISE_CONFIG": "/etc/deerflow/enterprise.json",
            "DEER_FLOW_HOST_BASE_DIR": f"{root}/data/gateway",
            "DEER_FLOW_HOME": "/app/backend/.deer-flow",
            "DEER_FLOW_MULTI_INSTANCE": "false",
            "AUTH_TRUSTED_PROXIES": "nginx",
            "DEER_FLOW_STREAM_BRIDGE_REDIS_URL": "redis://redis:6379/0",
            "DEER_FLOW_DATABASE_DIR": "/app/backend/.deer-flow/data",
            "NO_PROXY": "${NO_PROXY:-},localhost,127.0.0.1,::1,nginx,gateway,frontend,redis,postgres,host.docker.internal",
            "no_proxy": "${NO_PROXY:-},localhost,127.0.0.1,::1,nginx,gateway,frontend,redis,postgres,host.docker.internal",
        }
    )
    gateway["environment"] = env
    gateway["env_file"] = [
        f"{root}/config/site.env",
        f"{root}/config/secrets.env",
        f"{root}/config/images.env",
    ]
    gateway["volumes"] = [
        f"{root}/config/config.yaml:/app/backend/config.yaml:ro",
        f"{root}/config/extensions_config.json:/app/backend/extensions_config.json",
        f"{root}/config/enterprise.json:/etc/deerflow/enterprise.json:ro",
        f"{root}/data/gateway:/app/backend/.deer-flow",
        f"{root}/data/skills:{root}/data/skills:ro",
        "/var/run/docker.sock:/var/run/docker.sock",
    ]
    env["DEER_FLOW_SKILLS_PATH"] = f"{root}/data/skills"
    gateway["depends_on"]["postgres"] = {"condition": "service_healthy"}
    services["postgres"] = {
        "image": "${POSTGRES_IMAGE:-public.ecr.aws/docker/library/postgres:17-alpine}",
        "environment": {
            "POSTGRES_USER": "${POSTGRES_USER:?}",
            "POSTGRES_DB": "${POSTGRES_DB:?}",
            "POSTGRES_PASSWORD": "${POSTGRES_PASSWORD:?}",
        },
        "volumes": [f"{root}/data/postgres:/var/lib/postgresql/data"],
        "healthcheck": {
            "test": ["CMD-SHELL", 'pg_isready -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'],
            "interval": "5s",
            "timeout": "5s",
            "retries": 20,
        },
        "networks": ["deer-flow"],
        "restart": "unless-stopped",
    }
    document.pop("volumes", None)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        yaml.safe_dump(document, sort_keys=False), encoding="utf8", newline="\n"
    )
    output.chmod(0o600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    render(**vars(parser.parse_args()))
