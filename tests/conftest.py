import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import psycopg
import pytest

IMAGE = "apache/age:release_PG16_1.6.0"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "shop"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _docker_ok() -> bool:
    return shutil.which("docker") is not None and subprocess.run(
        ["docker", "info"], capture_output=True).returncode == 0


@pytest.fixture(scope="session")
def server():
    if not _docker_ok():
        pytest.skip("Docker is not available")
    port = _free_port()
    name = f"governed-ontology-test-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=test",
                    "-p", f"127.0.0.1:{port}:5432", IMAGE], check=True, capture_output=True)
    dsn = f"postgresql://postgres:test@127.0.0.1:{port}/postgres"
    try:
        for _ in range(60):
            try:
                with psycopg.connect(dsn, connect_timeout=2) as c:
                    c.execute("SELECT 1")
                break
            except psycopg.OperationalError:
                time.sleep(1)
        else:
            pytest.fail("AGE container did not start")
        time.sleep(1)  # the image restarts once after init
        for _ in range(30):
            try:
                with psycopg.connect(dsn, connect_timeout=2) as c:
                    c.execute("SELECT 1")
                break
            except psycopg.OperationalError:
                time.sleep(1)
        yield dsn
    finally:
        # -v too: the image declares a data volume, which would otherwise stay behind after every run
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


@pytest.fixture
def database(server):
    """A fresh database with AGE and the example shop schema."""
    name = f"t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    dsn = server.rsplit("/", 1)[0] + f"/{name}"
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("CREATE EXTENSION IF NOT EXISTS age")
        c.execute((EXAMPLE / "source.sql").read_text())
    yield dsn
    # drop it again so a long run does not fill the container's disk
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
