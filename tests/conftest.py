import os
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import psycopg
import pytest

IMAGE = "apache/age:release_PG16_1.6.0"
# PostgreSQL without AGE, for the postgres store
PLAIN_IMAGE = os.environ.get("GOVERNED_ONTOLOGY_PLAIN_IMAGE", "postgres:17-alpine")
EXAMPLE = Path(__file__).resolve().parents[1] / "demos" / "shop"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _docker_ok() -> bool:
    return shutil.which("docker") is not None and subprocess.run(
        ["docker", "info"], capture_output=True).returncode == 0


def _container(image: str):
    if not _docker_ok():
        pytest.skip("Docker is not available")
    port = _free_port()
    name = f"go-test-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=test",
                    "-p", f"127.0.0.1:{port}:5432", image], check=True, capture_output=True)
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
            pytest.fail(f"{image} container did not start")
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


@pytest.fixture(scope="session")
def server():
    yield from _container(IMAGE)


@pytest.fixture(scope="session")
def plain_server():
    """PostgreSQL with no AGE installed."""
    yield from _container(PLAIN_IMAGE)


def _fresh(server: str, age: bool):
    name = f"t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
        c.execute(f"ALTER DATABASE {name} SET jit = off")  # compiling takes most of the time on a few rows
    dsn = server.rsplit("/", 1)[0] + f"/{name}"
    with psycopg.connect(dsn, autocommit=True) as c:
        if age:
            c.execute("CREATE EXTENSION IF NOT EXISTS age")
        c.execute((EXAMPLE / "source.sql").read_text(encoding="utf-8"))
    yield dsn
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@pytest.fixture
def plain_database(plain_server):
    """A fresh database on PostgreSQL without AGE, with the example shop schema."""
    yield from _fresh(plain_server, age=False)


@pytest.fixture
def database(server):
    """A fresh database with AGE and the example shop schema."""
    name = f"t_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
        c.execute(f"ALTER DATABASE {name} SET jit = off")  # compiling takes most of the time on a few rows
    dsn = server.rsplit("/", 1)[0] + f"/{name}"
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("CREATE EXTENSION IF NOT EXISTS age")
        c.execute((EXAMPLE / "source.sql").read_text(encoding="utf-8"))
    yield dsn
    # drop it again so a long run does not fill the container's disk
    with psycopg.connect(server, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


# The neo4j store. Community runs everywhere; Enterprise only when GOVERNED_ONTOLOGY_NEO4J_EE_IMAGE
# names an image and GOVERNED_ONTOLOGY_NEO4J_LICENSE says how its licence is accepted (yes or eval):
# whoever runs it accepts Neo4j's licence, so CI does not.
NEO4J_IMAGE = os.environ.get("GOVERNED_ONTOLOGY_NEO4J_IMAGE", "neo4j:5.26-community")
NEO4J_PASSWORD = "test-password-1"


def _neo4j(image: str, env: dict[str, str]):
    if not _docker_ok():
        pytest.skip("Docker is not available")
    neo4j = pytest.importorskip("neo4j")
    port = _free_port()
    name = f"go-test-{uuid.uuid4().hex[:8]}"
    args = ["docker", "run", "-d", "--rm", "--name", name, "-e", f"NEO4J_AUTH=neo4j/{NEO4J_PASSWORD}",
            "-p", f"127.0.0.1:{port}:7687"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    subprocess.run([*args, image], check=True, capture_output=True)
    uri = f"bolt://127.0.0.1:{port}"
    try:
        for _ in range(90):
            try:
                with neo4j.GraphDatabase.driver(uri, auth=("neo4j", NEO4J_PASSWORD)) as d:
                    d.verify_connectivity()
                break
            except Exception:
                time.sleep(1)
        else:
            pytest.fail(f"{image} container did not start")
        yield uri
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


@pytest.fixture(scope="session")
def neo4j_server():
    """Neo4j Community Edition: no roles or privileges."""
    yield from _neo4j(NEO4J_IMAGE, {})


@pytest.fixture(scope="session")
def neo4j_ee_server():
    image, licence = os.environ.get("GOVERNED_ONTOLOGY_NEO4J_EE_IMAGE"), os.environ.get("GOVERNED_ONTOLOGY_NEO4J_LICENSE")
    if not image or licence not in ("yes", "eval"):
        pytest.skip("set GOVERNED_ONTOLOGY_NEO4J_EE_IMAGE and GOVERNED_ONTOLOGY_NEO4J_LICENSE (yes or eval) "
                    "to run the Neo4j Enterprise tests; doing so accepts Neo4j's licence")
    yield from _neo4j(image, {"NEO4J_ACCEPT_LICENSE_AGREEMENT": licence})


# The memgraph store. Community runs everywhere; Enterprise only when GOVERNED_ONTOLOGY_MEMGRAPH_LICENSE and
# GOVERNED_ONTOLOGY_MEMGRAPH_ORGANIZATION hold a licence key and the organisation it was issued to:
# Memgraph's Enterprise terms bind whoever holds the key, so CI does not run it.
MEMGRAPH_IMAGE = os.environ.get("GOVERNED_ONTOLOGY_MEMGRAPH_IMAGE", "memgraph/memgraph:3.15.0")
MEMGRAPH_USER, MEMGRAPH_PASSWORD = "admin", "test-password-1"


def _memgraph(env: dict[str, str]):
    if not _docker_ok():
        pytest.skip("Docker is not available")
    neo4j = pytest.importorskip("neo4j")
    port = _free_port()
    name = f"go-test-{uuid.uuid4().hex[:8]}"
    args = ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1:{port}:7687"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    subprocess.run([*args, MEMGRAPH_IMAGE], check=True, capture_output=True)
    uri = f"bolt://127.0.0.1:{port}"
    try:
        for _ in range(90):
            try:
                with neo4j.GraphDatabase.driver(uri, auth=("", "")) as d:
                    d.verify_connectivity()
                    # the first user is a superuser; from then on Memgraph asks for a login
                    d.execute_query(f"CREATE USER {MEMGRAPH_USER} IDENTIFIED BY '{MEMGRAPH_PASSWORD}'")
                break
            except Exception:
                time.sleep(1)
        else:
            pytest.fail(f"{MEMGRAPH_IMAGE} container did not start")
        yield uri
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


@pytest.fixture(scope="session")
def memgraph_server():
    """Memgraph Community: users, but no privileges or impersonation."""
    yield from _memgraph({})


@pytest.fixture(scope="session")
def memgraph_ee_server():
    key, org = os.environ.get("GOVERNED_ONTOLOGY_MEMGRAPH_LICENSE"), os.environ.get("GOVERNED_ONTOLOGY_MEMGRAPH_ORGANIZATION")
    if not key or not org:
        pytest.skip("set GOVERNED_ONTOLOGY_MEMGRAPH_LICENSE and GOVERNED_ONTOLOGY_MEMGRAPH_ORGANIZATION to run the "
                    "Memgraph Enterprise tests under your own licence")
    yield from _memgraph({"MEMGRAPH_ENTERPRISE_LICENSE": key, "MEMGRAPH_ORGANIZATION_NAME": org})


# A MariaDB source. The graph stays in PostgreSQL; only --source points here.
MARIADB_IMAGE = os.environ.get("GOVERNED_ONTOLOGY_MARIADB_IMAGE", "mariadb:11.4")
MARIADB_ROOT = "test-root-1"


@pytest.fixture(scope="session")
def mariadb_server():
    """root DSN of a MariaDB container."""
    if not _docker_ok():
        pytest.skip("Docker is not available")
    pymysql = pytest.importorskip("pymysql")
    port = _free_port()
    name = f"go-test-{uuid.uuid4().hex[:8]}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-e", f"MARIADB_ROOT_PASSWORD={MARIADB_ROOT}",
                    "-p", f"127.0.0.1:{port}:3306", MARIADB_IMAGE], check=True, capture_output=True)
    try:
        for _ in range(90):
            try:
                pymysql.connect(host="127.0.0.1", port=port, user="root", password=MARIADB_ROOT,
                                connect_timeout=2).close()
                break
            except pymysql.Error:
                time.sleep(1)
        else:
            pytest.fail(f"{MARIADB_IMAGE} container did not start")
        yield f"mysql://root:{MARIADB_ROOT}@127.0.0.1:{port}"
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
