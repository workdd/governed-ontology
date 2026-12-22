"""Take the first page's picture of the demo, then open every page of the built site in a browser and check it.

    uv run python docs/blog/check_site.py site [SCREENSHOT_DIR]

Fails when a page reports an error or a warning in the console, a request fails, a link or picture on the site is
missing, an old link no longer leads to its screen, the tour does not run, or the site grows past MAX_MB. Needs the site
that build.py writes, with both demos in it, and Playwright with a Chromium (or GOVERNED_ONTOLOGY_BROWSER_WS).
"""

from __future__ import annotations

import os
import re
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin

from playwright.sync_api import sync_playwright

MAX_MB = 40  # what a visitor downloads is a few files of it; this catches an export that grew by accident
BASE = "/governed-ontology/"  # Pages serves the site under this path, so links that only work at / fail here too
PICTURES = "https://raw.githubusercontent.com/workdd/governed-ontology/main/"  # of the comparison pages
SCREENS = ("explore", "compare", "changes", "access", "versions", "loads", "query")
DRAWN = {"access": "() => accessMap.edges('.path').length", "loads": "() => loadMap.cy.nodes('.added, .changed').length"}
OLD_LINKS = {"#loads": "demo/#loads", "#time": "demo/#time", "?scenario=2": "demo/shop/?scenario=2",
             "?scenario=2#scenarios": "demo/shop/?scenario=2#scenarios", "#scenarios": "demo/shop/#scenarios"}


class Files(SimpleHTTPRequestHandler):
    def translate_path(self, path):
        return super().translate_path(path[len(BASE) - 1:] if path.startswith(BASE) else "/no-such-file")

    def log_message(self, *a):
        pass


def ready(page) -> None:
    page.wait_for_selector("body[data-ready]")
    page.wait_for_timeout(700)  # the layout and the timeline's bars settle
    if page.query_selector("#main .err"):
        raise AssertionError(f"{page.url}: {page.inner_text('#main .err')}")
    if {"null", "undefined"} & set(page.inner_text("#top").split()):
        raise AssertionError(f"{page.url}: the top bar says {page.inner_text('#top')!r}")


def main(site: Path, shots: Path | None) -> list[str]:
    problems: list[str] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Files, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_address[1]}{BASE}"
    with sync_playwright() as p:
        ws = os.environ.get("GOVERNED_ONTOLOGY_BROWSER_WS")
        browser = p.chromium.connect(ws) if ws else p.chromium.launch()

        def tab(width=1280, height=760, scale=1.0):
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=scale)
            page.set_default_timeout(20_000)
            page.on("console", lambda m: problems.append(f"{page.url}: {m.text}") if m.type in ("error", "warning") else None)
            page.on("pageerror", lambda e: problems.append(f"{page.url}: {e}"))
            page.on("requestfailed", lambda r: problems.append(f"{page.url}: {r.url} {r.failure}")
                    if "ERR_ABORTED" not in (r.failure or "") else None)
            own = (root, "data:", "blob:", PICTURES)
            page.on("request", lambda r: None if r.url.startswith(own) else problems.append(f"asks {r.url}"))
            return page

        def shoot(page, name, **kw):
            if shots:
                shots.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(shots / f"{name}.png"), **kw)

        (site / "img").mkdir(exist_ok=True)
        page = tab(1440, 860, scale=1.5)
        page.goto(f"{root}demo/#explore")
        ready(page)
        page.evaluate("() => { document.getElementById('tour-open').hidden = true; }")
        page.screenshot(path=str(site / "img" / "demo.png"))
        page.close()

        page = tab(1440, 900)
        page.goto(root)
        page.wait_for_timeout(300)
        shoot(page, "landing")
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        if page.evaluate("() => document.documentElement.scrollWidth > innerWidth"):
            problems.append("first page: scrolls sideways on a phone")
        shoot(page, "landing-phone")
        page.close()

        page = tab(1440, 900)  # a first visit: the tour, step by step
        page.goto(f"{root}demo/")
        ready(page)
        for step in range(1, 5):
            shoot(page, f"tour-{step}")
            if f"{step} of 4" not in page.inner_text("#tour") or not page.evaluate("() => window.explore.cy.nodes().length"):
                problems.append(f"tour: step {step} is not there or shows nothing")
            page.click("#tour-next")
            ready(page)
        if page.is_visible("#tour") or not page.is_visible("#tour-open button"):
            problems.append("tour: it does not close")
        for demo in ("demo/", "demo/shop/"):
            for screen in SCREENS:
                page.goto(f"{root}{demo}#{screen}")
                ready(page)
                if screen in DRAWN and not page.evaluate(DRAWN[screen]):
                    problems.append(f"{demo}#{screen}: nothing is drawn")
                if screen == "loads" and not (page.query_selector(".per") and page.query_selector(".failure")):
                    problems.append(f"{demo}#loads: no bars, or no failed run")
                shoot(page, f"{demo.strip('/').replace('/', '-')}-{screen}")
        page.close()

        for old, new in OLD_LINKS.items():
            page = tab()
            page.goto(root + old)
            page.wait_for_url(root + new + "**")
            ready(page)
            page.close()

        for file in sorted(site.rglob("*.html")):
            name = file.relative_to(site).as_posix().removesuffix("index.html")
            for link in re.findall(r'(?:href|src)="([^"]+)"', file.read_text(encoding="utf-8")):
                url = urldefrag(urljoin(root + name, link))[0].split("?")[0]
                if not url.startswith(root):
                    continue
                target = site / unquote(url[len(root):])
                if not (target / "index.html" if target.is_dir() else target).is_file():
                    problems.append(f"{name or 'first page'}: {link} leads nowhere")
            if not name.startswith("demo/"):
                page = tab()
                page.goto(root + name)
                page.close()
        browser.close()
    server.shutdown()
    size = sum(f.stat().st_size for f in site.rglob("*") if f.is_file()) / 1e6
    print(f"site: {size:.1f} MB")
    if size > MAX_MB:
        problems.append(f"the site is {size:.1f} MB, more than {MAX_MB}")
    return problems


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    found = main(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) == 3 else None)
    sys.exit("\n".join(found) if found else 0)
