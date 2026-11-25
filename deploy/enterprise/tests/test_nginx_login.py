"""Verify the generated enterprise entry with real Nginx HTTP behavior."""

import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest


@pytest.mark.skipif(
    os.name != "nt", reason="Uses the official Windows Nginx test binary"
)
def test_enterprise_root_goes_to_login_and_api_still_proxies(tmp_path):
    nginx = os.environ.get("DEER_FLOW_TEST_NGINX_EXE")
    if not nginx:
        pytest.skip("Set DEER_FLOW_TEST_NGINX_EXE")
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    root = Path(__file__).parents[3]
    for directory in ("logs", "temp", "conf"):
        (tmp_path / directory).mkdir()
    config = tmp_path / "conf/nginx.conf"
    source = root / "docker/nginx/nginx.local.conf"
    original = source.read_bytes()
    try:
        subprocess.run(
            [
                sys.executable,
                str(root / "deploy/enterprise/render_nginx.py"),
                "--source",
                str(source),
                "--output",
                str(config),
                "--local",
                "--entry-port",
                str(port),
                "--gateway-port",
                str(server.server_port),
                "--frontend-port",
                str(server.server_port),
            ],
            check=True,
        )
        process = subprocess.Popen(
            [
                nginx,
                "-p",
                tmp_path.as_posix() + "/",
                "-c",
                "conf/nginx.conf",
                "-g",
                "daemon off;",
            ],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            deadline = time.monotonic() + 10
            with httpx.Client(trust_env=False, follow_redirects=False) as client:
                while True:
                    assert process.poll() is None
                    try:
                        response = client.get(
                            f"http://127.0.0.1:{port}/", headers={"Host": "localhost"}
                        )
                        break
                    except httpx.ConnectError:
                        assert time.monotonic() < deadline
                        time.sleep(0.02)
                assert response.status_code == 302
                assert response.headers["location"].endswith("/login")
                assert not hits
                assert (
                    client.get(
                        f"http://127.0.0.1:{port}/health/ready",
                        headers={"Host": "localhost"},
                    ).status_code
                    == 200
                )
                assert hits == ["/health/ready"]
        finally:
            subprocess.run(
                [
                    nginx,
                    "-p",
                    tmp_path.as_posix() + "/",
                    "-c",
                    "conf/nginx.conf",
                    "-s",
                    "quit",
                ],
                check=False,
                capture_output=True,
            )
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
    assert source.read_bytes() == original
