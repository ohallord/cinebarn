#!/usr/bin/env python3
"""Rebuild the Reelhouse brand files: logo SVGs, app icons and README headers.

Dev-only tool. It needs no secrets and adds nothing to requirements.txt.
Run it by hand when the mark, name or tagline changes, then commit the output.

Setup (throwaway venv, outside the repo):
    python3 -m venv /tmp/brand-venv
    /tmp/brand-venv/bin/pip install fonttools playwright
    /tmp/brand-venv/bin/playwright install chromium

Fonts (Atkinson Hyperlegible, SIL OFL; used only to outline text into paths,
so no font ships and no web font is needed to show the wordmark):
    curl -L -o /tmp/a700.woff https://cdn.jsdelivr.net/fontsource/fonts/atkinson-hyperlegible@latest/latin-700-normal.woff
    curl -L -o /tmp/a400.woff https://cdn.jsdelivr.net/fontsource/fonts/atkinson-hyperlegible@latest/latin-400-normal.woff

Run from the repo root:
    /tmp/brand-venv/bin/python scripts/render_brand.py --bold /tmp/a700.woff --regular /tmp/a400.woff

Writes:
    media_manager/web/static/img/logo.svg, logo-wordmark.svg
    media_manager/web/static/img/icon-192.png, icon-512.png, icon-maskable-512.png, apple-touch-icon.png
    docs/assets/logo.svg, docs/assets/icon-192.png
    the README header images, header-light.png and header-dark.png (960 px wide),
    in the publish overlay's docs/brand directory
The inline header mark in index.html is hand-copied from mark_group().
"""
import argparse
import math
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
IMG = os.path.join(ROOT, "media_manager", "web", "static", "img")
BRAND = os.path.join(ROOT, ".publish", "overlay", "docs", "brand")
DOCS_ASSETS = os.path.join(ROOT, "docs", "assets")

BRASS = "#c4a574"
INK = "#1a1714"
CREAM = "#f3ecdf"
MUTED_DARK = "#c4b8a5"
MUTED_LIGHT = "#5c5348"
TAGLINE = "Requests, library and cleanup in one place"
NAME = "Reelhouse"


def mark_group(uid, fill):
    """A house on a shelf line. The gable holds a film reel (ring and hub) and
    the door is a play triangle. 64x64 box, content inside x 8..56, y 9..56."""
    return (
        '<defs>'
        '<mask id="{u}-m"><rect width="64" height="64" fill="#fff"/>'
        '<circle cx="32" cy="29" r="8" fill="#000"/>'
        '<path d="M27 38 L39 44 L27 50 Z" fill="#000"/></mask>'
        '</defs>'
        '<g fill="{f}">'
        '<path d="M32 9 L56 30 V50 H8 V30 Z" stroke="{f}" stroke-width="2" stroke-linejoin="round" mask="url(#{u}-m)"/>'
        '<circle cx="32" cy="29" r="4"/>'
        '<rect x="8" y="53" width="48" height="3.5" rx="1.75"/>'
        '</g>'
    ).format(u=uid, f=fill)


def logo_svg(uid="rh", rounded=True, scale=1.0, label=True):
    rect = '<rect width="64" height="64"{} fill="{}"/>'.format(' rx="14"' if rounded else "", INK)
    g = mark_group(uid, BRASS)
    if scale != 1.0:
        g = '<g transform="translate(32 32) scale({}) translate(-32 -32)">{}</g>'.format(scale, g)
    attrs = ' role="img" aria-label="Reelhouse"' if label else ""
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"{}>{}{}</svg>\n'.format(attrs, rect, g)


def outline(font_path, text, size):
    """Return (path_d, width) for text set at `size` px with baseline y=0."""
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.ttLib import TTFont
    font = TTFont(font_path)
    gs, cmap, upm = font.getGlyphSet(), font.getBestCmap(), font["head"].unitsPerEm
    k = size / upm
    x, parts = 0.0, []
    for ch in text:
        name = cmap[ord(ch)]
        pen = SVGPathPen(gs, ntos=lambda v: "{:.2f}".format(v).rstrip("0").rstrip("."))
        gs[name].draw(TransformPen(pen, (k, 0, 0, -k, x, 0)))
        parts.append(pen.getCommands())
        x += gs[name].width * k
    return " ".join(p for p in parts if p), x


def wordmark_svg(bold_font):
    d, w = outline(bold_font, NAME, 40)
    width = 64 + 14 + w + 4
    mark = mark_group("rhw", BRASS)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} 64" role="img" aria-label="Reelhouse">'
        '<style>.t{{fill:{ink}}}@media (prefers-color-scheme:dark){{.t{{fill:{cream}}}}}</style>'
        '<rect width="64" height="64" rx="14" fill="{ink}"/>{m}'
        '<path class="t" transform="translate(78 44.5)" d="{d}"/></svg>\n'
    ).format(w=math.ceil(width), ink=INK, cream=CREAM, m=mark, d=d)


def header_html(dark, bold, regular):
    bg, fg, muted = (INK, CREAM, MUTED_DARK) if dark else (CREAM, INK, MUTED_LIGHT)
    name_d, name_w = outline(bold, NAME, 76)
    tag_d, _ = outline(regular, TAGLINE, 27)
    tile = 132
    x0 = 64
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="960" height="224" viewBox="0 0 960 224">'
        '<rect width="960" height="224" fill="{bg}"/>'
        '<svg x="{x0}" y="46" width="{t}" height="{t}" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="{ink}"/>{m}</svg>'
        '<path transform="translate({tx} 118)" fill="{fg}" d="{n}"/>'
        '<path transform="translate({tx} 164)" fill="{muted}" d="{g}"/>'
        '</svg>'
    ).format(bg=bg, x0=x0, t=tile, ink=INK, m=mark_group("rhh", BRASS), tx=x0 + tile + 36,
             fg=fg, muted=muted, n=name_d, g=tag_d)
    return '<html><body style="margin:0">{}</body></html>'.format(svg)


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    print("wrote", os.path.relpath(path, ROOT))


def shot(page, html, w, h, out):
    page.set_viewport_size({"width": w, "height": h})
    page.set_content(html)
    page.screenshot(path=out, clip={"x": 0, "y": 0, "width": w, "height": h}, omit_background=True)
    print("wrote", os.path.relpath(out, ROOT))


def icon_html(svg, size):
    body = svg.replace("<svg ", '<svg width="{0}" height="{0}" '.format(size), 1)
    return '<html><body style="margin:0;background:transparent">{}</body></html>'.format(body)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bold", required=True, help="Atkinson Hyperlegible 700 (.woff/.ttf)")
    ap.add_argument("--regular", required=True, help="Atkinson Hyperlegible 400 (.woff/.ttf)")
    args = ap.parse_args()
    from playwright.sync_api import sync_playwright

    logo = logo_svg()
    write(os.path.join(IMG, "logo.svg"), logo)
    write(os.path.join(DOCS_ASSETS, "logo.svg"), logo)
    write(os.path.join(IMG, "logo-wordmark.svg"), wordmark_svg(args.bold))
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        shot(page, icon_html(logo, 192), 192, 192, os.path.join(IMG, "icon-192.png"))
        shot(page, icon_html(logo, 192), 192, 192, os.path.join(DOCS_ASSETS, "icon-192.png"))
        shot(page, icon_html(logo, 512), 512, 512, os.path.join(IMG, "icon-512.png"))
        # Full-bleed square tiles: the OS applies its own mask. Maskable keeps the
        # mark inside the central 80% safe zone (circle of radius 40%).
        shot(page, icon_html(logo_svg("rhm", rounded=False, scale=0.72, label=False), 512), 512, 512,
             os.path.join(IMG, "icon-maskable-512.png"))
        shot(page, icon_html(logo_svg("rha", rounded=False, scale=0.86, label=False), 180), 180, 180,
             os.path.join(IMG, "apple-touch-icon.png"))
        os.makedirs(BRAND, exist_ok=True)
        for dark in (False, True):
            shot(page, header_html(dark, args.bold, args.regular), 960, 224,
                 os.path.join(BRAND, "header-dark.png" if dark else "header-light.png"))
        browser.close()
    print("index.html header mark: paste mark_group(\"rh-header\", \"currentColor\") into the brand-mark svg")
    return 0


if __name__ == "__main__":
    sys.exit(main())
