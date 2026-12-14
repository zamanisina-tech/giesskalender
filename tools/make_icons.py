#!/usr/bin/env python3
"""Generate app icons (leaf + water drop) with Pillow."""
import pathlib
from PIL import Image, ImageDraw
OUT = pathlib.Path(__file__).resolve().parent.parent / "app/icons"
def icon(size, pad=0.0, rounded=True):
    S = 1024
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    bg = (47, 107, 79, 255)
    if rounded: d.rounded_rectangle([0, 0, S, S], radius=220, fill=bg)
    else: d.rectangle([0, 0, S, S], fill=bg)
    s = 1 - 2 * pad
    o = S * pad
    P = lambda x, y: (o + x * s, o + y * s)
    # leaf
    import math
    # leaf = lens shape from tip (250,800) to tip (680,260), bulging both sides
    (x0, y0), (x1, y1) = (230, 820), (700, 240)
    dx, dy = x1 - x0, y1 - y0; L = math.hypot(dx, dy); nx, ny = -dy / L, dx / L
    pts = []
    for side in (1, -1):
        rng = range(0, 41) if side == 1 else range(40, -1, -1)
        for i in rng:
            t = i / 40; w = math.sin(math.pi * t) ** 0.9 * 170 * side
            pts.append(P(x0 + dx * t + nx * w, y0 + dy * t + ny * w))
    d.polygon(pts, fill=(160, 214, 150, 255))
    d.line([P(x0 + dx * .05, y0 + dy * .05), P(x0 + dx * .85, y0 + dy * .85)], fill=(47, 107, 79, 255), width=int(22 * s))
    # drop
    d.ellipse([*P(600, 560), *P(840, 800)], fill=(120, 190, 240, 255))
    d.polygon([P(615, 640), P(825, 640), P(720, 380)], fill=(120, 190, 240, 255))
    return im.resize((size, size), Image.LANCZOS)
icon(192).save(OUT / "icon-192.png")
icon(512).save(OUT / "icon-512.png")
icon(512, pad=0.1, rounded=False).save(OUT / "icon-maskable-512.png")
icon(180, rounded=False).convert("RGB").save(OUT / "apple-touch-icon.png")
print("ok")
