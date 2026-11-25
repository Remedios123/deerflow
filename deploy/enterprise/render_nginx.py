"""Render enterprise entry routing from the pinned upstream Nginx template."""

from __future__ import annotations

import argparse
import ipaddress
import re
from pathlib import Path


def render(
    source: Path,
    output: Path,
    *,
    local=False,
    bind_host="127.0.0.1",
    entry_port=2028,
    gateway_port=8102,
    frontend_port=3101,
    tls_host=None,
):
    text = source.read_text(encoding="utf8")
    anchor = "server_name _;"
    if text.count(anchor) != 1 or re.search(r"location\s*=\s*/\s*\{", text):
        raise ValueError(
            "The upstream Nginx server layout changed; review it before rendering."
        )
    text = text.replace(
        anchor,
        anchor
        + "\n\n        # Enterprise entry; authentication remains in the application.\n        location = / {\n            return 302 /login;\n        }",
    )
    if tls_host:
        if local or not re.fullmatch(
            r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", tls_host
        ):
            raise ValueError(
                "TLS host must be a DNS hostname and cannot use local rendering"
            )
        if text.count("listen 2026 default_server;") != 1:
            raise ValueError("The upstream TLS listener anchor changed")
        text = text.replace(
            "listen 2026 default_server;", "listen 2026 ssl default_server;"
        )
        text = text.replace(
            "listen [::]:2026 default_server;", "listen [::]:2026 ssl default_server;"
        )
        text = text.replace(
            anchor,
            f"server_name {tls_host};\n        port_in_redirect off;\n        ssl_certificate /etc/nginx/tls/fullchain.pem;\n        ssl_certificate_key /etc/nginx/tls/private/privkey.pem;\n        ssl_protocols TLSv1.2 TLSv1.3;",
        )
        text = text.replace(
            "proxy_set_header X-Forwarded-Proto $forwarded_proto;",
            "proxy_set_header X-Forwarded-Proto $scheme;",
        )
    if local:
        ipaddress.IPv4Address(bind_host)
        if any(
            not 1 <= number <= 65535
            for number in (entry_port, gateway_port, frontend_port)
        ):
            raise ValueError("Ports must be in 1..65535")
        text = text.replace("127.0.0.1:8001", f"127.0.0.1:{gateway_port}").replace(
            "127.0.0.1:3000", f"127.0.0.1:{frontend_port}"
        )
        text = text.replace(
            "listen 127.0.0.1:2026;", f"listen {bind_host}:{entry_port};"
        )
        text = re.sub(r"(?m)^\s*listen \[::1\]:2026;\r?\n", "", text)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--bind-host", default="127.0.0.1")
    parser.add_argument("--entry-port", type=int, default=2028)
    parser.add_argument("--gateway-port", type=int, default=8102)
    parser.add_argument("--frontend-port", type=int, default=3101)
    parser.add_argument("--tls-host")
    args = parser.parse_args()
    render(**vars(args))
