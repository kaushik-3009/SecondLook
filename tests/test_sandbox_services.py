"""Test services: containers on a private internal network, reachable by name, with no route out."""
import subprocess

import pytest

from secondlook import repo_config as rc
from secondlook.sandbox import Sandbox

docker = Sandbox("docker")
needs_docker = pytest.mark.skipif(not docker.available() or subprocess.run(
    ["docker", "image", "inspect", "python:3.12-slim"], capture_output=True).returncode != 0,
    reason="docker with python:3.12-slim not available")


def test_services_config_parsing():
    cfg = rc.parse("""
sandbox:
  env: {DATABASE_URL: "postgres://postgres:t@db:5432/postgres"}
  services:
    - name: db
      image: postgres:16
      env: {POSTGRES_PASSWORD: t}
      ready: pg_isready -U postgres
    - name: Bad Name
      image: x
""")
    [svc] = cfg.sandbox.services
    assert (svc.name, svc.image, svc.env, svc.ready) == ("db", "postgres:16", {"POSTGRES_PASSWORD": "t"}, "pg_isready -U postgres")
    assert cfg.sandbox.env["DATABASE_URL"].startswith("postgres://")
    assert any("services[1]" in e for e in cfg.errors)


@needs_docker
def test_test_reaches_service_but_not_internet(tmp_path):
    (tmp_path / "r").mkdir()
    svc = rc.ServiceSpec(name="api", image="python:3.12-slim", command="python -m http.server 8000",
                         ready='python -c "import urllib.request; urllib.request.urlopen(\'http://localhost:8000\')"')
    code = ("import os, socket, urllib.request\n"
            "print('svc', urllib.request.urlopen(os.environ['API_URL'], timeout=5).status)\n"
            "try:\n    socket.create_connection(('1.1.1.1', 443), 3); print('internet REACHABLE')\n"
            "except OSError:\n    print('internet blocked')\n")
    res = docker.run(str(tmp_path / "r"), "python", "python probe.py", {"probe.py": code},
                     services=[svc], env={"API_URL": "http://api:8000"}, timeout=60)
    assert res.error is None, res.output
    assert "svc 200" in res.output and "internet blocked" in res.output
    leftover = subprocess.run(["docker", "ps", "-aq", "--filter", "name=sl-svc-"], capture_output=True, text=True).stdout
    assert leftover.strip() == ""
