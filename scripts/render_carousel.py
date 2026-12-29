#!/usr/bin/env python3
"""Render a @screenfreechildhoodclub carousel (cover + bullet slides) from a JSON spec.

Usage:
  python scripts/render_carousel.py spec.json

Spec:
{
  "out_dir": "images/2026-12-30-screenfree-1",
  "cover": {"image": "images/2026-12-30-cover.png",      # Figma-generated, 4:5; omit for a text-only cover
            "kicker": "SAVE THIS FOR A RAINY DAY",
            "headline": "7 zero-prep, screen-free ideas for ages 2-5",
            "sub": "Stuff you already have at home. Swipe."},
  "slides": [{"title": "Painter's tape road",
              "bullets": ["Tape a few roads on the floor", "Hand over the toy cars"],
              "need": "You need: painter's tape + toy cars"}]   # "need" is optional
}

Rules it enforces (stops with an error instead of producing a bad slide):
- every character must exist in the font (no empty boxes);
- 2-5 bullets per slide, each bullet fits on at most 2 lines;
- title fits on at most 2 lines; nothing runs off the slide;
- 2-20 images in total (Threads carousel limit).
Prints the list of written files, in order, ready for the queue's "images".
"""

import json
import sys
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONTS = ROOT / "fonts"
BOLD = FONTS / "Poppins-Bold.ttf"
REG = FONTS / "Poppins-Regular.ttf"
INK, ACC, CREAM, BOX, MUTED = (74, 52, 38), (186, 96, 64), (247, 239, 226), (236, 222, 200), (150, 125, 105)
W, H = 1080, 1350
LEFT, RIGHT = 80, 1000
FOOTER = "@screenfreechildhoodclub"


class SpecError(Exception):
    pass


_cmaps = {}


def check_glyphs(text, font_path):
    if font_path not in _cmaps:
        _cmaps[font_path] = TTFont(font_path).getBestCmap()
    missing = sorted({ch for ch in text if ch.strip() and ord(ch) not in _cmaps[font_path]})
    if missing:
        raise SpecError(f"font has no glyph for {missing} in: {text!r}")


def font(path, size):
    return ImageFont.truetype(str(path), size)


def wrap(draw, text, fnt, maxw):
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=fnt) <= maxw:
            cur = trial
        else:
            if not cur:
                raise SpecError(f"word too long for one line: {word!r}")
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def cover(spec, out):
    if not spec.get("headline"):
        raise SpecError("cover needs 'headline'")
    for key, path in (("kicker", BOLD), ("headline", BOLD), ("sub", REG)):
        check_glyphs(spec.get(key, ""), path)
    if spec.get("image"):
        im = Image.open(ROOT / spec["image"]).convert("RGB").resize((W, H), Image.LANCZOS)
    else:  # text-only cover: cream background, footer handle
        im = Image.new("RGB", (W, H), CREAM)
        ImageDraw.Draw(im).text((LEFT, H - 120), FOOTER, font=font(REG, 30), fill=MUTED)
    d = ImageDraw.Draw(im)
    plain = not spec.get("image")
    hsize, hstep = (100, 118) if plain else (76, 92)
    ssize, sstep = (40, 54) if plain else (34, 46)
    lines = wrap(d, spec["headline"], font(BOLD, hsize), RIGHT - LEFT)
    if len(lines) > (4 if plain else 3):
        raise SpecError(f"cover headline is {len(lines)} lines, too long: {spec['headline']!r}")
    sub = wrap(d, spec["sub"], font(REG, ssize), RIGHT - LEFT) if spec.get("sub") else []
    if len(sub) > 2:
        raise SpecError("cover sub line is longer than 2 lines")
    if plain:
        block = 55 + hstep * len(lines) + (24 + sstep * len(sub) if sub else 0)
        y = (H - block) // 2 - 40
    else:
        y = 90
    if spec.get("kicker"):
        d.text((LEFT, y), spec["kicker"].upper(), font=font(BOLD, 34 if plain else 30), fill=ACC)
    y += 55
    for ln in lines:
        d.text((LEFT, y), ln, font=font(BOLD, hsize), fill=INK)
        y += hstep
    if sub:
        y += 24
        for ln in sub:
            d.text((LEFT, y), ln, font=font(REG, ssize), fill=INK)
            y += sstep
    im.save(out, quality=92)


def slide(num, total, spec, out):
    title, bullets, need = spec.get("title", ""), spec.get("bullets", []), spec.get("need", "")
    if not title:
        raise SpecError(f"slide {num} needs a title")
    if not 2 <= len(bullets) <= 5:
        raise SpecError(f"slide {num} ({title!r}) has {len(bullets)} bullets, needs 2-5")
    check_glyphs(title, BOLD)
    check_glyphs(need, BOLD)
    for b in bullets:
        check_glyphs(b, REG)
    s = Image.new("RGB", (W, H), CREAM)
    d = ImageDraw.Draw(s)
    d.text((LEFT, 90), f"{num} / {total}", font=font(REG, 32), fill=ACC)
    tlines = wrap(d, title, font(BOLD, 78), RIGHT - LEFT)
    if len(tlines) > 2:
        raise SpecError(f"slide {num} title is {len(tlines)} lines, max 2: {title!r}")
    y = 170
    for ln in tlines:
        d.text((LEFT, y), ln, font=font(BOLD, 78), fill=INK)
        y += 92
    y += 68
    bf = font(REG, 54)
    for b in bullets:
        blines = wrap(d, b, bf, RIGHT - 130)
        if len(blines) > 2:
            raise SpecError(f"slide {num} bullet is {len(blines)} lines, max 2: {b!r}")
        d.ellipse((84, y + 26, 104, y + 46), fill=ACC)
        for ln in blines:
            d.text((130, y), ln, font=bf, fill=INK)
            y += 70
        y += 30
    if need:
        nf = font(BOLD, 38)
        nlines = wrap(d, need, nf, RIGHT - LEFT - 70)
        if len(nlines) > 2:
            raise SpecError(f"slide {num} 'need' box is longer than 2 lines: {need!r}")
        y += 30
        box_h = 70 + 50 * len(nlines)
        d.rounded_rectangle((LEFT, y, RIGHT, y + box_h), radius=28, fill=BOX)
        for i, ln in enumerate(nlines):
            d.text((115, y + 33 + 50 * i), ln, font=nf, fill=ACC)
        y += box_h
    if y > H - 150:
        raise SpecError(f"slide {num} ({title!r}) runs into the footer; shorten it")
    d.text((LEFT, H - 120), FOOTER, font=font(REG, 30), fill=MUTED)
    s.save(out, quality=92)


def render(spec):
    out_dir = ROOT / spec["out_dir"]
    slides = spec.get("slides", [])
    total = len(slides) + (1 if spec.get("cover") else 0)
    if not 2 <= total <= 20:
        raise SpecError(f"carousel has {total} images, Threads allows 2-20")
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    n = 1
    if spec.get("cover"):
        path = out_dir / "01-cover.jpg"
        cover(spec["cover"], path)
        written.append(path)
        n = 2
    for sl in slides:
        path = out_dir / f"{n:02d}.jpg"
        slide(n, total, sl, path)
        written.append(path)
        n += 1
    return [str(p.relative_to(ROOT)) for p in written]


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        files = render(json.load(open(sys.argv[1], encoding="utf-8")))
    except SpecError as e:
        sys.exit(f"STOP: {e}")
    print(json.dumps(files, indent=2))


if __name__ == "__main__":
    main()
