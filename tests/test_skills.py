"""The agent skills under skills/ name only commands and options the CLI has, and MCP tools it serves."""

import re
from pathlib import Path

import click
import yaml

from governed_ontology.cli import main

SKILLS = sorted((Path(__file__).resolve().parents[1] / "skills").glob("*/SKILL.md"))


def _front(text: str) -> dict:
    assert text.startswith("---\n")
    return yaml.safe_load(text.split("---\n", 2)[1])


def _command(words: list[str]) -> click.Command | None:
    cmd: click.Command = main
    for w in words:
        if not isinstance(cmd, click.Group) or w not in cmd.commands:
            break
        cmd = cmd.commands[w]
    return None if cmd is main else cmd


def test_skills_exist_with_front_matter():
    assert {p.parent.name for p in SKILLS} == {"governed-ontology-build", "governed-ontology-query",
                                             "governed-ontology-describe"}
    for p in SKILLS:
        front = _front(p.read_text(encoding="utf-8"))
        assert front["name"] == p.parent.name and len(front["description"]) > 50


def test_skills_name_real_commands_and_options():
    for p in SKILLS:
        for line in re.findall(r"`governed-ontology ([a-z][^`]*)`", p.read_text(encoding="utf-8")):
            words = line.split()
            cmd = _command([w for w in words if not w.startswith("-")][:2])
            assert cmd is not None, f"{p.parent.name}: no command in {line!r}"
            known = {o for prm in cmd.params for o in getattr(prm, "opts", [])}
            for opt in re.findall(r"(--[a-z][a-z-]*)", line):
                assert opt in known, f"{p.parent.name}: {opt} is not an option of {cmd.name}"


def test_describe_skill_names_the_mcp_tools():
    from governed_ontology import mcp_server
    src = Path(mcp_server.__file__).read_text(encoding="utf-8")
    text = next(p for p in SKILLS if p.parent.name == "governed-ontology-describe").read_text(encoding="utf-8")
    for tool in ("missing_descriptions", "propose_descriptions", "query", "sql"):
        assert f"`{tool}`" in text and f"def {tool}(" in src


def test_query_skill_names_the_mcp_tools():
    from governed_ontology import mcp_server
    src = Path(mcp_server.__file__).read_text(encoding="utf-8")
    text = next(p for p in SKILLS if p.parent.name == "governed-ontology-query").read_text(encoding="utf-8")
    for tool in ("whoami", "labels", "query", "versions", "spec", "diff", "propose", "definitions", "metric"):
        assert f"`{tool}`" in text and f"def {tool}(" in src
