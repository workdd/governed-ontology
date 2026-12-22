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


def test_the_dashboard_copy_gets_a_blog_link_once(tmp_path):
    dashboard = (ROOT / "src" / "governed_ontology" / "dashboard.html").read_text(encoding="utf-8")
    assert blog.NAV_ANCHOR in dashboard  # the link goes after this; a renamed nav item must fail here
    (tmp_path / "index.html").write_text(dashboard, encoding="utf-8")
    blog.build(tmp_path)
    blog.build(tmp_path)
    assert (tmp_path / "index.html").read_text(encoding="utf-8").count(blog.NAV_LINK) == 1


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


def test_the_dashboard_copy_gets_a_comparison_link_once(tmp_path):
    dashboard = (ROOT / "src" / "governed_ontology" / "dashboard.html").read_text(encoding="utf-8")
    (tmp_path / "index.html").write_text(dashboard, encoding="utf-8")
    blog.build(tmp_path)
    blog.build(tmp_path)
    assert (tmp_path / "index.html").read_text(encoding="utf-8").count(blog.COMPARE_LINK) == 1


def test_the_dashboard_copy_opens_with_the_readme_first_steps_once(tmp_path):
    dashboard = (ROOT / "src" / "governed_ontology" / "dashboard.html").read_text(encoding="utf-8")
    (tmp_path / "index.html").write_text(dashboard, encoding="utf-8")
    blog.build(tmp_path)
    blog.build(tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert page.count('<section id="start">') == 1 and page.count(blog.START_LINK) == 1
    start = page[page.index('<section id="start">'):page.index('<section id="overview">')]
    assert "governed-ontology quickstart --dsn" in start and "claude mcp add" in start
    assert "<h2>Pick by goal</h2>" in start and "<table>" in start
    assert "<strong>Connect AI agents" in start and 'href="#scenarios"' in start
    assert "Status" not in start and "&lt;p" not in start  # only the two sections


def test_a_readme_without_the_first_steps_is_refused(tmp_path):
    (tmp_path / "README.md").write_text("# no sections\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Quick start"):
        blog.start_section(tmp_path / "README.md")


def test_the_dashboard_copy_shows_sample_loads_and_says_so(tmp_path):
    dashboard = (ROOT / "src" / "governed_ontology" / "dashboard.html").read_text(encoding="utf-8")
    (tmp_path / "index.html").write_text(dashboard, encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "static.json").write_text('{"roles": ["sales", "support"]}', encoding="utf-8")
    blog.build(tmp_path)
    written = blog.build(tmp_path)
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    loads = page[page.index('<section id="loads">'):page.index('<section id="scenarios">')]
    assert loads.count("Sample data") == 1
    assert "except Loads, which shows sample data" in page
    assert 'href="#loads">example with sample data' in page  # the README's link stays on the page
    answers = [(tmp_path / "data" / f"loads-{role}.json").read_text(encoding="utf-8") for role in ("sales", "support")]
    assert answers[0] == answers[1] and "data/loads-sales.json" in written
    graphs = json.loads(answers[0])["graphs"]
    assert {g["state"] for g in graphs} == {"fresh", "stale", "unknown"}
    assert {r["status"] for g in graphs for r in g["runs"]} == {"succeeded", "failed"}
    assert set(re.findall(r"\d+\.\d+\.\d+\.\d+", answers[0])) == {"192.0.2.12"}  # documentation addresses only
