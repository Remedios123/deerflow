"""Build a Windows runtime bundle locally; no target-side builds or installs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import zipfile
from pathlib import Path


def copy_tree(source: Path, destination: Path):
    # The frontend build must use pnpm node-linker=hoisted. A target machine
    # without junction privileges cannot unpack an isolated .pnpm tree safely.
    for current, directories, files in os.walk(source, followlinks=False):
        for name in directories + files:
            item = Path(current) / name
            if item.is_symlink() or item.is_junction():
                raise SystemExit(f"Nonportable link remains in bundle source: {item}")
    shutil.copytree(
        source,
        destination,
        ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", ".git", "cache"
        ),
    )


def build(
    source: Path,
    runtime_venv: Path,
    python_home: Path,
    node: Path,
    nginx_zip: Path,
    destination: Path,
):
    if os.name != "nt" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise SystemExit("Build the Windows x64 bundle on Windows x64.")
    if destination.exists():
        raise SystemExit("Destination already exists; choose a new release directory.")
    for file in (
        source / "backend/extensions/sources/deerflow-extension-enterprise/deerflow_enterprise"
    ).glob("*.py"):
        installed = runtime_venv / "Lib/site-packages/deerflow_enterprise" / file.name
        if not installed.is_file() or installed.read_bytes() != file.read_bytes():
            raise SystemExit(
                "Installed enterprise package is stale; upgrade/sync it before building a runtime bundle."
            )
    destination.mkdir(parents=True)
    try:
        copy_tree(python_home, destination / "runtime" / "python")
        site = destination / "runtime" / "python" / "Lib" / "site-packages"
        site.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            runtime_venv / "Lib" / "site-packages",
            site,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        for file in site.glob("*.pth"):
            text = file.read_text(encoding="utf8")
            if (
                str(source).replace("\\", "/").lower()
                in text.replace("\\", "/").lower()
            ):
                file.unlink()
        for package, origin in (
            ("deerflow", source / "backend/packages/harness/deerflow"),
            (
                "deerflow_extension_api",
                source / "backend/packages/extension-api/deerflow_extension_api",
            ),
        ):
            target = site / package
            if target.exists():
                raise SystemExit(
                    f"Expected editable workspace package, found a physical package: {package}"
                )
            copy_tree(origin, target)
        backend = destination / "source" / "backend"
        copy_tree(source / "backend" / "app", backend / "app")
        copy_tree(source / "backend" / "migrations", backend / "migrations") if (
            source / "backend" / "migrations"
        ).exists() else None
        shutil.copy2(
            source / "config.example.yaml",
            destination / "source" / "config.example.yaml",
        )
        shutil.copy2(source / "LICENSE", destination / "source" / "LICENSE")
        copy_tree(source / "skills", destination / "source" / "skills")
        copy_tree(
            source / "deploy" / "enterprise",
            destination / "source" / "deploy" / "enterprise",
        )
        copy_tree(
            source / "deploy" / "enterprise" / "windows",
            destination / "deploy" / "enterprise" / "windows",
        )
        nginx_templates = destination / "source" / "docker" / "nginx"
        nginx_templates.mkdir(parents=True)
        shutil.copy2(
            source / "docker/nginx/nginx.local.conf",
            nginx_templates / "nginx.local.conf",
        )
        copy_tree(source / "frontend/.next/standalone", destination / "frontend")
        copy_tree(
            source / "frontend/.next/static", destination / "frontend/.next/static"
        )
        copy_tree(source / "frontend/public", destination / "frontend/public")
        node_dir = destination / "runtime" / "node"
        node_dir.mkdir()
        shutil.copy2(node, node_dir / "node.exe")
        if (node.parent / "LICENSE").is_file():
            shutil.copy2(node.parent / "LICENSE", node_dir / "LICENSE")
        else:
            raise SystemExit(
                "The Node runtime must be accompanied by its upstream LICENSE file."
            )
        nginx_dir = destination / "runtime" / "nginx"
        nginx_dir.mkdir()
        with zipfile.ZipFile(nginx_zip) as archive:
            for item in archive.infolist():
                parts = Path(item.filename).parts
                if item.is_dir() or len(parts) < 2:
                    continue
                target = (nginx_dir / Path(*parts[1:])).resolve()
                if not target.is_relative_to(nginx_dir.resolve()):
                    raise SystemExit(
                        "Nginx archive contains a path outside its directory."
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(item))
        python = destination / "runtime/python/python.exe"
        cache = destination / "runtime/tiktoken-cache"
        cache.mkdir()
        env = {**os.environ, "TIKTOKEN_CACHE_DIR": str(cache)}
        subprocess.run(
            [
                str(python),
                "-c",
                "import tiktoken; tiktoken.get_encoding('cl100k_base'); tiktoken.get_encoding('o200k_base')",
            ],
            check=True,
            env=env,
        )
        subprocess.run(
            [
                str(python),
                "-c",
                "import deerflow, deerflow_enterprise, psycopg, uvicorn, cryptography; from importlib.metadata import version; print(version('deerflow-extension-enterprise'))",
            ],
            check=True,
        )
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=source, text=True
        ).strip()
        manifest = {
            "upstream_base": commit,
            "enterprise_changes": "working branch; see source delivery",
            "platform": "windows-x64",
            "python": subprocess.check_output(
                [str(python), "--version"], text=True
            ).strip(),
            "node": subprocess.check_output(
                [str(node), "--version"], text=True
            ).strip(),
            "nginx_archive_sha256": hashlib.sha256(nginx_zip.read_bytes()).hexdigest(),
            "files": {},
        }
        for file in sorted(destination.rglob("*")):
            if file.is_file():
                manifest["files"][file.relative_to(destination).as_posix()] = (
                    hashlib.file_digest(file.open("rb"), "sha256").hexdigest()
                )
        (destination / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8"
        )
        print(
            f"Runtime directory ready: {destination}. No employee tokens or deployment secrets included."
        )
    except BaseException:
        print(
            f"Build failed; incomplete directory retained for inspection: {destination}"
        )
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in (
        "source",
        "runtime-venv",
        "python-home",
        "node",
        "nginx-zip",
        "destination",
    ):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    build(
        *(
            getattr(args, name.replace("-", "_")).resolve()
            for name in (
                "source",
                "runtime-venv",
                "python-home",
                "node",
                "nginx-zip",
                "destination",
            )
        )
    )
