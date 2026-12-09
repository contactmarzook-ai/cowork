"""Render every Star Desk icon from two vector sparkles (SPEC §25, logo v2.6).

The front sparkle is the golden "sun"; the smaller one behind it glows blue, violet and green like the Earth seen
from space.

    python frontend/scripts/make_icons.py

Writes, under frontend/:
  build/icon.svg       master vector (also the source for the in-app <StarMark>)
  build/icon.png       512×512 app / notification icon
  build/icon.ico       16, 20, 24, 32, 40, 48, 64, 128, 256 — Windows exe, installer, taskbar, shortcuts
  build/tray.png       16×16 tray icon, build/tray@2x.png 32×32 (high-DPI)
  public/favicon.svg   window favicon

Each small size is rendered from the vector at that size (not scaled down from 512) with size-specific
detail: at 16–32 px both sparkles move apart and the Earth sparkle grows, so both still read; the glow is dropped
where it would turn to mush.
Needs Pillow and numpy. The generated files are committed, so builds never need to run this.
"""
from __future__ import annotations

import io
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
PUBLIC = ROOT / "public"

# --- the shape -----------------------------------------------------------------------------------------------
# A four-pointed sparkle with concave sides on a unit square (-1..1). The vertical arms are a little longer than
# the horizontal ones and the waist is pinched with cubic curves.
ARM_X = 0.82     # horizontal arm length (vertical is 1.0)
REACH = 0.40     # handle position along each arm, as a share of the arm; larger = plumper body
SPREAD = 0.10    # handle pull toward the neighbouring arm; larger = rounder waist

# small companion sparkle (upper right), in the main sparkle's unit space
COMPANION = (0.66, -0.68, 0.27)  # cx, cy, scale

# gold palette (the sun, in front): pale centre → gold → amber → deep amber edge
GOLD = [(0.0, (255, 249, 222)), (0.28, (255, 222, 115)), (0.62, (247, 176, 36)), (1.0, (196, 112, 10))]
EDGE = (150, 82, 6)
GLOW = (255, 196, 60)
# Earth palette (the star behind): bright atmosphere centre → green land → ocean blue → violet edge of space
EARTH = [(0.0, (236, 255, 247)), (0.18, (134, 239, 196)), (0.40, (52, 211, 153)), (0.62, (59, 130, 246)),
         (0.84, (99, 102, 241)), (1.0, (124, 58, 237))]
EARTH_EDGE = (67, 56, 202)
EARTH_GLOW = (96, 165, 250)


def segments(cx: float = 0.0, cy: float = 0.0, s: float = 1.0, reach: float | None = None) -> list[tuple]:
    """Four cubic Bézier segments, tip to tip, clockwise from the top. ``reach`` overrides REACH (tiny sizes)."""
    r = REACH if reach is None else reach
    tips = [(0, -1), (ARM_X, 0), (0, 1), (-ARM_X, 0)]
    segs = []
    for i in range(4):
        a, b = tips[i], tips[(i + 1) % 4]
        # each handle sits on its tip's arm, pulled a little toward the neighbouring arm
        c1 = (a[0] * r + b[0] * SPREAD, a[1] * r + b[1] * SPREAD)
        c2 = (b[0] * r + a[0] * SPREAD, b[1] * r + a[1] * SPREAD)
        segs.append(tuple((cx + x * s, cy + y * s) for x, y in (a, c1, c2, b)))
    return segs


def svg_path(segs: list[tuple], scale: float = 1.0, ox: float = 0.0, oy: float = 0.0) -> str:
    f = lambda p: f"{ox + p[0] * scale:.2f} {oy + p[1] * scale:.2f}"
    d = f"M{f(segs[0][0])}"
    for _, c1, c2, b in segs:
        d += f"C{f(c1)} {f(c2)} {f(b)}"
    return d + "Z"


def polygon(segs: list[tuple], px: float, ox: float, oy: float, steps: int = 48) -> list[tuple[float, float]]:
    pts = []
    for p0, p1, p2, p3 in segs:
        for k in range(steps):
            t = k / steps
            u = 1 - t
            x = u ** 3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t ** 3 * p3[0]
            y = u ** 3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t ** 3 * p3[1]
            pts.append((ox + x * px, oy + y * px))
    return pts


# --- layout per size ------------------------------------------------------------------------------------------
SMALL_MAIN, SMALL_COMPANION = (-0.15, 0.15, 0.84), (0.58, -0.58, 0.41)  # 16–32 px: both stay readable


def layout(size: int) -> dict:
    """Detail level for a pixel size. Small sizes pull the stars apart and enlarge the Earth star."""
    if size <= 20:
        return {"main": SMALL_MAIN, "companion": SMALL_COMPANION, "glow": 0.0, "edge": 0.06, "reach": 0.52}
    if size <= 32:
        return {"main": SMALL_MAIN, "companion": SMALL_COMPANION, "glow": 0.04, "edge": 0.04, "reach": 0.46}
    if size <= 64:
        return {"main": (-0.08, 0.09, 0.85), "companion": (0.64, -0.65, 0.31), "glow": 0.07, "edge": 0.025}
    return {"main": (-0.06, 0.07, 0.84), "companion": COMPANION, "glow": 0.09, "edge": 0.010}


def gradient(size: int, cx: float, cy: float, radius: float, palette=GOLD) -> Image.Image:
    """Radial gradient (RGB) centred on (cx, cy) in pixels."""
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    t = np.clip(np.hypot(xx - cx, yy - cy) / radius, 0, 1)
    stops = np.array([g[0] for g in palette], dtype=np.float32)
    rgb = np.stack([np.interp(t, stops, [g[1][i] for g in palette]) for i in range(3)], axis=-1)
    return Image.fromarray(rgb.round().astype(np.uint8), "RGB")


def shape_mask(size: int, shapes: list[list[tuple]]) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    half = size / 2
    for segs in shapes:
        d.polygon(polygon(segs, half, half, half), fill=255)
    return m


def render(size: int) -> Image.Image:
    ss = 8 if size <= 64 else 4  # supersample for clean anti-aliasing
    big = size * ss
    half = big / 2
    L = layout(size)
    reach = L.get("reach")
    # back to front: the Earth star first, then the sun
    stars = [(L["companion"], EARTH, EARTH_EDGE, EARTH_GLOW), (L["main"], GOLD, EDGE, GLOW)]

    out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    edge_px = max(1, round(L["edge"] * big))
    for (cx, cy, s), palette, edge_rgb, glow_rgb in stars:
        mask = shape_mask(big, [segments(cx, cy, s, reach=reach)])
        if L["glow"]:
            # the halo scales with the star, so the small Earth star gets a soft round glow, not a square haze
            g = mask.filter(ImageFilter.GaussianBlur(L["glow"] * big * min(1.0, s / 0.84) * 1.4))
            glow = Image.new("RGBA", (big, big), glow_rgb + (0,))
            glow.putalpha(g.point(lambda v: round(v * 0.8)))
            out = Image.alpha_composite(out, glow)
        body = gradient(big, half + cx * half, half + cy * half, s * half * 0.95, palette).convert("RGBA")
        body.putalpha(mask)
        out = Image.alpha_composite(out, body)
        # a thin darker outline so each star reads on white, on dark and inside its own glow
        e_px = edge_px if palette is GOLD else max(1, round(edge_px * 0.6))  # keep the Earth colours at 16 px
        ring = ImageChops.subtract(mask, mask.filter(ImageFilter.MinFilter(e_px * 2 + 1)))
        edge = Image.new("RGBA", (big, big), edge_rgb + (0,))
        edge.putalpha(ring.point(lambda v: round(v * (0.8 if palette is GOLD else 0.65))))
        out = Image.alpha_composite(out, edge)
    return out.resize((size, size), Image.LANCZOS)


# --- outputs ----------------------------------------------------------------------------------------------------
def write_ico(path: Path, sizes: list[int]) -> None:
    """A PNG-compressed multi-size .ico (Vista+), every size rendered on its own."""
    blobs = []
    for n in sizes:
        buf = io.BytesIO()
        render(n).save(buf, "PNG", optimize=True)
        blobs.append((n, buf.getvalue()))
    header = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    entries, data = b"", b""
    for n, b in blobs:
        entries += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(b), offset + len(data))
        data += b
    path.write_bytes(header + entries + data)


def _hex(c: tuple) -> str:
    return f"#{c[0]:02x}{c[1]:02x}{c[2]:02x}"


def svg_doc(size: int = 512, glow: bool = True, small: bool = False) -> str:
    L = layout(16 if small else 512)
    cx, cy, s = L["main"]
    kx, ky, ks = L["companion"]
    reach = L.get("reach")
    main = svg_path(segments(cx, cy, s, reach=reach), 50, 50, 50)
    comp = svg_path(segments(kx, ky, ks, reach=reach), 50, 50, 50)

    def grad(gid: str, x: float, y: float, r: float, palette) -> str:
        stops = "".join(f'<stop offset="{t:g}" stop-color="{_hex(c)}"/>' for t, c in palette)
        return (f'<radialGradient id="{gid}" gradientUnits="userSpaceOnUse" cx="{50 + x * 50:.2f}" '
                f'cy="{50 + y * 50:.2f}" r="{r * 50 * 0.95:.2f}">{stops}</radialGradient>')

    glow_def = (
        '<filter id="glow" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="3.5"/></filter>'
        if glow else ""
    )
    glow_earth = f'<path filter="url(#glow)" fill="{_hex(EARTH_GLOW)}" opacity=".75" d="{comp}"/>' if glow else ""
    glow_sun = f'<path filter="url(#glow)" fill="#ffc43c" opacity=".7" d="{main}"/>' if glow else ""
    sw = "2.2" if small else ".9"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="{size}" height="{size}">'
        f"<defs>{grad('gold', cx, cy, s, GOLD)}{grad('earth', kx, ky, ks, EARTH)}{glow_def}</defs>"
        f'{glow_earth}<path fill="url(#earth)" stroke="{_hex(EARTH_EDGE)}" stroke-opacity=".8" stroke-width="{sw}" '
        f'stroke-linejoin="round" d="{comp}"/>'
        f'{glow_sun}<path fill="url(#gold)" stroke="{_hex(EDGE)}" stroke-opacity=".8" stroke-width="{sw}" '
        f'stroke-linejoin="round" d="{main}"/></svg>\n'
    )


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    PUBLIC.mkdir(exist_ok=True)
    (BUILD / "icon.svg").write_text(svg_doc(), encoding="utf-8")
    (PUBLIC / "favicon.svg").write_text(svg_doc(64), encoding="utf-8")
    render(512).save(BUILD / "icon.png", optimize=True)
    write_ico(BUILD / "icon.ico", [16, 20, 24, 32, 40, 48, 64, 128, 256])
    render(16).save(BUILD / "tray.png", optimize=True)
    render(32).save(BUILD / "tray@2x.png", optimize=True)
    for name, size in (("large", 512), ("small", 16)):
        L = layout(size)
        print(f"{name} main:", svg_path(segments(*L["main"], reach=L.get("reach")), 50, 50, 50))
        print(f"{name} companion:", svg_path(segments(*L["companion"], reach=L.get("reach")), 50, 50, 50))


if __name__ == "__main__":
    main()
