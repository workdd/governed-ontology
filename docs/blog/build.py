"""Render the posts in docs/blog/*.md into a static site folder, next to the exported dashboard.

    uv run python docs/blog/build.py site

Writes site/blog/<slug>/index.html for each post and site/blog/index.html listing them, and adds a
Blog link to the navigation of site/index.html (the dashboard copy) when that file exists.
A post starts with front matter holding `title:` and `date:` (YYYY-MM-DD), then Markdown.

The comparison pages docs/comparison-*.md (no front matter) become site/<name>.html, with a link
to the Auto Ontology comparison in every page's header and in the dashboard's navigation.

The dashboard copy opens with the README's one-line introduction, "Quick start" and "Pick by goal" sections, so the site's
first screen and the README stay the same text. Its Loads section is drawn by the dashboard's own code from the made-up
runs of loads_sample.py, and says so: readers, whose view the copy shows, see no load runs.
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

from markdown_it import MarkdownIt

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # for loads_sample, also when a test loads this file by its path
import loads_sample  # noqa: E402

NAV_ANCHOR = '<a href="#query">Query</a>'
NAV_LINK = '<a href="blog/">Blog</a>'
COMPARE_LINK = '<a href="comparison-auto-ontology.html">vs Auto Ontology</a>'
SITE = "https://workdd.github.io/governed-ontology/"
START_LINK = '<a href="#start">Get started</a>'
OVERVIEW_ANCHOR = '<a href="#overview">Overview</a>'
START_SECTIONS = ("## Quick start", "## Pick by goal")
START = """<section id="start">
<style>
  #start pre {{ background: var(--panel); border: 1px solid var(--line); border-radius: 6px; padding: 12px 14px; }}
  #start h2:not(:first-of-type) {{ margin-top: 24px; }}
  main > section {{ scroll-margin-top: 64px; }}  /* a linked section's heading stays below the fixed bar */
</style>
{body}
</section>
"""
LOADS_NOTE = """<div class="card" id="ld-sample" style="margin-bottom:12px"><span class="tag warn">Sample data</span>
      These graphs, times and errors are made up, to show what the login that loads sees. No load of this demo is listed:
      the roles in View as only read, and readers see no load runs.</div>"""
# what the dashboard copy says or does that is not true of the sample; each must be in the page once
LOADS_EDITS = (
    ('<div id="ld-list"></div>', LOADS_NOTE + '\n    <div id="ld-list"></div>'),
    ("g.next_run && !STATIC ? ", "g.next_run ? "),  # a real copy hides the next run, which is soon past
    ("every answer here came from the database. ",
     "every answer here except Loads, which shows sample data, came from the database. "),
    # sections above fill in after the browser has jumped to #loads; stay there until the visitor moves
    ("\nstart();\n", """
if (location.hash === "#loads") {
  const keep = new ResizeObserver(() => $("loads").scrollIntoView());
  keep.observe(document.querySelector("main"));
  for (const e of ["wheel", "touchstart", "keydown", "pointerdown"]) addEventListener(e, () => keep.disconnect(), { once: true });
  setTimeout(() => keep.disconnect(), 5000);
}
start();
"""),
)
# links from one comparison page to another stay on the site
DOC_LINK = re.compile(r'href="https://github\.com/workdd/governed-ontology/blob/main/docs/(comparison-[\w.-]+)\.md"')

PAGE = """<!doctype html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{ --bg: #ffffff; --panel: #fbfbfa; --line: #e9e9e7; --text: #37352f; --muted: #787774; --link: #2563c9; }}
  body {{ margin: 0; font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
         color: var(--text); background: var(--bg); }}
  header {{ border-bottom: 1px solid var(--line); background: var(--panel); padding: 10px 24px; font-size: 14px; }}
  header a {{ color: var(--text); text-decoration: none; margin-right: 16px; }}
  header b {{ margin-right: 16px; }}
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
<header><b>governed-ontology</b><a href="{root}">Live demo</a><a href="{root}blog/">Blog</a>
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


def start_section(readme: Path = HERE.parents[1] / "README.md") -> str:
    """The README's first steps and its table of goals, as a section for the dashboard copy."""
    text = readme.read_text(encoding="utf-8")
    intro = re.search(r"^\*\*.+\n(?=\n## Quick start\n)", text, re.M)
    parts = [intro.group(0)] if intro else []
    for heading in START_SECTIONS:
        found = re.search(rf"^{re.escape(heading)}\n.*?(?=^## |^<p |^\*\*Status|\Z)", text, re.M | re.S)
        if not found:
            raise ValueError(f"{readme.name} has no {heading!r} section for the site's first screen")
        parts.append(found.group(0))
    body = render("\n".join(parts)).replace(f'href="{SITE}"', 'href="#scenarios"')  # already on the demo
    body = body.replace(f'href="{SITE}#', 'href="#')
    return START.format(body=body)


def add_loads_sample(site: Path) -> list[str]:
    """Write the sample runs as the Loads answer of every role the dashboard copy offers."""
    static = site / "data" / "static.json"
    roles = json.loads(static.read_text(encoding="utf-8"))["roles"] if static.exists() else []
    names = [f"data/loads-{role}.json" for role in roles] or ["data/loads.json"]
    (site / "data").mkdir(exist_ok=True)
    for name in names:
        (site / name).write_text(json.dumps(loads_sample.loads(), default=lambda t: t.isoformat()), encoding="utf-8")
    return names


def build(site: Path, posts_dir: Path = HERE, docs_dir: Path = HERE.parent) -> list[str]:
    """Write the blog and the comparison pages into SITE and return the files written, relative to SITE."""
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
    index = site / "index.html"
    if index.exists():
        page = index.read_text(encoding="utf-8")
        if NAV_LINK not in page:
            if NAV_ANCHOR not in page:
                raise ValueError("site/index.html has no Query link in its navigation to put the Blog link after")
            page = page.replace(NAV_ANCHOR, NAV_ANCHOR + "\n  " + NAV_LINK + "\n  " + COMPARE_LINK, 1)
            if OVERVIEW_ANCHOR not in page or "<main>" not in page:
                raise ValueError("site/index.html has no Overview link or <main> to put the first steps before")
            page = page.replace(OVERVIEW_ANCHOR, START_LINK + "\n  " + OVERVIEW_ANCHOR, 1)
            page = page.replace("<main>", "<main>\n" + start_section(), 1)
            for old, new in LOADS_EDITS:
                if page.count(old) != 1:
                    raise ValueError(f"site/index.html should have {old.strip()!r} once, to show the sample loads")
                page = page.replace(old, new)
            index.write_text(page, encoding="utf-8")
            written.append("index.html")
        written += add_loads_sample(site)
    return written


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: build.py SITE_DIR")
    for name in build(Path(sys.argv[1])):
        print(name)
