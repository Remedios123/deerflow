"""Build only the changed backend, reusing the published upstream runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit


def prepare(source: Path, output: Path, *, index_url=None):
    index = urlsplit(
        index_url or os.environ.get("UV_INDEX_URL", "https://pypi.org/simple")
    )
    if (
        index.scheme != "https"
        or not index.hostname
        or index.username is not None
        or index.password is not None
        or index.query
        or index.fragment
    ):
        raise ValueError(
            "Build indexes must use a public HTTPS URL without credentials or query parameters"
        )
    output.mkdir(parents=True, exist_ok=True)
    images = json.loads(
        (source / "deploy/enterprise/linux/upstream-images.json").read_text("utf8")
    )
    backend = f"""# Generated; upstream Dockerfiles remain unchanged.
ARG UPSTREAM_BACKEND_IMAGE={images["backend"]["image"].split(":sha-")[0]}@{images["backend"]["digest"]}
FROM ${{UPSTREAM_BACKEND_IMAGE}}
ARG UV_INDEX_URL=https://pypi.org/simple
ARG ENTERPRISE_REVISION=unknown
LABEL org.opencontainers.image.source="https://github.com/Remedios123/deerflow" \\
      org.opencontainers.image.revision="${{ENTERPRISE_REVISION}}"
COPY backend /app/backend
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \\
    cd backend && uv sync --locked --no-dev --group extensions --extra postgres --extra redis
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache
RUN backend/.venv/bin/python -c "import tiktoken; tiktoken.get_encoding('cl100k_base'); tiktoken.get_encoding('o200k_base'); import deerflow_enterprise"
"""
    (output / "backend.Dockerfile").write_text(backend, encoding="utf8", newline="\n")
    hashes = {
        name: hashlib.sha256((source / name).read_bytes()).hexdigest()
        for name in (
            "backend/Dockerfile",
            "frontend/Dockerfile",
            "backend/uv.lock",
            "frontend/pnpm-lock.yaml",
        )
    }
    (output / "inputs.sha256.json").write_text(
        json.dumps(hashes, indent=2) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    prepare(**vars(parser.parse_args()))
