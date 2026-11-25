"""Exercise Windows process ownership with two real private Nginx masters."""

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Windows Nginx process ownership test")
def test_stop_refuses_another_instances_pid_file(tmp_path):
    nginx = os.environ.get("DEER_FLOW_TEST_NGINX_EXE")
    shell = shutil.which("powershell.exe")
    if not nginx or not shell:
        pytest.skip(
            "Set DEER_FLOW_TEST_NGINX_EXE to an official Windows Nginx executable"
        )
    scripts = tmp_path / "deploy/enterprise/windows"
    scripts.mkdir(parents=True)
    for name in ("Common.ps1", "Stop.ps1"):
        shutil.copy2(Path(__file__).parents[1] / "windows" / name, scripts / name)
    executable = tmp_path / "runtime/nginx/nginx.exe"
    executable.parent.mkdir(parents=True)
    shutil.copy2(nginx, executable)
    children = []
    try:
        for name in ("nginx", "other-nginx"):
            prefix = tmp_path / "run" / name
            (prefix / "logs").mkdir(parents=True)
            (prefix / "conf").mkdir()
            (prefix / "temp").mkdir()
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            (prefix / "conf/nginx.conf").write_text(
                f"pid logs/nginx.pid; error_log logs/error.log; events {{}} http {{ server {{ listen 127.0.0.1:{port}; return 200; }} }}",
                encoding="utf8",
            )
            process = subprocess.Popen(
                [
                    str(executable),
                    "-p",
                    prefix.as_posix() + "/",
                    "-c",
                    "conf/nginx.conf",
                    "-g",
                    "daemon off;",
                ],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            children.append((process, prefix))
            deadline = time.monotonic() + 10
            while not (prefix / "logs/nginx.pid").exists():
                assert process.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.02)
        first, prefix = children[0]
        other, _ = children[1]
        started = subprocess.check_output(
            [
                shell,
                "-NoProfile",
                "-Command",
                f"(Get-Process -Id {first.pid}).StartTime.ToUniversalTime().ToString('o')",
            ],
            text=True,
        ).strip()
        (tmp_path / "run/processes.json").write_text(
            json.dumps([{"pid": first.pid, "started": started, "name": "nginx"}]),
            encoding="utf8",
        )
        (prefix / "logs/nginx.pid").write_text(str(other.pid), encoding="ascii")
        result = subprocess.run(
            [shell, "-NoProfile", "-File", str(scripts / "Stop.ps1")],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode != 0, result.stdout + result.stderr
        assert first.poll() is None and other.poll() is None
        assert (tmp_path / "run/processes.json").exists()
    finally:
        for process, prefix in children:
            if process.poll() is None:
                (prefix / "logs/nginx.pid").write_text(
                    str(process.pid), encoding="ascii"
                )
                subprocess.run(
                    [
                        str(executable),
                        "-p",
                        prefix.as_posix() + "/",
                        "-c",
                        "conf/nginx.conf",
                        "-s",
                        "quit",
                    ],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=5)
