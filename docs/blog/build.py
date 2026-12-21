"""Render the posts in docs/blog/*.md into a static site folder, next to the exported dashboard.

    uv run python docs/blog/build.py site

Writes site/blog/<slug>/index.html for each post and site/blog/index.html listing them, and adds a
Blog link to the navigation of site/index.html (the dashboard copy) when that file exists.
A post starts with front matter holding `title:` and `date:` (YYYY-MM-DD), then Markdown.
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

from markdown_it import MarkdownIt

HERE = Path(__file__).resolve().parent
NAV_ANCHOR = '<a href="#query">Query</a>'
NAV_LINK = '<a href="blog/">Blog</a>'

PAGE = """<!doctype html>
<html lang="en">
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
</style>
</head>
<body>
<header><b>governed-ontology</b><a href="{root}">Live demo</a><a href="{root}blog/">Blog</a><a href="https://github.com/workdd/governed-ontology">GitHub</a></header>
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


def build(site: Path, posts_dir: Path = HERE) -> list[str]:
    """Write the blog into SITE and return the files written, relative to SITE."""
    written = []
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
        out.write_text(PAGE.format(title=html.escape(meta["title"]), root="../../", body=body_html), encoding="utf-8")
        written.append(f"blog/{path.stem}/index.html")
        posts.append((meta["date"], meta["title"], path.stem))
    items = "\n".join(
        f'<li><a href="{slug}/">{html.escape(title)}</a> <span class="date">{html.escape(date)}</span></li>'
        for date, title, slug in sorted(posts, reverse=True)
    )
    (site / "blog").mkdir(parents=True, exist_ok=True)
    (site / "blog" / "index.html").write_text(
        PAGE.format(title="governed-ontology blog", root="../", body=f"<h1>Blog</h1>\n<ul>\n{items}\n</ul>"),
        encoding="utf-8",
    )
    written.append("blog/index.html")
    index = site / "index.html"
    if index.exists():
        page = index.read_text(encoding="utf-8")
        if NAV_LINK not in page:
            if NAV_ANCHOR not in page:
                raise ValueError("site/index.html has no Query link in its navigation to put the Blog link after")
            index.write_text(page.replace(NAV_ANCHOR, NAV_ANCHOR + "\n  " + NAV_LINK, 1), encoding="utf-8")
            written.append("index.html")
    return written


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: build.py SITE_DIR")
    for name in build(Path(sys.argv[1])):
        print(name)
