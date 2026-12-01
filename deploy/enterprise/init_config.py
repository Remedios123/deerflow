"""Initialize a private deployment from upstream defaults plus a small overlay."""

from __future__ import annotations

import argparse
import json
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from cryptography.fernet import Fernet


def merge(base, overlay):
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = value
    return base


def initialize(
    source: Path, destination: Path, *, platform="windows", public_origin=None
):
    if platform not in {"windows", "linux"}:
        raise ValueError("Unsupported platform")
    if public_origin:
        origin = urlsplit(public_origin)
        if (
            origin.scheme not in {"https", "http"}
            or not origin.hostname
            or origin.username
            or origin.password
            or origin.path not in {"", "/"}
            or origin.query
            or origin.fragment
        ):
            raise ValueError("public-origin must be an HTTP(S) origin without a path")
        if platform == "linux" and (
            origin.scheme != "https" or origin.port not in {None, 443}
        ):
            raise ValueError("Linux ingress requires an HTTPS origin on port 443")
        if platform == "linux":
            if not re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", origin.hostname
            ):
                raise ValueError("Linux ingress requires a DNS hostname")
            public_origin = f"https://{origin.hostname}"
        else:
            public_origin = public_origin.rstrip("/")
    destination.mkdir(parents=True, exist_ok=True)
    destination.chmod(0o700)
    config_file = destination / "config.yaml"
    if config_file.exists():
        raise SystemExit(
            "config.yaml already exists; initialization never overwrites an existing deployment."
        )
    templates = source / "deploy" / "enterprise"
    base = yaml.safe_load((source / "config.example.yaml").read_text(encoding="utf8"))
    overlay = yaml.safe_load(
        (templates / "config.overlay.yaml").read_text(encoding="utf8")
    )
    # External search/fetch is routed through the authorized Registry. Keep the
    # upstream local file tools and sandbox capability gates.
    base["tools"] = [
        tool for tool in base.get("tools", []) if tool.get("group") != "web"
    ]
    merge(base, overlay)
    if platform == "linux":
        base["database"] = {"backend": "postgres", "postgres_url": "$DATABASE_URL"}
        base["sandbox"].update(
            {
                "use": "deerflow.community.aio_sandbox:AioSandboxProvider",
                "image": "$AIO_SANDBOX_IMAGE",
                "replicas": 4,
                "container_prefix": "deerflow-enterprise-sandbox",
            }
        )
    config_file.write_text(
        yaml.safe_dump(base, allow_unicode=True, sort_keys=False),
        encoding="utf8",
    )
    for name in ("enterprise.json", "extensions_config.json", "site.env"):
        target = destination / name
        if not target.exists():
            content = (templates / (name + ".example")).read_text(encoding="utf8")
            if name == "site.env":
                if platform == "linux":
                    content = content.replace(
                        "AUTH_TRUSTED_PROXIES=127.0.0.1", "AUTH_TRUSTED_PROXIES=nginx"
                    ).replace("deerflow-enterprise-test", "deerflow-enterprise")
                if public_origin:
                    content = content.replace(
                        "https://REPLACE_DEERFLOW_HOST", public_origin
                    )
            target.write_text(content, encoding="utf8", newline="\n")
            target.chmod(0o600)
    secrets_file = destination / "secrets.env"
    if not secrets_file.exists():
        values = {
            "AUTH_JWT_SECRET": secrets.token_urlsafe(48),
            "BETTER_AUTH_SECRET": secrets.token_urlsafe(48),
            "DEER_FLOW_INTERNAL_AUTH_TOKEN": secrets.token_urlsafe(48),
            "DEER_FLOW_CREDENTIALS_KEY": Fernet.generate_key().decode("ascii"),
        }
        if platform == "linux":
            password = secrets.token_urlsafe(36)
            values.update(
                {
                    "POSTGRES_USER": "deerflow",
                    "POSTGRES_DB": "deerflow",
                    "POSTGRES_PASSWORD": password,
                    "DATABASE_URL": f"postgresql://deerflow:{password}@postgres:5432/deerflow",
                }
            )
        secrets_file.write_text(
            "".join(f"{name}={value}\n" for name, value in values.items()),
            encoding="utf8",
        )
        secrets_file.chmod(0o600)
    # Parse the static JSON now, without contacting enterprise systems.
    json.loads((destination / "enterprise.json").read_text(encoding="utf8"))
    print(
        "Created private configuration. Fill site.env and enterprise.json before starting; secrets were generated locally."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--platform", choices=["windows", "linux"], default="windows")
    parser.add_argument("--public-origin")
    args = parser.parse_args()
    initialize(
        args.source.resolve(),
        args.destination.resolve(),
        platform=args.platform,
        public_origin=args.public_origin,
    )
