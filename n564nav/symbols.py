# SPDX-License-Identifier: GPL-3.0-or-later
"""Waypoint symbols: drawn badges for the map and lists, the GPX <sym> names
they are saved as, and the picker shown after MARK (or SYMBOL on a card)."""

import pygame

from .ui import panel

# key, label on the picker, GPX <sym> text
SYMBOLS = [
    ("flag", "FLAG", "Flag"), ("camp", "CAMP", "Campground"), ("water", "WATER", "Drinking Water"),
    ("peak", "PEAK", "Summit"), ("trailhead", "TRAILHEAD", "Trail Head"), ("parking", "PARKING", "Parking Area"),
    ("view", "VIEW", "Scenic Area"), ("danger", "DANGER", "Danger Area"), ("shelter", "SHELTER", "Lodging"),
    ("fish", "FISHING", "Fishing Area"), ("hunt", "HUNTING", "Hunting Area"), ("cache", "CACHE", "Geocache"),
    ("car", "VEHICLE", "Car"), ("home", "HOME", "Residence"), ("photo", "PHOTO", "Photo"),
    ("info", "INFO", "Information"), ("food", "FOOD", "Restaurant"), ("pin", "PIN", "Pin"),
]
KEYS = [k for k, _, _ in SYMBOLS]
LABEL = {k: lbl for k, lbl, _ in SYMBOLS}
GPX_NAME = {k: g for k, _, g in SYMBOLS}
_FROM_GPX = {g.lower(): k for k, _, g in SYMBOLS}
_FROM_GPX.update({"waypoint": "flag", "campsite": "camp", "camp": "camp", "water source": "water",
                  "water": "water", "spring": "water", "peak": "peak", "trailhead": "trailhead",
                  "parking": "parking", "viewpoint": "view", "scenic": "view", "danger": "danger",
                  "skull and crossbones": "danger", "hut": "shelter", "shelter": "shelter",
                  "fishing": "fish", "hunting": "hunt", "geocache found": "cache", "vehicle": "car",
                  "house": "home", "home": "home", "camera": "photo", "info": "info", "food": "food",
                  "pin, blue": "pin", "pin, red": "pin", "pin, green": "pin"})


def from_gpx(text):
    """GPX <sym> text -> our key (None if we do not know it)."""
    return _FROM_GPX.get((text or "").strip().lower())


def key_of(w):
    return w.get("sym") or ("photo" if w.get("photo") else "flag")


def badge(dst, key, cx, cy, r, fill, ink, edge=None, font=None):
    """A round badge with the symbol in it; r = radius in px."""
    cx, cy, r = int(cx), int(cy), max(4, int(r))
    pygame.draw.circle(dst, fill, (cx, cy), r)
    if edge is not None:
        pygame.draw.circle(dst, edge, (cx, cy), r, max(1, r // 6))
    glyph(dst, key, cx, cy, r * 0.62, ink, font, bg=fill)


def glyph(dst, key, cx, cy, s, c, font=None, bg=None):
    """The symbol itself, s = half size."""
    w = max(1, int(s / 4))
    P = lambda *xy: [(cx + x * s, cy + y * s) for x, y in zip(xy[::2], xy[1::2])]
    if key == "flag":
        pygame.draw.line(dst, c, (cx - s * 0.5, cy + s), (cx - s * 0.5, cy - s), w)
        pygame.draw.polygon(dst, c, P(-0.5, -1, 0.9, -0.55, -0.5, -0.1))
    elif key == "camp":
        pygame.draw.polygon(dst, c, P(0, -0.95, 1, 0.85, -1, 0.85))
        if bg is not None:
            pygame.draw.polygon(dst, bg, P(0, 0.05, 0.38, 0.85, -0.38, 0.85))     # the door
    elif key == "water":
        pygame.draw.polygon(dst, c, P(0, -1, 0.62, 0.15, 0, 0.95, -0.62, 0.15))
        pygame.draw.circle(dst, c, (int(cx), int(cy + s * 0.32)), int(s * 0.62))
    elif key == "peak":
        pygame.draw.polygon(dst, c, P(-1, 0.8, -0.25, -0.75, 0.15, 0.05, 0.45, -0.35, 1, 0.8))
    elif key == "trailhead":
        pygame.draw.line(dst, c, (cx, cy - s), (cx, cy + s), w)
        pygame.draw.polygon(dst, c, P(-0.1, -0.85, 0.75, -0.85, 1, -0.6, 0.75, -0.35, -0.1, -0.35))
        pygame.draw.polygon(dst, c, P(0.1, -0.1, -0.75, -0.1, -1, 0.15, -0.75, 0.4, 0.1, 0.4))
    elif key == "view":
        pygame.draw.ellipse(dst, c, pygame.Rect(cx - s, cy - s * 0.55, 2 * s, 1.1 * s), w)
        pygame.draw.circle(dst, c, (int(cx), int(cy)), int(s * 0.32))
    elif key == "danger":
        pygame.draw.polygon(dst, c, P(0, -1, 1, 0.85, -1, 0.85), w)
        pygame.draw.line(dst, c, (cx, cy - s * 0.35), (cx, cy + s * 0.3), w)
        pygame.draw.circle(dst, c, (int(cx), int(cy + s * 0.6)), max(1, w // 2 + 1))
    elif key == "shelter":
        pygame.draw.polygon(dst, c, P(-1, -0.05, 0, -0.95, 1, -0.05))
        pygame.draw.rect(dst, c, pygame.Rect(cx - s * 0.7, cy - s * 0.1, s * 1.4, s * 1.0), w)
    elif key == "home":
        pygame.draw.polygon(dst, c, P(-1, 0, 0, -0.95, 1, 0, 0.7, 0, 0.7, 0.9, -0.7, 0.9, -0.7, 0))
    elif key == "fish":
        pygame.draw.ellipse(dst, c, pygame.Rect(cx - s * 0.85, cy - s * 0.45, s * 1.4, s * 0.9))
        pygame.draw.polygon(dst, c, P(0.45, 0, 1, -0.5, 1, 0.5))
    elif key == "hunt":
        pygame.draw.circle(dst, c, (int(cx), int(cy)), int(s * 0.7), w)
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            pygame.draw.line(dst, c, (cx + dx * s * 0.35, cy + dy * s * 0.35), (cx + dx * s, cy + dy * s), w)
    elif key == "cache":
        pygame.draw.rect(dst, c, pygame.Rect(cx - s * 0.85, cy - s * 0.4, s * 1.7, s * 1.2))
        pygame.draw.rect(dst, c, pygame.Rect(cx - s * 0.95, cy - s * 0.8, s * 1.9, s * 0.35))
    elif key == "car":
        pygame.draw.polygon(dst, c, P(-1, 0.45, -1, -0.05, -0.6, -0.15, -0.35, -0.65, 0.4, -0.65, 0.65, -0.15,
                                      1, -0.05, 1, 0.45))
        for dx in (-0.55, 0.55):
            pygame.draw.circle(dst, c, (int(cx + dx * s), int(cy + s * 0.5)), int(s * 0.28))
    elif key == "photo":
        pygame.draw.rect(dst, c, pygame.Rect(cx - s, cy - s * 0.55, 2 * s, s * 1.35), w)
        pygame.draw.circle(dst, c, (int(cx), int(cy + s * 0.12)), int(s * 0.38), w)
        pygame.draw.rect(dst, c, pygame.Rect(cx - s * 0.4, cy - s * 0.85, s * 0.8, s * 0.3))
    elif key in ("info", "parking", "food"):
        txt = {"info": "i", "parking": "P", "food": "F"}[key]
        if font is not None:
            t = font.render(txt, True, c)
            k = (2.1 * s) / max(1, t.get_height())
            if k < 1:
                t = pygame.transform.smoothscale(t, (max(1, int(t.get_width() * k)), max(1, int(t.get_height() * k))))
            dst.blit(t, t.get_rect(center=(int(cx), int(cy))))
        else:
            pygame.draw.circle(dst, c, (int(cx), int(cy)), int(s * 0.4))
    else:  # pin
        pygame.draw.circle(dst, c, (int(cx), int(cy)), int(s * 0.5))


class SymbolsMixin:
    def pick_symbol(self, w, after_mark=False):
        self.sym_target = w
        self.sym_after_mark = after_mark
        self.screen_name = "symbols"
        self.scroll = 0
        self.dirty = True

    def set_symbol(self, key):
        w = self.sym_target
        if w is not None:
            w["sym"] = key
            w.pop("sym_raw", None)
            self.wpts.save()
            self.cfg["last_sym"] = key
            self.cfg.save()
        self.screen_name = "map"
        self.sel_wpt = w
        self.dirty = True

    def draw_symbols(self):
        th, U = self.th, self.U
        w = self.sym_target
        y = self.sheet("SYMBOL · %s" % (w.get("name") if w else "")) + U(14)
        cur = key_of(w) if w else None
        cols = 6 if self.W > self.H else 3
        gap = U(8)
        bw = (self.W - U(48) - gap * (cols - 1)) / cols
        bh = U(92) if self.H > self.W else U(76)
        font = self.fonts.get("monob", 26)
        for i, (k, label, _) in enumerate(SYMBOLS):
            r = pygame.Rect(U(24) + (i % cols) * (bw + gap), y + (i // cols) * (bh + gap), bw, bh)
            on = k == cur
            if on:
                self.screen.fill(th["accent"], r)
            else:
                panel(self.screen, r, th, alpha=255, brackets=False)
            badge(self.screen, k, r.centerx, r.top + bh * 0.4, U(22), th["bg"] if on else th["wpt"],
                  th["accent"] if on else th["wpt_edge"], font=font)
            self.text(label, "mono", 11, th["bg"] if on else th["text"], (r.centerx, r.bottom - U(16)), "center", 1.2)
            self.hits.append((r, lambda k=k: self.set_symbol(k), None))
        rows = (len(SYMBOLS) + cols - 1) // cols
        y += rows * (bh + gap) + U(8)
        if getattr(self, "sym_after_mark", False):
            self.button((U(24), y, self.W - U(48), U(54)), lambda: self.set_symbol(cur), "KEEP %s" % LABEL.get(cur, ""),
                        alpha=255)
