"""Render the built site in Chromium and fail on JS errors or broken key views.

    python scripts/site_smoke.py site screenshots/
    python scripts/site_smoke.py https://allenneuraldynamics.github.io/aind-dynamic-foraging-bfm-atlas/ shots/

Serves <site> on a local port (or uses a deployed URL), opens the main views, saves a screenshot of each, and checks
that a report's result-block "Provenance" button opens the drawer, that markdown TeX math
renders, and that nothing scrolls sideways at phone width.
"""
import functools
import http.server
import json
import re
import sys
import threading
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

OPTIONAL_VIEWS = ("timeline", "workflow", "leaderboard")   # visited when the nav shows them


def check_export(page, button, what, path, failures, sha):
    """Export SVG downloads a self-contained drawing stamped with the studies commit."""
    try:
        with page.expect_download(timeout=10000) as dl:
            page.locator(button).first.click()
        dl.value.save_as(str(path))
        svg = path.read_text()
        if not svg.startswith("<svg") or "var(--" in svg or f"studies {(sha or '')[:8]}" not in svg:
            failures.append(f"{what} export: not a self-contained SVG with the studies stamp")
    except Exception as e:
        failures.append(f"{what} export: no download ({type(e).__name__})")


# Markdown math, one paragraph per case; check_math says what each must render to
MATH_MD = "\n\n".join([
    r"inline $\alpha_t^+ = \beta_{t}*x$ here",              # _ and * stay TeX, not emphasis
    r"asymmetric ($\alpha^+/\alpha^-$), as in study 01",    # closing $ before a bracket
    r"costs $5 and $10, or $5-$10",                         # prices are prose
    r"code `$x_t$` and escaped \$y$.",                      # neither is math
    "$$\n\\sum_i x_i \\{a\\}\n$$",                          # display block, escaped braces
    r"a line with $$E = mc^2$$ in it",                      # display math inside a paragraph
    r"broken $\frac{$ shows an error",
    r"*value $a*b$* and __$x_1$__",                         # emphasis around math, a delimiter inside
])


def check_math(page, failures):
    """renderMarkdown turns $...$ and $$...$$ into KaTeX and leaves prose dollars alone."""
    got = page.evaluate("""md => {
      const d = window.Atlas.renderMarkdown(md, "math.md");
      const ps = [...d.children];
      return { inline: ps.map((p) => p.querySelectorAll(".katex:not(.katex-display .katex)").length),
               display: d.querySelectorAll(".katex-display").length, em: ps.map((p) => p.querySelectorAll("em, strong").length),
               emMath: d.querySelectorAll("em > .tex, strong > .tex").length,
               mathml: d.querySelectorAll("annotation").length, errors: d.querySelectorAll(".katex-error").length,
               text: ps.map((p) => p.textContent) };
    }""", MATH_MD)
    want_inline = [1, 1, 0, 0, 0, 0, 0, 2]
    if got["inline"] != want_inline or got["display"] != 2:
        failures.append(f"math: inline per paragraph {got['inline']} (want {want_inline}), display {got['display']} (want 2)")
    if got["em"] != [0] * 7 + [2] or got["emMath"] != 2:
        failures.append(f"math: emphasis per paragraph {got['em']} (want 0 but 2 in the last), "
                        f"{got['emMath']} formulas inside it (want 2)")
    if got["mathml"] < 4:
        failures.append("math: KaTeX's MathML is missing (sanitized away?)")
    if got["errors"] != 1:
        failures.append(f"math: {got['errors']} KaTeX error spans (want 1, for the broken expression)")
    if "$5 and $10, or $5-$10" not in got["text"][2] or "$x_t$" not in got["text"][3] or "$y$." not in got["text"][3]:
        failures.append(f"math: prose dollars changed: {got['text'][2:4]}")


def main(site: str, out: str) -> int:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    httpd = None
    if site.startswith(("http://", "https://")):
        base = site if site.endswith("/") else site + "/"
        with urllib.request.urlopen(base + "data/catalog.json") as r:
            cat = json.loads(r.read())
    else:
        root = Path(site).resolve()
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_port}/"
        cat = json.loads((root / "data" / "catalog.json").read_text())
    # prefer a report with click-a-number links, so that path is exercised too
    pairs = [(s, r) for s in cat["studies"] for r in s["reports"] if r["result_blocks"]]
    study, report = next(((s, r) for s, r in pairs
                          if any(b.get("number_links") for b in r["result_blocks"])), pairs[0])
    group = next(iter(cat["wandb_groups"]))
    # a lineage permalink for a block some producer declares (so most hops are filled), else any block
    declared = {o["path"] for s in cat["studies"] for a in s["artifacts"] for o in (a["meta"] or {}).get("outputs", [])}
    lin = next(((s, r, b["name"]) for s, r in pairs for b in r["result_blocks"] if f'{r["path"]}#{b["name"]}' in declared),
               (study, report, report["result_blocks"][0]["name"]))
    views = {"landing": "#/", "studies": "#/studies", "study": f"#/study/{study['id']}",
             "report": f"#/report/{study['id']}/{report['id']}", "checks": "#/checks",
             "group": f"#/group/{group}", "history": f"#/history/{study['id']}/{report['id']}",
             "lineage": f"#/lineage/{lin[0]['id']}/{lin[1]['id']}/{lin[2]}"}
    # Navigation to optional views is shown only once a module registers them; visit those.

    errors, failures = [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(base + "#/studies")
        page.wait_for_function("window.Atlas && window.Atlas.S && window.Atlas.S.cat", timeout=20000)
        check_math(page, failures)
        # the banner links the four repositories and opens the deploy workflow for a rebuild
        for width in (1280, 820, 390, 320):          # whichever row the header wraps it onto, the menu stays on screen
            page.set_viewport_size({"width": width, "height": 900})
            page.click("#repos summary")
            menu = page.locator(".repos-menu").bounding_box()
            vw = page.evaluate("document.documentElement.clientWidth")
            if not menu or menu["x"] < 0 or menu["x"] + menu["width"] > vw:
                failures.append(f"banner: at {width} px the GitHub menu is not on screen ({menu})")
            page.click("#repos summary")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.click("#repos summary")
        page.locator("#study-map .node[data-id]:not(.issue)").first.dispatch_event("click")    # stops propagation
        if page.evaluate("document.getElementById('repos').open"):
            failures.append("banner: a click on a study leaves the GitHub menu open")
        page.locator("#study-map .node[data-id]:not(.issue)").first.dispatch_event("click")    # undo the selection
        page.click("#repos summary")
        page.focus(".repos-menu a")
        page.keyboard.press("Escape")
        if page.evaluate("!document.activeElement.matches('#repos summary') || document.getElementById('repos').open"):
            failures.append("banner: Escape in the GitHub menu does not close it and return focus to its button")
        repos = page.locator(".top .repos a").evaluate_all("as => as.map(a => a.href.split('/').pop())")
        if repos != [f"aind-dynamic-foraging-bfm-{r}" for r in ("atlas", "studies", "dispatcher", "wrapper")]:
            failures.append(f"banner: repository links are {repos}")
        if not (page.get_attribute("#rebuild", "href") or "").endswith("/actions/workflows/pages.yml"):
            failures.append("banner: Rebuild does not open the deploy workflow")
        # the day/night switch flips the whole page's palette and survives a reload
        bg = lambda: page.evaluate("getComputedStyle(document.body).backgroundColor")
        before, first = bg(), page.evaluate("document.documentElement.dataset.theme || ''")
        page.click("#theme")
        chosen = page.evaluate("document.documentElement.dataset.theme")
        if chosen not in ("light", "dark") or chosen == first or bg() == before:
            failures.append(f"banner: the theme switch did not change the page ({first!r} -> {chosen!r})")
        page.reload()
        page.wait_for_function("window.Atlas && window.Atlas.S && window.Atlas.S.cat", timeout=20000)
        if page.evaluate("document.documentElement.dataset.theme") != chosen:
            failures.append("banner: the theme choice did not survive a reload")
        page.click("#theme")                       # back to where it started, for the screenshots
        for view in OPTIONAL_VIEWS:
            if page.locator(f'.top nav a[data-view="{view}"]').is_visible():
                views[view] = f"#/{view}"
        for name, hash_ in views.items():
            page.goto(base + hash_)
            # the view has rendered once #main shows a heading (it says "Loading catalog…" before)
            try:
                page.wait_for_selector("#main h1", timeout=20000)
            except Exception:
                failures.append(f"{name}: no heading rendered")
            page.wait_for_timeout(300)
            for bad in ("Not found", "Could not load the catalog", "Rendering failed"):
                if page.locator("h1", has_text=bad).count():
                    failures.append(f"{name}: rendered '{bad}'")
            page.screenshot(path=str(out / f"{name}.png"))
        # study map: one node per study, a layer toggles its edges, selecting a study opens its card in the drawer
        # home: the SfN abstract, its claims linked to studies (each link resolves), a hover card per link with the
        # claim's poster panel, which opens the poster view with that panel highlighted
        page.goto(base + "#/")
        page.wait_for_selector(".home-abstract", timeout=20000)
        links = page.locator(".home-abstract .abs-link")
        if links.count() < 7:
            failures.append(f"home: only {links.count()} linked phrases in the abstract")
        else:
            links.first.focus()
            if page.locator(".home-abstract .tip:not([hidden]) a").count() < 1:
                failures.append("home: focusing a linked phrase shows no card with its sources")
            panel = page.locator(".home-abstract .tip:not([hidden]) .tip-poster")
            if not panel.count():
                failures.append("home: a linked phrase's card shows no poster panel")
            else:
                panel.click()
                page.wait_for_timeout(500)
                if not page.locator(".poster-stage .poster-hl").count():
                    failures.append("home: the poster panel opens no highlighted poster view")
                page.goto(base + "#/")
                page.wait_for_selector(".home-abstract", timeout=20000)
        if page.locator(".home-explore a").count() < 5:
            failures.append("home: the links to the rest of the atlas are missing")
        if not page.locator('.top nav a[href="#/"]', has_text="Home").is_visible():
            failures.append("home: no Home link in the navigation")
        # search: a word from a report's title finds that report, and Enter opens the full results page
        title = report["title"]
        word = max(re.findall(r"[A-Za-z]{5,}", title) or ["study"], key=len)
        page.fill("#search", word)
        page.wait_for_timeout(500)
        if not page.locator("#search-results .search-hit").count():
            failures.append(f"search: '{word}' (from {report['id']}'s title) found nothing")
        page.press("#search", "Enter")
        page.wait_for_timeout(500)
        if not page.evaluate("location.hash.startsWith('#/search/')") or not page.locator(".search-page li").count():
            failures.append("search: Enter did not open the full results page")
        # claims check: Checks counts reports per study; a checked report's page lists every run
        checked = next(((s, r) for s in cat["studies"] for r in s["reports"]
                        if (r.get("claims_check") or {}).get("runs")), None)
        if any(r.get("claims_check") for s in cat["studies"] for r in s["reports"]):
            page.goto(base + "#/health")              # the page's old address still opens it
            page.wait_for_timeout(300)
            if not page.locator(".cc-table").count():
                failures.append("checks: #/health no longer opens the Checks page")
            page.goto(base + "#/checks")
            page.wait_for_timeout(500)
            rows = page.locator(".cc-table tbody tr").count()
            if rows != sum(1 for s in cat["studies"] if s["reports"]):
                failures.append(f"claims check: Checks table has {rows} rows, not one per study with reports")
        if checked:
            page.goto(base + f"#/report/{checked[0]['id']}/{checked[1]['id']}")
            page.wait_for_selector(".cc-chip", timeout=10000)
            page.click(".cc-chip")
            page.wait_for_timeout(300)
            runs = page.locator("#claims-history .cc-run").count()
            if not page.evaluate("document.getElementById('claims-history').open") or runs != len(checked[1]["claims_check"]["runs"]):
                failures.append(f"claims check: the chip did not open a history of every run ({runs} shown)")
        page.goto(base + "#/studies")
        page.wait_for_selector("#study-map .node", timeout=20000)
        if page.locator("#study-map .node[data-id]").count() != len(cat["studies"]):
            failures.append("study map: not one node per study (an issue a study cites is not a node)")
        # a node's label is its whole name after the number; it draws one ring per model after the first
        for s in cat["studies"]:
            node = page.locator(f'#study-map .node[data-id="{s["id"]}"]')
            shown = " ".join(node.locator(".lbl").evaluate_all("els => els.map((e) => e.textContent)"))
            if shown != s["id"][3:].replace("-", " "):
                failures.append(f"study map: {s['id']} is labelled '{shown}'")
            own = s["cover"].get("tags")
            models = (own or {}).get("model") or ([s["model"]] if s.get("model") else [])
            if node.locator(".ring").count() != max(0, len(models) - 1):
                failures.append(f"study map: {s['id']} draws {node.locator('.ring').count()} rings for models {models}")
        pressed = page.locator(".layer").evaluate_all("bs => bs.filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.dataset.kind)")
        if pressed != ["motivation"]:
            failures.append(f"study map: by default only the motivation links should be drawn, not {pressed}")
        # hovering a study lights only links whose layer is on: a switched-off layer stays hidden
        page.locator("#study-map .node[data-id]:not(.issue)").first.dispatch_event("pointerenter")
        if page.locator("#study-map .edge.off.lit").count() or page.evaluate(
                "[...document.querySelectorAll('#study-map .edge.off')].some(e => getComputedStyle(e).display !== 'none')"):
            failures.append("study map: hovering a study shows links of a layer that is switched off")
        page.locator("#study-map .node[data-id]:not(.issue)").first.dispatch_event("pointerleave")
        up = page.locator('.layer[data-kind="upstream"]')
        before = up.get_attribute("aria-pressed")
        up.click()
        if up.get_attribute("aria-pressed") == before:
            failures.append("study map: the upstream layer did not toggle")
        up.click()
        page.locator("#study-map .node[data-id]:not(.issue)").first.click()
        if page.locator("#drawer").is_hidden() or not page.locator("#drawer", has_text="Motivated by").count():
            failures.append("study map: selecting a study did not open its card in the drawer")
        elif page.evaluate("[...document.querySelectorAll('#drawer-body .rels .k')][0]?.textContent || ''").find("Reports") != 0:
            failures.append("study map: the study card does not list its reports first")
        page.screenshot(path=str(out / "map.png"))
        check_export(page, "#map-export", "study map", out / "map.svg", failures, sha=cat["_meta"]["studies_git_sha"])
        page.locator("#map-clear").click()
        if not page.locator("#drawer").is_hidden():
            failures.append("study map: clearing the selection did not close the study card")
        # a dragged study keeps part of the move once the forces settle (Drag hold), not springing back
        node = page.locator("#study-map .node[data-id]:not(.issue) .body").nth(1)
        page.wait_for_timeout(2500)
        node.scroll_into_view_if_needed()          # mouse events land only inside the viewport
        box, frame = node.bounding_box(), page.locator("#study-map").bounding_box()
        x0, y0 = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        dx = 120 if x0 < frame["x"] + frame["width"] / 2 else -120          # toward the middle, away from the edge
        page.mouse.move(x0, y0)
        page.mouse.down()
        page.mouse.move(x0 + dx / 2, y0, steps=5)
        page.mouse.move(x0 + dx, y0, steps=5)
        page.mouse.up()
        page.wait_for_timeout(3500)
        box = node.bounding_box()
        kept = (box["x"] + box["width"] / 2 - x0) / dx
        if kept < 0.3:
            failures.append(f"study map: a dragged study kept only {kept:.0%} of the move")
        # islands cycle through the tag facets and off; a tag chip fades the studies it does not match
        btn = page.locator("#map-islands")
        labels = []
        for _ in range(len(cat.get("tags") or {"model": 0}) + 1):
            btn.click()
            labels.append(btn.inner_text())
        if not any(t.endswith("off") for t in labels):
            failures.append(f"study map: islands never turned off ({labels})")
        chip = page.locator(".tag-chip").first
        if chip.count():
            facet, value = chip.get_attribute("data-f"), chip.get_attribute("data-v")
            def carries(s):        # as the map does: study tags plus its reports', nested tags count for their parent,
                own = s["cover"].get("tags")   # and an untagged study falls back to the model in its name
                tags = ((own or {}).get(facet) or ([s["model"]] if own is None and facet == "model" and s.get("model") else [])) + [
                    t for r in s["reports"] for t in ((r.get("tags") or {}).get(facet) or [])]
                return any(t == value or t.startswith(value + "/") for t in tags)
            chip.click()
            page.wait_for_timeout(300)
            want = sum(not carries(s) for s in cat["studies"])
            got = page.locator("#study-map .node.dim:not(.issue)").count()
            if got != want:
                failures.append(f"study map: filtering on {facet}={value} faded {got} studies, expected {want}")
            reset = page.locator("#map-reset")
            reset.click()
            page.wait_for_timeout(300)
            if page.locator("#study-map .node.dim").count() or chip.get_attribute("aria-pressed") != "false" \
                    or not reset.is_disabled():
                failures.append("study map: Reset did not clear the tag filters")
        # the Workflow page: one box per framework object, a selection fills the panel with its
        # definition, the porting prompts render with copy buttons, and the map exports
        fw = cat.get("framework") or {}
        if fw.get("available"):
            page.goto(base + "#/workflow")
            page.wait_for_selector("#fw-map .fw-node", timeout=20000)
            if page.locator("#fw-map .fw-node").count() != len(fw["objects"]):
                failures.append("framework: not one box per framework object")
            first = fw["objects"][0]
            page.locator(f'#fw-map .fw-node[data-id="{first["id"]}"]').click()
            if (first.get("definition") or "")[:40] not in page.locator("#fw-panel").inner_text():
                failures.append("framework: selecting an object did not show its definition")
            page.wait_for_selector("#porting pre .copy", timeout=20000)
            if page.locator("#porting pre .copy").count() < 7:
                failures.append("framework: fewer than seven porting prompts with a copy button")
            if "{{" in page.locator("#porting").inner_text():
                failures.append("framework: a porting prompt kept an unfilled {{placeholder}}")
            # pinned prompts when the dispatcher commit is recorded, and a warning when it is not
            pinned = bool(cat["_meta"].get("dispatcher_git_sha"))
            if pinned == bool(page.locator("#porting-unpinned").count()) or \
                    (pinned and "/blob/main/" in page.locator("#porting").inner_text()):
                failures.append("framework: the porting prompts' dispatcher links are not pinned, or not flagged as unpinned")
            if fw.get("skills") and page.locator("#fw-skills .skill-card").count() != len(fw["skills"]):
                failures.append("framework: not one card per skill")
            # each dispatcher diagram the build shipped (stack, report review) renders inside its own frame
            shipped = (fw.get("sources") or {}).get("dispatcher") or {}
            for key, sel, name in (("diagram", "iframe.stack:not(.review)", "stack"),
                                   ("review_diagram", "iframe.review", "review")):
                if not shipped.get(key):
                    continue
                frame = page.locator(sel)
                frame.scroll_into_view_if_needed()
                try:
                    frame.content_frame.locator("svg").first.wait_for(timeout=20000)
                    frame.screenshot(path=str(out / f"framework-{name}.png"))
                except Exception as exc:          # noqa: BLE001 - any failure to render is the finding
                    failures.append(f"framework: the {name} diagram did not render ({type(exc).__name__})")
            page.screenshot(path=str(out / "framework.png"), full_page=True)
            check_export(page, "#fw-export", "framework map", out / "framework.svg", failures, sha=cat["_meta"]["studies_git_sha"])
        # the leaderboard: one marker per point; hover shows its card, a click opens the result block
        lb = cat.get("leaderboard") or {}
        if lb.get("available"):
            page.goto(base + "#/leaderboard")
            page.wait_for_selector("#leaderboard .lb-mean", timeout=20000)
            if page.locator("#leaderboard .lb-mean").count() != sum(len(s["points"]) for s in lb["series"]):
                failures.append("leaderboard: not one marker per point")
            page.locator("#leaderboard .lb-mean").first.hover()
            if not page.locator(".tip:visible a[href*='?block-']").count():
                failures.append("leaderboard: hovering a marker shows no link to its result block")
            check_export(page, "#lb-export", "leaderboard", out / "leaderboard.svg", failures, sha=cat["_meta"]["studies_git_sha"])
            page.screenshot(path=str(out / "leaderboard.png"), full_page=True)
            page.mouse.move(1, 1)
            page.locator("#leaderboard .lb-mean").first.click()
            page.wait_for_timeout(500)
            block = page.evaluate("location.hash").split("?block-")[-1]
            if not page.locator(f'.result-block[id="block-{block}"]').count():
                failures.append(f"leaderboard: a click did not open its result block ({page.evaluate('location.hash')})")
        # the boards with ignored trials: one marker per point, and the tab of the board shown is the current one
        for board in [b for b in cat.get("leaderboard_ignore") or [] if b.get("available")]:
            page.goto(base + f"#/leaderboard/{board['id']}")
            page.wait_for_selector("#leaderboard .lb-mean", timeout=20000)
            if page.locator("#leaderboard .lb-mean").count() != sum(len(s["points"]) for s in board["series"]):
                failures.append(f"leaderboard {board['id']}: not one marker per point")
            if page.locator(".lb-tabs a[aria-current='page']").inner_text().strip() != board["title"]:
                failures.append(f"leaderboard {board['id']}: its tab is not the current one")
            page.screenshot(path=str(out / f"leaderboard-{board['id']}.png"), full_page=True)
        # the study page's local graph: the study in the middle, its neighbours on either side
        # a study's links to itself (an in-study correction) draw nothing, so pick one with another study
        cross = [d for d in cat["dependencies"] if d["from"] != d["to"]]
        linked = sorted({d["from"] for d in cross} | {d["to"] for d in cross})
        sid = next((s["id"] for s in cat["studies"] if s["id"] in linked), None)
        if sid:
            page.goto(base + f"#/study/{sid}")
            page.wait_for_selector("#local-map .node", timeout=20000)
            if page.locator("#local-map .node.focused").count() != 1 or page.locator("#local-map .edge").count() < 1:
                failures.append("local graph: the study or its links are missing")
            page.screenshot(path=str(out / "local.png"))
            check_export(page, "#local-export", "local graph", out / "local.svg", failures, sha=cat["_meta"]["studies_git_sha"])
        # every study's local graph holds each node whole, rings and full label included
        for other in linked:
            if other not in {s["id"] for s in cat["studies"]}:
                continue
            page.goto(base + f"#/study/{other}")
            page.wait_for_selector("#local-map .node", timeout=20000)
            out_of = page.evaluate("""() => { const svg = document.getElementById("local-map").getBoundingClientRect();
                return [...document.querySelectorAll("#local-map .node")].filter((n) => { const b = n.getBoundingClientRect();
                  return b.top < svg.top - 1 || b.bottom > svg.bottom + 1; }).map((n) => n.dataset.id); }""")
            if out_of:
                failures.append(f"local graph of {other}: {', '.join(out_of)} drawn outside the graph")
        page.goto(base + views["lineage"])
        page.wait_for_selector(".lineage .slot", timeout=20000)
        if page.locator(".lineage .slot").count() < 8:
            failures.append("lineage: fewer than eight hops rendered")
        # a step opens to its details and the address bar names it; .../<block>/<step> opens it
        step = page.locator('#lineage-full .slot[data-hop="analysis"]')
        step.locator(".slot-head").click()
        if step.locator(".slot-head").get_attribute("aria-expanded") != "true" or step.locator(".slot-detail").is_hidden():
            failures.append("lineage: a step did not open")
        if not page.evaluate("location.hash.endsWith('/analysis')"):
            failures.append("lineage: opening a step did not update the permalink")
        page.goto(base + views["lineage"] + "/data")
        page.wait_for_selector(".lineage .slot", timeout=20000)
        if page.locator('#lineage-full .slot[data-hop="data"] .slot-head').get_attribute("aria-expanded") != "true":
            failures.append("lineage: the step permalink did not open its step")
        page.locator("#lineage-full .lin-all").click()
        page.screenshot(path=str(out / "lineage-open.png"), full_page=True)
        check_export(page, ".lin-export", "lineage", out / "lineage.svg", failures, sha=cat["_meta"]["studies_git_sha"])
        page.goto(base + views["report"])
        page.wait_for_selector(".result-block button", timeout=20000)
        page.locator(".result-block button").first.click()
        page.wait_for_timeout(300)
        if page.locator("#drawer").is_hidden():
            failures.append("drawer did not open")
        elif not page.evaluate("document.activeElement && document.activeElement.id === 'drawer'"):
            failures.append("opening the drawer did not move focus into it")
        if not page.locator("#drawer .lineage .slot").count():
            failures.append("drawer: no lineage")
        page.screenshot(path=str(out / "drawer.png"))
        page.keyboard.press("Escape")
        if not page.evaluate("document.activeElement && document.activeElement.matches('.result-block button')"):
            failures.append("closing the drawer did not return focus to its button")
        page.keyboard.press("Escape")
        # A catalog match may sit in inline code or a link, which the page leaves undecorated, so
        # look for a report that actually renders a number link; if the catalog has matches but
        # no report renders one, decoration is broken.
        linked = [(s, r) for s, r in pairs if any(b.get("number_links") for b in r["result_blocks"])]
        rendered = False
        for s, r in linked[:15]:
            page.goto(base + f"#/report/{s['id']}/{r['id']}")
            page.wait_for_selector("#main h1", timeout=20000)
            if page.locator(".num-link").count():
                rendered = True
                page.locator(".num-link").first.click()
                page.wait_for_timeout(300)
                if not page.locator("#drawer", has_text="Matched by value").count():
                    failures.append("number link did not open its drawer")
                page.screenshot(path=str(out / "number.png"))
                break
        if linked and not rendered:
            failures.append("the catalog has number links but no report page renders one")
        for view in OPTIONAL_VIEWS:
            if view not in views:
                failures.append(f"{view}: navigation link hidden, so its view is not registered")
        # timeline: the job list has one row per JSON launch record, sorts on a click and filters
        if "timeline" in views:
            page.goto(base + views["timeline"])
            page.wait_for_selector("#job-list tbody tr", timeout=20000)
            want = page.evaluate("""() => window.Atlas.S.cat.studies.reduce((n, s) => n + [...s.variants.flatMap((v) =>
                v.launch_records), ...(s.root_launch_records || [])].filter((r) => r.format === "json").length, 0)""")
            rows = page.locator("#job-list tbody tr")
            if rows.count() != want:
                failures.append(f"job list: {rows.count()} rows for {want} launch records")
            page.locator("#job-list th[data-col='1'] button").click()
            if page.locator("#job-list th[data-col='1']").get_attribute("aria-sort") != "ascending":
                failures.append("job list: a click on Study did not sort by it")
            page.fill("#job-filter", "no launch is called this")
            if not page.locator("#job-list tbody", has_text="No launch matches").count():
                failures.append("job list: the filter does not filter")
        page.set_viewport_size({"width": 390, "height": 844})
        for name in ("landing", "studies", "report", "lineage", "workflow"):
            page.goto(base + views[name])
            page.wait_for_timeout(800)
            if name == "lineage":      # every step open, so the details must fit too
                page.locator("#lineage-full .lin-all").click()
            page.screenshot(path=str(out / f"mobile-{name}.png"))
            if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
                failures.append(f"{name}: horizontal scroll at phone width")
        browser.close()
    if httpd:
        httpd.shutdown()
    for e in errors + failures:
        print("FAIL:", e)
    print(f"{len(views)} views rendered; {len(errors)} JS errors; {len(failures)} failures")
    return 1 if errors or failures else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:3]))
