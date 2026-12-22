"""The blog under docs/blog renders into the Pages site next to the dashboard copy."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytest.importorskip("markdown_it")
_spec = importlib.util.spec_from_file_location("blog_build", ROOT / "docs" / "blog" / "build.py")
blog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(blog)


def test_every_post_renders_with_its_title_date_tables_and_code(tmp_path):
    written = blog.build(tmp_path)
    posts = sorted(ROOT.glob("docs/blog/*.md"))
    assert posts, "no posts"
    for post in posts:
        meta, _ = blog.read_post(post)
        page = (tmp_path / "blog" / post.stem / "index.html").read_text(encoding="utf-8")
        assert f"blog/{post.stem}/index.html" in written
        assert page.startswith("<!doctype html>") and '<meta charset="utf-8">' in page
        assert "<h1>" in page and f'<div class="date">{meta["date"]}</div>' in page
        assert "```" not in page  # fenced code became <pre>
        assert f'<a href="{post.stem}/">' in (tmp_path / "blog" / "index.html").read_text(encoding="utf-8")
    rls = (tmp_path / "blog" / "age-rls-leaks" / "index.html").read_text(encoding="utf-8")
    assert "<table>" in rls and "<pre><code" in rls


def test_a_post_without_front_matter_is_refused(tmp_path):
    (tmp_path / "bad.md").write_text("# no front matter\n", encoding="utf-8")
    with pytest.raises(ValueError, match="front matter"):
        blog.build(tmp_path / "site", posts_dir=tmp_path)


def test_comparison_pages_render_with_their_language_and_links_between_them(tmp_path):
    written = blog.build(tmp_path)
    pages = sorted(ROOT.glob("docs/comparison-*.md"))
    assert pages, "no comparison pages"
    for md in pages:
        page = (tmp_path / f"{md.stem}.html").read_text(encoding="utf-8")
        assert f"{md.stem}.html" in written
        assert page.startswith("<!doctype html>") and '<meta charset="utf-8">' in page
        lang = md.stem.partition(".")[2] or "en"  # comparison-auto-ontology.ko -> ko
        assert f'<html lang="{lang}">' in page
        assert "&lt;p" not in page and "&lt;img" not in page  # raw HTML would show as text
        assert "<h1>" in page and "<table>" in page
        assert "blob/main/docs/comparison-" not in page  # the language switch stays on the site
    post = (tmp_path / "blog" / "age-rls-leaks" / "index.html").read_text(encoding="utf-8")
    assert 'href="../../comparison-auto-ontology.html"' in post


def test_the_first_page_shows_the_demo_and_opens_with_the_readme(tmp_path):
    blog.build(tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "governed-ontology quickstart --dsn" in page and "claude mcp add" in page
    assert "<h2>What it prevents and saves</h2>" in page
    assert "<h2>Pick by goal</h2>" in page and "<table>" in page and '<h2 id="start">Quick start</h2>' in page
    assert "Connect AI agents to your PostgreSQL" in page and '<img src="img/demo.png"' in page and "{{" not in page
    assert "Status:" not in page and "&lt;p" not in page  # only the three sections
    assert 'href="demo/"' in page and 'href="demo/#loads"' in page and 'href="demo/#access"' in page and 'href="blog/"' in page
    assert page.count(blog.SITE) == 1 and f'content="{blog.SITE}img/demo.png"' in page  # links to the site stay on it
    assert "<video" not in page and page.count("<script>") == 1  # a still picture; the script only follows old links


def test_a_readme_without_the_first_steps_is_refused(tmp_path):
    (tmp_path / "README.md").write_text("# no sections\n", encoding="utf-8")
    with pytest.raises(ValueError, match="What it prevents"):
        blog.first_page(tmp_path / "README.md")


def test_the_demos_show_sample_loads_and_say_so_and_the_market_has_its_tour(tmp_path):
    data = tmp_path / "demo" / "data"
    for folder in (data, tmp_path / "demo" / "shop" / "data"):
        folder.mkdir(parents=True)
        (folder / "static.json").write_text('{"roles": ["sales", "support"]}', encoding="utf-8")
    blog.build(tmp_path)
    written = blog.build(tmp_path)
    told = json.loads((data / "static.json").read_text(encoding="utf-8"))
    assert told.pop("tour") == json.loads(blog.TOUR.read_text(encoding="utf-8"))
    assert told == {"roles": ["sales", "support"], "sample_loads": True}
    assert json.loads((tmp_path / "demo" / "shop" / "data" / "static.json").read_text(encoding="utf-8")) == told
    assert "demo/shop/data/loads-support.json" in written
    answers = [(data / f"loads-{role}.json").read_text(encoding="utf-8") for role in ("sales", "support")]
    assert answers[0] == answers[1] and "demo/data/loads-sales.json" in written
    graphs = json.loads(answers[0])["graphs"]
    assert {g["state"] for g in graphs} == {"fresh", "stale", "unknown"}
    assert {r["status"] for g in graphs for r in g["runs"]} == {"succeeded", "failed"}
    assert set(re.findall(r"\d+\.\d+\.\d+\.\d+", answers[0])) == {"192.0.2.12"}  # documentation addresses only


def test_the_sample_runs_of_the_demos_own_graph_follow_its_loads(tmp_path):
    data = tmp_path / "demo" / "data"
    data.mkdir(parents=True)
    at = [f"2026-0{m}-01T00:00:00+00:00" for m in (4, 3, 2, 1)]
    (data / "static.json").write_text('{"roles": ["sales"]}', encoding="utf-8")
    (data / "session.json").write_text('{"graph": "shopgraph"}', encoding="utf-8")
    (data / "load-changes-sales.json").write_text(json.dumps({"loads": [{"as_of": t} for t in at]}), encoding="utf-8")
    blog.build(tmp_path)
    graphs = json.loads((data / "loads-sales.json").read_text(encoding="utf-8"))["graphs"]
    assert [g["graph"] for g in graphs] == ["shopgraph", "partsgraph", "supplygraph", "trialgraph"]  # its own once, and first
    runs = graphs[0]["runs"]
    assert [r["as_of"] for r in runs if r["status"] == "succeeded"] == at and len(graphs[0]["failures"]) == 1
    failed = runs.index(graphs[0]["failures"][0])
    assert runs[failed - 1]["trigger"] == "manual" and runs[failed - 1]["started_at"] > runs[failed]["started_at"]
