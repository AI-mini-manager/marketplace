"""Make 128x128 plugin icons: white line pictogram on a colored rounded square.
All drawing is original (Pillow primitives), so the icons carry no third-party license.
Usage: python make_icons.py <marketplace plugins dir> [--sheet out.png]"""
import math
import os
import sys
from PIL import Image, ImageDraw

S = 128
K = 4            # supersample factor
W = 7 * K        # stroke width
WHITE = (255, 255, 255, 255)


def P(*xy):  # scale 128-space coords to supersampled space
    return [v * K for v in xy]


def line(d, *pts):
    d.line(P(*pts), fill=WHITE, width=W, joint="curve")
    for i in range(0, len(pts), 2):  # round caps
        x, y = pts[i] * K, pts[i + 1] * K
        d.ellipse((x - W / 2, y - W / 2, x + W / 2, y + W / 2), fill=WHITE)


def circle(d, cx, cy, r, fill=False):
    box = P(cx - r, cy - r, cx + r, cy + r)
    if fill:
        d.ellipse(box, fill=WHITE)
    else:
        d.ellipse(box, outline=WHITE, width=W)


def rrect(d, x0, y0, x1, y1, r=8):
    d.rounded_rectangle(P(x0, y0, x1, y1), radius=r * K, outline=WHITE, width=W)


def dot(d, x, y, r=4.5):
    circle(d, x, y, r, fill=True)


def search(d):
    circle(d, 56, 56, 22); line(d, 72, 72, 92, 92)

def play(d):
    line(d, 50, 38, 50, 90, 92, 64, 50, 38)

def note(d):
    circle(d, 50, 86, 11); line(d, 61, 86, 61, 36); line(d, 61, 36, 84, 44, 84, 56, 61, 50)

def clock(d):
    circle(d, 64, 64, 32); line(d, 64, 46, 64, 64, 78, 72)

def sticky(d):
    d.line(P(40, 36, 88, 36, 88, 72, 72, 92, 40, 92, 40, 36), fill=WHITE, width=W, joint="curve")
    line(d, 88, 72, 72, 72, 72, 92); line(d, 52, 52, 76, 52); line(d, 52, 64, 68, 64)

def launch(d):
    d.line(P(60, 40, 42, 40, 42, 88, 90, 88, 90, 70), fill=WHITE, width=W, joint="curve")
    line(d, 62, 68, 92, 38); line(d, 74, 36, 92, 36, 92, 54)

def gear(d):
    cx = cy = 64
    for i in range(8):
        a = i * math.pi / 4
        x0, y0 = cx + 22 * math.cos(a), cy + 22 * math.sin(a)
        x1, y1 = cx + 34 * math.cos(a), cy + 34 * math.sin(a)
        d.line(P(x0, y0, x1, y1), fill=WHITE, width=12 * K)
    circle(d, cx, cy, 24); circle(d, cx, cy, 9)

def clip(d):
    rrect(d, 40, 40, 88, 94, 7)
    d.rounded_rectangle(P(52, 32, 76, 46), radius=4 * K, fill=WHITE)
    line(d, 52, 62, 76, 62); line(d, 52, 76, 70, 76)

def sun(d):
    circle(d, 64, 64, 15)
    for i in range(8):
        a = i * math.pi / 4
        line(d, 64 + 26 * math.cos(a), 64 + 26 * math.sin(a), 64 + 36 * math.cos(a), 64 + 36 * math.sin(a))

def calc(d):
    rrect(d, 42, 32, 86, 96, 8); rrect(d, 52, 42, 76, 56, 3)
    for r in range(2):
        for c in range(3):
            dot(d, 53 + c * 11, 70 + r * 13)

def cal(d):
    rrect(d, 36, 40, 92, 92, 8); line(d, 36, 56, 92, 56); line(d, 52, 32, 52, 44); line(d, 76, 32, 76, 44)
    for r in range(2):
        for c in range(3):
            dot(d, 52 + c * 12, 68 + r * 12)

def camera(d):
    d.line(P(36, 50, 50, 50, 56, 40, 72, 40, 78, 50, 92, 50, 92, 88, 36, 88, 36, 50),
           fill=WHITE, width=W, joint="curve")
    circle(d, 64, 68, 12)


ICONS = {  # folder: (drawer, top color, bottom color)
    "web_search": (search, "#3B82F6", "#1D4ED8"),
    "media":      (play,   "#F97316", "#C2410C"),
    "spotify":    (note,   "#22C55E", "#15803D"),
    "reminders":  (clock,  "#EF4444", "#B91C1C"),
    "notes":      (sticky, "#EAB308", "#A16207"),
    "launcher":   (launch, "#8B5CF6", "#6D28D9"),
    "system":     (gear,   "#64748B", "#334155"),
    "clipboard":  (clip,   "#14B8A6", "#0F766E"),
    "weather":    (sun,    "#0EA5E9", "#0369A1"),
    "calculator": (calc,   "#6366F1", "#4338CA"),
    "calendar":   (cal,    "#EC4899", "#BE185D"),
    "screenshot": (camera, "#06B6D4", "#0E7490"),
}


def rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def make(draw, top, bottom):
    big = S * K
    t, b = rgb(top), rgb(bottom)
    grad = Image.new("RGBA", (1, big))
    for y in range(big):
        f = y / (big - 1)
        grad.putpixel((0, y), tuple(round(t[i] + (b[i] - t[i]) * f) for i in range(3)) + (255,))
    grad = grad.resize((big, big))
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=28 * K, fill=255)
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    draw(ImageDraw.Draw(img))
    return img.resize((S, S), Image.LANCZOS)


def main():
    root = sys.argv[1]
    made = []
    for folder, (fn, t, b) in ICONS.items():
        img = make(fn, t, b)
        made.append(img)
        p = os.path.join(root, folder)
        if os.path.isdir(p):
            img.save(os.path.join(p, "icon.png"), optimize=True)
            print("wrote", folder)
    if "--sheet" in sys.argv:
        out = sys.argv[sys.argv.index("--sheet") + 1]
        sheet = Image.new("RGBA", (S * 6 + 70, S * 2 + 30), (245, 245, 245, 255))
        for i, im in enumerate(made):
            sheet.paste(im, (10 + (i % 6) * (S + 10), 10 + (i // 6) * (S + 10)), im)
        sheet.save(out)


main()
