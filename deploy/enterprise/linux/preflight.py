"""Offline preflight: validate operator contracts without exposing secrets."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from deerflow_enterprise.service import Settings

root = Path("/output")
config = yaml.safe_load((root / "config.yaml").read_text("utf8"))
enterprise = json.loads((root / "enterprise.json").read_text("utf8"))
mcp = json.loads((root / "extensions_config.json").read_text("utf8"))
for name in (
    "DEER_FLOW_PUBLIC_ORIGIN",
    "KEYCLOAK_ISSUER",
    "KEYCLOAK_CLIENT_ID",
    "KEYCLOAK_CLIENT_SECRET",
    "KEYCLOAK_REDIRECT_URI",
    "REGISTRY_MCP_URL",
    "REGISTRY_TOKEN_URL",
    "REGISTRY_DISCOVERY_CLIENT_ID",
    "REGISTRY_DISCOVERY_CLIENT_SECRET",
    "AUTH_JWT_SECRET",
    "DEER_FLOW_CREDENTIALS_KEY",
    "DATABASE_URL",
):
    value = os.environ.get(name, "")
    if not value or "REPLACE" in value:
        raise SystemExit(f"Fill private deployment setting: {name}")
if "REPLACE" in json.dumps(enterprise):
    raise SystemExit("Fill private enterprise.json settings")
origin = os.environ["DEER_FLOW_PUBLIC_ORIGIN"]
if (
    urlsplit(origin).scheme != "https"
    or os.environ["KEYCLOAK_REDIRECT_URI"]
    != origin + "/api/v1/auth/callback/mcp-gateway"
):
    raise SystemExit("OIDC callback must exactly match the HTTPS site origin")
if enterprise["registry_url"] != os.environ["REGISTRY_MCP_URL"]:
    raise SystemExit("Registry URLs must match")
if (
    config["database"]["backend"] != "postgres"
    or config["sandbox"]["use"] != "deerflow.community.aio_sandbox:AioSandboxProvider"
):
    raise SystemExit("Use the production PostgreSQL and AIO sandbox configuration")
if set(
    name for name, entry in mcp["mcpServers"].items() if entry.get("enabled", True)
) != {enterprise.get("registry_server", "registry")}:
    raise SystemExit("Enable exactly the enterprise Registry MCP server")
if Settings(**enterprise).mode != "full":
    raise SystemExit("This deployment package enables full enterprise functionality")
print("Private production configuration: OK (no enterprise network requests performed)")
