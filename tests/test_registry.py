"""The entry in the official MCP Registry (server.json), which cannot be edited once a release published it."""
import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest
import yaml

import governed_ontology

ROOT = Path(__file__).resolve().parents[1]
SERVER = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
PYPI, OCI = SERVER["packages"]
IMAGE = "ghcr.io/workdd/governed-ontology"


def test_server_json_is_valid_for_the_schema_it_names():
    # a copy of the file at its $id, so that the test needs no network
    schema = json.loads((ROOT / "tests/server.schema.json").read_text(encoding="utf-8"))
    assert SERVER["$schema"] == schema["$id"]
    jsonschema.validate(SERVER, schema)
    assert len(SERVER["description"]) <= 100


def test_every_package_names_this_version():
    pyproject = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)[1]
    assert pyproject == governed_ontology.__version__ == SERVER["version"] == PYPI["version"]
    assert (PYPI["registryType"], PYPI["identifier"]) == ("pypi", "governed-ontology")
    assert (OCI["registryType"], OCI["identifier"]) == ("oci", f"{IMAGE}:{pyproject}")
    assert "version" not in OCI  # the registry refuses an oci package that has one


def test_the_registry_can_prove_both_packages_are_ours():
    assert f"<!-- mcp-name: {SERVER['name']} -->" in (ROOT / "README.md").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert f'LABEL io.modelcontextprotocol.server.name="{SERVER["name"]}"' in dockerfile


def test_both_packages_take_the_same_input():
    assert OCI["packageArguments"] == PYPI["packageArguments"]
    (pypi,), (oci,) = PYPI["environmentVariables"], OCI["environmentVariables"]
    assert pypi["name"] == oci["name"] == "ONTOLOGY_DSN" and pypi["isSecret"] and oci["isSecret"]
    assert "host.docker.internal" in oci["description"]


def release_jobs():
    workflow = ROOT / ".github/workflows/release.yml"
    if not workflow.exists():
        pytest.skip("the sdist has no workflows")
    return yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]


def test_the_release_lists_the_image_after_it_is_pushed():
    jobs = release_jobs()
    assert set(jobs["mcp-registry"]["needs"]) == {"publish", "image"}
    assert any("--platform linux/amd64,linux/arm64" in s.get("run", "") for s in jobs["image"]["steps"])


@pytest.mark.skipif(os.name == "nt" or not shutil.which("jq"), reason="runs the release's shell step, which needs jq")
def test_the_release_sets_the_version_of_every_package(tmp_path):
    step = next(s for s in release_jobs()["mcp-registry"]["steps"] if s.get("name") == "Version from the tag")
    shutil.copy(ROOT / "server.json", tmp_path)
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, check=True, env={**os.environ, "GITHUB_REF_NAME": "v98.7.6"})
    expected = json.dumps(SERVER).replace(governed_ontology.__version__, "98.7.6")
    assert json.loads((tmp_path / "server.json").read_text(encoding="utf-8")) == json.loads(expected)


def docker_command(image: str, graph: str) -> list[str]:
    """What a client makes of the oci package; VS Code adds `run -i --rm` and an `-e NAME` per variable by itself."""
    def words(arguments):
        for a in arguments:
            yield from [a["name"]] if a["type"] == "named" else []
            yield a.get("value", graph)
    return ["run", "-i", "--rm", *words(OCI["runtimeArguments"]),
            *(w for v in OCI["environmentVariables"] for w in ("-e", v["name"])), image, *words(OCI["packageArguments"])]


@pytest.mark.skipif(not os.environ.get("GOVERNED_ONTOLOGY_IMAGE"), reason="GOVERNED_ONTOLOGY_IMAGE names no built image")
def test_the_image_lists_its_tools_over_stdio():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    image = os.environ["GOVERNED_ONTOLOGY_IMAGE"]
    labels = subprocess.run(["docker", "inspect", "-f", "{{json .Config.Labels}}", image], check=True, capture_output=True)
    assert json.loads(labels.stdout)["io.modelcontextprotocol.server.name"] == SERVER["name"]
    # port 9: nothing listens, and the server lists its tools without a database too
    params = StdioServerParameters(command="docker", args=docker_command(image, "shopgraph"),
                                   env={**os.environ, "ONTOLOGY_DSN": "postgresql://u:p@host.docker.internal:9/postgres"})

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return {t.name for t in (await session.list_tools()).tools}

    tools = asyncio.run(run())
    assert {"query", "labels", "whoami"} <= tools
