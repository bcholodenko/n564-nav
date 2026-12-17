# SPDX-License-Identifier: GPL-3.0-or-later
"""Themes, fonts, text cache and vector icons for the tactical look."""
import math
import os
from collections import OrderedDict

import pygame

THEMES = {
    # Near-black chrome, full-colour map, mint accent.
    "dark": dict(
        name="DARK", bg=(9, 11, 14), panel=(11, 14, 18), panel_a=255,
        line=(46, 54, 62), text=(232, 237, 242), dim=(128, 138, 148),
        accent=(86, 240, 160), warn=(255, 176, 32), alert=(255, 76, 76),
        rec=(255, 76, 76), saved=(92, 176, 255), route=(255, 176, 32),
        pos=(86, 240, 160), wpt=(255, 255, 255), wpt_edge=(9, 11, 14),
        map_tint=None),
    # Red on black: keeps night vision; the map is turned red and dimmed.
    "night": dict(
        name="NIGHT", bg=(0, 0, 0), panel=(6, 0, 0), panel_a=255,
        line=(72, 12, 8), text=(255, 64, 44), dim=(150, 34, 24),
        accent=(255, 64, 44), warn=(255, 96, 40), alert=(255, 40, 28),
        rec=(255, 40, 28), saved=(200, 50, 30), route=(255, 110, 60),
        pos=(255, 80, 50), wpt=(255, 64, 44), wpt_edge=(0, 0, 0),
        map_tint=(150, 26, 16)),
    # Light panels, black type: the most readable option in sun.
    "day": dict(
        name="DAY", bg=(236, 236, 232), panel=(250, 250, 248), panel_a=255,
        line=(24, 24, 24), text=(8, 8, 8), dim=(78, 78, 78),
        accent=(0, 112, 66), warn=(176, 98, 0), alert=(204, 16, 16),
        rec=(204, 16, 16), saved=(0, 76, 200), route=(204, 98, 0),
        pos=(0, 112, 66), wpt=(8, 8, 8), wpt_edge=(250, 250, 248),
        map_tint=None),
}
THEME_ORDER = ["dark", "night", "day"]

FONT_DIRS = ["/usr/share/fonts/truetype/ibm-plex", "/usr/share/fonts/truetype/dejavu",
             "/usr/share/fonts/opentype/ibm-plex"]
FONT_FILES = {
    "mono": ["IBMPlexMono-Medium.ttf", "DejaVuSansMono.ttf"],
    "monob": ["IBMPlexMono-SemiBold.ttf", "DejaVuSansMono-Bold.ttf"],
    "num": ["IBMPlexSansCondensed-SemiBold.ttf", "DejaVuSansCondensed-Bold.ttf",
            "DejaVuSans-Bold.ttf"],
    "sans": ["IBMPlexSansCondensed-Medium.ttf", "DejaVuSansCondensed.ttf",
             "DejaVuSans.ttf"],
}


def _font_path(kind):
    for name in FONT_FILES[kind]:
        for d in FONT_DIRS:
            p = os.path.join(d, name)
            if os.path.exists(p):
                return p
    return None


class Fonts:
    def __init__(self, scale):
        self.scale = scale
        self.cache = {}
        self.text_cache = OrderedDict()
        self.glyphs = {}

    def get(self, kind, size):
        key = (kind, size)
        if key not in self.cache:
            px = max(8, int(size * self.scale))
            self.cache[key] = pygame.font.Font(_font_path(kind), px)
        return self.cache[key]

    def glyph(self, ch, kind, size, color):
        """One character, rendered once (letter-spaced text is built from these)."""
        key = (ch, kind, size, color)
        g = self.glyphs.get(key)
        if g is None:
            if len(self.glyphs) > 2000:
                self.glyphs.clear()
            g = self.glyphs[key] = self.get(kind, size).render(ch, True, color)
        return g

    def render(self, text, kind, size, color, track=0):
        """Rendered text surface; `track` adds letter spacing (px at scale 1)."""
        key = (text, kind, size, color, track)
        s = self.text_cache.get(key)
        if s is not None:
            self.text_cache.move_to_end(key)
            return s
        f = self.get(kind, size)
        if track and len(text) > 1:
            gap = max(1, int(track * self.scale))
            glyphs = [self.glyph(ch, kind, size, color) for ch in text]
            w = sum(g.get_width() for g in glyphs) + gap * (len(glyphs) - 1)
            s = pygame.Surface((w, f.get_height()), pygame.SRCALPHA)
            x = 0
            for g in glyphs:
                s.blit(g, (x, 0))
                x += g.get_width() + gap
        else:
            s = f.render(text, True, color)
        self.text_cache[key] = s
        if len(self.text_cache) > 600:
            self.text_cache.popitem(last=False)
        return s


# ---- drawing primitives ---------------------------------------------------

_shades = OrderedDict()


def shade(dst, rect, color, alpha):
    """Fill `rect` with `color` at `alpha` over what is there. Uses a cached
    opaque surface with whole-surface alpha: no new surface per frame and no
    per-pixel alpha to blend."""
    r = pygame.Rect(rect)
    if r.width <= 0 or r.height <= 0:
        return
    if alpha >= 255:
        dst.fill(color, r)
        return
    key = (r.size, tuple(color), alpha)
    s = _shades.get(key)
    if s is None:
        s = pygame.Surface(r.size).convert(dst) if dst.get_bitsize() >= 24 else pygame.Surface(r.size)
        s.fill(color)
        s.set_alpha(alpha)
        _shades[key] = s
        if len(_shades) > 48:
            _shades.popitem(last=False)
    else:
        _shades.move_to_end(key)
    dst.blit(s, r.topleft)


def panel(dst, rect, th, alpha=None, brackets=True, border=True):
    r = pygame.Rect(rect)
    a = th["panel_a"] if alpha is None else alpha
    shade(dst, r, th["panel"], a)
    if border:
        pygame.draw.rect(dst, th["line"], r, 1)
    if brackets:
        corner_brackets(dst, r, th["dim"])


def corner_brackets(dst, r, color, n=10, w=2):
    x0, y0, x1, y1 = r.left, r.top, r.right - 1, r.bottom - 1
    for (x, y, dx, dy) in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        pygame.draw.line(dst, color, (x, y), (x + dx * n, y), w)
        pygame.draw.line(dst, color, (x, y), (x, y + dy * n), w)


def rot(points, ang_deg, cx, cy):
    a = math.radians(ang_deg)
    ca, sa = math.cos(a), math.sin(a)
    return [(cx + x * ca - y * sa, cy + x * sa + y * ca) for x, y in points]


def chevron(dst, cx, cy, size, ang, fill, edge):
    pts = [(0, -size), (size * 0.72, size * 0.8), (0, size * 0.38), (-size * 0.72, size * 0.8)]
    p = rot(pts, ang, cx, cy)
    pygame.draw.polygon(dst, fill, p)
    pygame.draw.polygon(dst, edge, p, 2)


def arrow(dst, cx, cy, size, ang, color):
    pts = [(0, -size), (size * 0.55, size * 0.15), (size * 0.2, size * 0.15),
           (size * 0.2, size * 0.85), (-size * 0.2, size * 0.85),
           (-size * 0.2, size * 0.15), (-size * 0.55, size * 0.15)]
    pygame.draw.polygon(dst, color, rot(pts, ang, cx, cy))


def icon(dst, kind, cx, cy, s, color, alt=None):
    """Simple line icons, s = half size in px."""
    w = max(2, int(s / 7))
    if kind == "rec":
        if alt:  # recording: solid dot + ring
            pygame.draw.circle(dst, alt, (cx, cy), int(s * 0.55))
            pygame.draw.circle(dst, alt, (cx, cy), int(s * 0.85), w)
        else:
            pygame.draw.circle(dst, color, (cx, cy), int(s * 0.55), w)
    elif kind == "mark":
        r = s * 0.42
        pygame.draw.circle(dst, color, (cx, int(cy - s * 0.25)), int(r), w)
        pygame.draw.lines(dst, color, False, [(cx - r * 0.85, cy - s * 0.05),
                                              (cx, cy + s * 0.8),
                                              (cx + r * 0.85, cy - s * 0.05)], w)
        pygame.draw.circle(dst, color, (cx, int(cy - s * 0.25)), max(2, int(r * 0.3)))
    elif kind == "points":
        for i, dy in enumerate((-0.55, 0, 0.55)):
            y = cy + dy * s
            d = s * 0.18
            pygame.draw.polygon(dst, color, [(cx - s * 0.6, y - d), (cx - s * 0.6 + d, y),
                                             (cx - s * 0.6, y + d), (cx - s * 0.6 - d, y)])
            pygame.draw.line(dst, color, (cx - s * 0.25, y), (cx + s * 0.75, y), w)
    elif kind == "tracks":
        pts = [(cx - s * 0.75, cy + s * 0.6), (cx - s * 0.2, cy - s * 0.05),
               (cx + s * 0.15, cy + s * 0.3), (cx + s * 0.7, cy - s * 0.55)]
        pygame.draw.lines(dst, color, False, pts, w)
        pygame.draw.circle(dst, color, (int(pts[0][0]), int(pts[0][1])), int(s * 0.14))
        pygame.draw.polygon(dst, color, rot([(0, -s * 0.28), (s * 0.2, s * 0.08), (-s * 0.2, s * 0.08)],
                                            45, pts[-1][0], pts[-1][1]))
    elif kind == "setup":
        for i, dy in enumerate((-0.5, 0, 0.5)):
            y = cy + dy * s
            pygame.draw.line(dst, color, (cx - s * 0.75, y), (cx + s * 0.75, y), w)
            kx = cx + (-0.35, 0.3, -0.05)[i] * s
            pygame.draw.circle(dst, color, (int(kx), int(y)), int(s * 0.2))
    elif kind == "plus" or kind == "minus":
        pygame.draw.line(dst, color, (cx - s * 0.55, cy), (cx + s * 0.55, cy), w + 1)
        if kind == "plus":
            pygame.draw.line(dst, color, (cx, cy - s * 0.55), (cx, cy + s * 0.55), w + 1)
    elif kind == "follow":
        pygame.draw.circle(dst, color, (cx, cy), int(s * 0.5), w)
        pygame.draw.circle(dst, color, (cx, cy), max(2, int(s * 0.16)))
        for a in range(4):
            dx, dy = [(0, -1), (1, 0), (0, 1), (-1, 0)][a]
            pygame.draw.line(dst, color, (cx + dx * s * 0.62, cy + dy * s * 0.62),
                             (cx + dx * s * 0.9, cy + dy * s * 0.9), w)
    elif kind == "theme":
        pygame.draw.circle(dst, color, (cx, cy), int(s * 0.55), w)
        pygame.draw.polygon(dst, color, [(cx, cy - s * 0.55), (cx, cy + s * 0.55)] +
                            [(cx + s * 0.55 * math.cos(math.radians(a)),
                              cy + s * 0.55 * math.sin(math.radians(a))) for a in range(90, -91, -15)])
    elif kind in ("lock", "unlock"):
        body = pygame.Rect(0, 0, int(s * 1.2), int(s * 0.95))
        body.midtop = (cx, int(cy - s * 0.05))
        pygame.draw.rect(dst, color, body, border_radius=max(1, int(s * 0.12)))
        arc = pygame.Rect(0, 0, int(s * 0.8), int(s * 1.0))
        arc.midbottom = (cx + (int(s * 0.45) if kind == "unlock" else 0), body.top + int(s * 0.3))
        pygame.draw.arc(dst, color, arc, 0, math.pi, w)
        pygame.draw.line(dst, color, (arc.left + w // 2, arc.centery), (arc.left + w // 2, body.top), w)
        if kind == "lock":
            pygame.draw.line(dst, color, (arc.right - w // 2 - 1, arc.centery), (arc.right - w // 2 - 1, body.top), w)
    elif kind == "back":
        pygame.draw.lines(dst, color, False, [(cx + s * 0.25, cy - s * 0.55), (cx - s * 0.3, cy),
                                              (cx + s * 0.25, cy + s * 0.55)], w + 1)
    elif kind == "fwd":
        pygame.draw.lines(dst, color, False, [(cx - s * 0.25, cy - s * 0.55), (cx + s * 0.3, cy),
                                              (cx - s * 0.25, cy + s * 0.55)], w + 1)
