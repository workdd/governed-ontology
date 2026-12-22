"""Build the project's site: a first page, the demos' extra data, the posts in docs/blog/*.md and the comparisons.

    uv run governed-ontology dashboard --graph marketgraph --scenarios market-scenarios.json --export site/demo
    uv run governed-ontology dashboard --graph shopgraph --scenarios demo-scenarios.json --export site/demo/shop
    uv run python docs/blog/build.py site
    uv run python docs/blog/check_site.py site    # takes the first page's picture of the demo, and checks the site

Writes site/index.html from landing.html and the README's one-line introduction and START_SECTIONS
sections, so the site and the README stay the same text; site/blog/<slug>/index.html for each post and
site/blog/index.html listing them; and site/<name>.html for the comparison pages docs/comparison-*.md (no front matter).
A post starts with front matter holding `title:` and `date:` (YYYY-MM-DD), then Markdown.

The demos show the Loads screen with the made-up runs of loads_sample.py, and say so: readers, whose view a demo shows,
see no load runs. The market in site/demo also gets its tour. Links from before the demos had pages of their own lead to
them.
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # for loads_sample, also when a test loads this file by its path
import loads_sample  # noqa: E402

SITE = "https://workdd.github.io/governed-ontology/"
START_SECTIONS = ("## What it prevents and saves", "## Quick start", "## Pick by goal")
TOUR = HERE.parents[1] / "demos" / "market" / "tour.json"
# links from one comparison page to another stay on the site
DOC_LINK = re.compile(r'href="https://github\.com/workdd/governed-ontology/blob/main/docs/(comparison-[\w.-]+)\.md"')

PAGE = """<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{ --bg: #ffffff; --panel: #f5f7f5; --line: #dfe3e0; --text: #24292b; --muted: #5f6866; --link: #1f6f78; }}
  body {{ margin: 0; font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
         color: var(--text); background: var(--bg); }}
  header {{ border-bottom: 1px solid var(--line); background: var(--panel); padding: 10px 24px; font-size: 14px; }}
  header a {{ color: var(--text); text-decoration: none; margin-right: 16px; }}
  main {{ max-width: 760px; margin: 0 auto; padding: 24px 24px 64px; }}
  a {{ color: var(--link); }}
  h1 {{ font-size: 30px; line-height: 1.25; margin: 16px 0 4px; }}
  h2 {{ font-size: 22px; margin-top: 36px; }}
  .date {{ color: var(--muted); font-size: 14px; margin-bottom: 24px; }}
  code {{ font: 13.5px/1.5 SFMono-Regular, Menlo, Consolas, monospace; background: var(--panel);
         border: 1px solid var(--line); border-radius: 4px; padding: 0 4px; }}
  pre {{ background: var(--panel); border: 1px solid var(--line); border-radius: 6px; padding: 12px 14px; overflow-x: auto; }}
  pre code {{ border: 0; padding: 0; background: none; }}
  table {{ border-collapse: collapse; margin: 16px 0; font-size: 14px; display: block; overflow-x: auto; }}
  th, td {{ border: 1px solid var(--line); padding: 6px 10px; text-align: left; vertical-align: top; }}
  th {{ background: var(--panel); }}
  li {{ margin: 4px 0; }}
  img {{ max-width: 100%; height: auto; }}
</style>
</head>
<body>
<header><a href="{root}"><b>governed-ontology</b></a><a href="{root}demo/">Live demo</a><a href="{root}blog/">Blog</a>
<a href="{root}comparison-auto-ontology.html">vs Auto Ontology</a><a href="https://github.com/workdd/governed-ontology">GitHub</a></header>
<main>
{body}
</main>
</body>
</html>
"""


def read_post(path: Path) -> tuple[dict[str, str], str]:
    """Front matter and Markdown body of one post."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise ValueError(f"{path.name}: a post starts with front matter (---)")
    head, _, body = text[4:].partition("\n---\n")
    meta = {}
    for line in head.splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip().strip('"')
    for key in ("title", "date"):
        if not meta.get(key):
            raise ValueError(f"{path.name}: front matter needs {key}:")
    return meta, body


def render(md: str) -> str:
    return MarkdownIt("commonmark", {"html": False}).enable("table").render(md)


def build_docs(site: Path, docs_dir: Path = HERE.parent) -> list[str]:
    """Write each docs/comparison-*.md into SITE as <name>.html and return the files written."""
    written = []
    for path in sorted(docs_dir.glob("comparison-*.md")):
        text = path.read_text(encoding="utf-8")
        title = re.search(r"^# (.+)$", text, re.M)
        if not title:
            raise ValueError(f"{path.name}: a page starts with a # title")
        body_html = DOC_LINK.sub(r'href="\1.html"', render(text))
        lang = next((code for code in ("ko", "zh-CN") if path.stem.endswith(f".{code}")), "en")
        site.mkdir(parents=True, exist_ok=True)
        (site / f"{path.stem}.html").write_text(
            PAGE.format(title=html.escape(title.group(1)), root="", body=body_html, lang=lang), encoding="utf-8"
        )
        written.append(f"{path.stem}.html")
    return written


def first_page(readme: Path = HERE.parents[1] / "README.md") -> str:
    """What the project does, a picture of the demo, then the README's first steps and its table of goals."""
    text = readme.read_text(encoding="utf-8")
    parts = []
    for heading in START_SECTIONS:
        found = re.search(rf"^{re.escape(heading)}\n.*?(?=^## |^<p |^\*\*Status|^\*\*\[Live demo|\Z)", text, re.M | re.S)
        if not found:
            raise ValueError(f"{readme.name} has no {heading!r} section for the site's first page")
        parts.append(found.group(0))
    intro = re.search(r"^\*\*.+\n(?=\n## What it prevents and saves\n)", text, re.M)
    impact, start, goals = (render(p).replace(f'href="{SITE}', 'href="') for p in parts)
    values = {"intro": render(intro.group(0)) if intro else "", "site": SITE, "impact": impact, "goals": goals,
              "start": start.replace("<h2>", '<h2 id="start">', 1)}
    page = (HERE / "landing.html").read_text(encoding="utf-8")
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], page)


def add_tour(demo: Path) -> None:
    """Give the demo its tour, whose steps are views of the market's graph."""
    static = demo / "data" / "static.json"
    known = json.loads(static.read_text(encoding="utf-8"))
    static.write_text(json.dumps(known | {"tour": json.loads(TOUR.read_text(encoding="utf-8"))}), encoding="utf-8")


def add_loads_sample(demo: Path) -> list[str]:
    """Write the sample runs as the Loads answer of every role the demo offers, and have the demo say so."""
    static = demo / "data" / "static.json"
    known = json.loads(static.read_text(encoding="utf-8"))
    names = [f"data/loads-{role}.json" for role in known["roles"]] or ["data/loads.json"]
    own: list[Any] = [None, []]  # the demo's graph, and the instants of every load its roles see
    if (demo / "data" / "session.json").exists():
        own[0] = json.loads((demo / "data" / "session.json").read_text(encoding="utf-8"))["graph"]
        own[1] = sorted({l["as_of"] for f in (demo / "data").glob("load-changes*.json")
                         for l in json.loads(f.read_text(encoding="utf-8"))["loads"]})
    for name in names:
        (demo / name).write_text(json.dumps(loads_sample.loads(*own), default=lambda t: t.isoformat()), encoding="utf-8")
    static.write_text(json.dumps(known | {"sample_loads": True}), encoding="utf-8")
    return names


def build(site: Path, posts_dir: Path = HERE, docs_dir: Path = HERE.parent) -> list[str]:
    """Write every page into SITE and return the files written, relative to SITE."""
    written = build_docs(site, docs_dir)
    posts = []
    for path in sorted(posts_dir.glob("*.md")):
        meta, body = read_post(path)
        body_html = render(body)
        # the post's own "# title" heading is the page title; the date goes right under it
        h1_end = body_html.find("</h1>")
        date = f'<div class="date">{html.escape(meta["date"])}</div>'
        body_html = body_html[: h1_end + 5] + date + body_html[h1_end + 5 :] if h1_end >= 0 else date + body_html
        out = site / "blog" / path.stem / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(PAGE.format(title=html.escape(meta["title"]), root="../../", body=body_html, lang="en"), encoding="utf-8")
        written.append(f"blog/{path.stem}/index.html")
        posts.append((meta["date"], meta["title"], path.stem))
    items = "\n".join(
        f'<li><a href="{slug}/">{html.escape(title)}</a> <span class="date">{html.escape(date)}</span></li>'
        for date, title, slug in sorted(posts, reverse=True)
    )
    (site / "blog").mkdir(parents=True, exist_ok=True)
    (site / "blog" / "index.html").write_text(
        PAGE.format(title="governed-ontology blog", root="../", body=f"<h1>Blog</h1>\n<ul>\n{items}\n</ul>", lang="en"),
        encoding="utf-8",
    )
    written.append("blog/index.html")
    (site / "index.html").write_text(first_page(), encoding="utf-8")
    written.append("index.html")
    for demo in ("demo", "demo/shop"):
        if (site / demo / "data" / "static.json").exists():
            written += [f"{demo}/{name}" for name in add_loads_sample(site / demo)]
    if (site / "demo" / "data" / "static.json").exists():
        add_tour(site / "demo")
    return written


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: build.py SITE_DIR")
    for name in build(Path(sys.argv[1])):
        print(name)
