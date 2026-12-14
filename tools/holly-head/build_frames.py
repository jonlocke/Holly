#!/usr/bin/env python3
"""Build Holly's talking-head frames from one original portrait (offline).
Outputs a 720px base frame plus small mouth and eye patches that blend
seamlessly back onto it (every warp falls to zero inside its patch box).
Landmarks were placed by hand on base.jpg (1024x1024), an original
generated portrait (not a likeness of any real person)."""
import json, math, os, sys
import numpy as np, cv2

SRC = sys.argv[1] if len(sys.argv) > 1 else "base.jpg"
OUT = sys.argv[2] if len(sys.argv) > 2 else "frames"
SIZE = 720
os.makedirs(OUT, exist_ok=True)
img = cv2.imread(SRC).astype(np.float32)
H, W = img.shape[:2]
yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)

# Hand-placed landmarks (1024 space)
CX, Y0 = 516.0, 528.0          # mouth centre, lip seam
HALFW = 69.0                   # half mouth width
EYES = [dict(cx=424.0, top=331.0, bot=358.0, hw=46.0),
        dict(cx=602.0, top=331.0, bot=357.0, hw=46.0)]
MOUTH_BOX = (360, 450, 680, 710)   # x0,y0,x1,y1 in 1024 space
EYE_BOX = (350, 270, 680, 390)

def smooth01(t):
    t = np.clip(t, 0, 1)
    return t * t * (3 - 2 * t)

def lip_seam(x):
    return Y0 + 2.0 * (1 - ((x - CX) / HALFW) ** 2).clip(0, 1)

def mouth(a=0.0, s=1.0, press=0.0, teeth_top=0.0, teeth_bot=0.0, tongue=0.0, tuck=0.0):
    seam = lip_seam(xx)
    below = yy >= seam
    # jaw drop: wide, falls off from the chin to the neck
    wjaw = np.exp(-((xx - CX) / 135.0) ** 2)
    wy_j = 1 - smooth01((yy - 610) / 85.0)
    # lips: narrow, concentrated near the seam
    wlip = np.exp(-((xx - CX) / 62.0) ** 2)
    wy_l = 1 - smooth01((yy - seam) / 45.0)
    # near the seam the jaw term narrows to the lip width so the corners don't split
    blend = smooth01((yy - seam) / 34.0)
    wjaw_eff = wjaw * blend + wlip * (1 - blend)
    D = np.where(below, a * (0.55 * wjaw_eff * wy_j + 0.45 * wlip * wy_l), 0.0)
    # upper lip lifts a little
    wup = np.exp(-((xx - CX) / 58.0) ** 2) * (1 - smooth01((seam - yy) / 45.0))
    U = np.where(~below, -0.18 * a * wup, 0.0)
    map_y = yy - D - U
    # horizontal stretch (E) / squeeze (O, U) round the mouth
    wm = np.exp(-((xx - CX) / 125.0) ** 2) * np.exp(-((yy - Y0 - a * 0.4) / 48.0) ** 2)
    map_x = xx - (xx - CX) * (1 - 1.0 / s) * wm
    # pressed lips (M/B/P): thin the lips towards the seam
    if press:
        wp = np.exp(-((xx - CX) / 100.0) ** 2) * np.exp(-((yy - Y0) / 30.0) ** 2)
        map_y = map_y + (yy - Y0) * press * wp
    out = cv2.remap(img, map_x, map_y, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    # mouth opening: between the seam and the dropped lower lip
    Dseam = a * np.exp(-((xx[0] - CX) / 62.0) ** 2)
    width = HALFW * s * 0.78 * min(1.0, 0.6 + a / 40.0)
    xs = xx[0]
    edge = (1 - ((xs - CX) / width) ** 2).clip(0, 1)
    open_h = (Dseam - tuck) * edge ** 0.7
    top = lip_seam(xs) - 0.12 * a * edge ** 0.7
    if a > 0.5:
        mask = ((yy >= top) & (yy <= top + open_h) & (open_h > 0.8)).astype(np.float32)
        mask = cv2.GaussianBlur(mask, (0, 0), 1.6)
        rel = np.clip((yy - top) / np.maximum(open_h, 1), 0, 1)
        inside = np.zeros_like(img)
        dark = np.array([22, 14, 40], np.float32)       # BGR deep mouth
        mid = np.array([45, 35, 92], np.float32)
        shade = (1 - np.abs(rel - 0.55) * 1.4).clip(0, 1)[..., None]
        inside[:] = dark
        inside = inside * (1 - shade) + mid * shade * 0.8 + dark * shade * 0.2
        side = (np.abs(xx - CX) / max(width, 1)).clip(0, 1)[..., None]
        inside = inside * (1 - 0.6 * side)
        if teeth_top:
            th = np.minimum(open_h * 0.45, 13.0) * teeth_top
            tm = ((yy - top) <= th) & (np.abs(xx - CX) < width * 0.78)
            tcol = np.array([184, 192, 202], np.float32)
            gl = (1 - (np.abs(xx - CX) / (width * 0.78)) ** 2).clip(0, 1)[..., None]
            tooth = tcol * (0.62 + 0.38 * gl)
            seams = (np.abs(((xx - CX) / 13.0) - np.round((xx - CX) / 13.0)) < 0.05)[..., None]
            tooth = np.where(seams, tooth * 0.86, tooth)
            inside = np.where(tm[..., None], tooth, inside)
        if teeth_bot:
            th = np.minimum(open_h * 0.3, 8.0) * teeth_bot
            tm = ((top + open_h - yy) <= th) & (np.abs(xx - CX) < width * 0.6)
            inside = np.where(tm[..., None], np.array([170, 180, 190], np.float32), inside)
        if tongue:
            ty = top + open_h * (1.0 - 0.25 * tongue)
            tmask = (((xx - CX) / (width * 0.62)) ** 2 + ((yy - (top + open_h)) / (open_h * 0.45 * tongue + 1)) ** 2) < 1
            tmask &= yy > ty - open_h * 0.2
            inside = np.where(tmask[..., None], np.array([70, 70, 150], np.float32), inside)
        inside = cv2.GaussianBlur(inside, (0, 0), 0.8)
        out = out * (1 - mask[..., None]) + inside * mask[..., None]
        # soft occlusion shadow just under the upper lip
        sh = ((yy - top) > 0) & ((yy - top) < 4) & (mask > 0.5)
        out = np.where(sh[..., None], out * 0.8, out)
    return out

def eyes(base, close=0.0, wide=0.0):
    out = base.copy()
    map_x, map_y = xx.copy(), yy.copy()
    for e in EYES:
        ex = (xx - e["cx"]) / e["hw"]
        wx = 1 - smooth01((np.abs(ex) - 0.95) / 0.35)
        top_c = e["top"] + 15.0 * ex ** 2
        bot_c = e["bot"] - 4.0 * ex ** 2
        if close:
            s0 = top_c - 24.0
            L = top_c + (bot_c - top_c) * close
            band = (yy >= s0) & (yy <= L)
            src = s0 + (yy - s0) * (top_c - s0) / np.maximum(L - s0, 1)
            map_y = np.where(band, map_y * (1 - wx) + src * wx, map_y)
        if wide:
            cy = (e["top"] + e["bot"]) / 2
            wy = 1 - smooth01((np.abs(yy - cy) - 18) / 30.0)
            map_y = map_y - (yy - cy) * (1 - 1 / (1 + 0.16 * wide)) * wy * wx
            brow = np.exp(-((yy - (e["top"] - 40)) / 22.0) ** 2) * np.exp(-((xx - e["cx"]) / 70.0) ** 2)
            map_y = map_y + 4.0 * wide * brow
    out = cv2.remap(base, map_x, map_y, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    if close >= 0.95:
        for e in EYES:
            ex = (xx - e["cx"]) / e["hw"]
            lash_y = e["bot"] - 4.0 * ex ** 2 - 1.5
            lm = (np.abs(yy - lash_y) < 1.6) & (np.abs(ex) < 0.95)
            lm = cv2.GaussianBlur(lm.astype(np.float32), (0, 0), 1.0)
            out = out * (1 - 0.55 * lm[..., None]) + np.array([30, 28, 35], np.float32) * 0.55 * lm[..., None]
    return out

VISEMES = {
    "rest":   dict(),
    "mbp":    dict(press=0.28),
    "slight": dict(a=9, teeth_top=0.6),
    "ah":     dict(a=34, teeth_top=0.7, tongue=0.6),
    "eh":     dict(a=18, s=1.12, teeth_top=1.0, teeth_bot=0.5),
    "ee":     dict(a=8, s=1.18, teeth_top=1.0, teeth_bot=0.8),
    "oh":     dict(a=26, s=0.80, tongue=0.3),
    "oo":     dict(a=9, s=0.70),
    "fv":     dict(a=5, s=1.03, teeth_top=1.0, tuck=1.5),
    "ss":     dict(a=5, s=1.10, teeth_top=1.0, teeth_bot=1.0),
    "th":     dict(a=15, teeth_top=0.8, tongue=1.0),
    "smile":  dict(a=3, s=1.12, teeth_top=0.8),
}
EYESETS = {"open": dict(), "half": dict(close=0.55), "closed": dict(close=1.0), "wide": dict(wide=1.0)}

k = SIZE / W
def box(b):
    return tuple(int(round(v * k)) for v in b)
mb, eb = box(MOUTH_BOX), box(EYE_BOX)
def small(f):
    return cv2.resize(np.clip(f, 0, 255).astype(np.uint8), (SIZE, SIZE), interpolation=cv2.INTER_AREA)
q = [cv2.IMWRITE_JPEG_QUALITY, 90]
cv2.imwrite(os.path.join(OUT, "base.jpg"), small(img), q)
meta = {"size": SIZE, "mouthBox": mb, "eyeBox": eb, "visemes": list(VISEMES), "eyes": list(EYESETS)}
sheet = []
for name, p in VISEMES.items():
    f = small(mouth(**p))
    cv2.imwrite(os.path.join(OUT, f"mouth-{name}.jpg"), f[mb[1]:mb[3], mb[0]:mb[2]], q)
    sheet.append((name, f))
for name, p in EYESETS.items():
    f = small(eyes(img, **p))
    cv2.imwrite(os.path.join(OUT, f"eyes-{name}.jpg"), f[eb[1]:eb[3], eb[0]:eb[2]], q)
    sheet.append(("eyes-" + name, f))
json.dump(meta, open(os.path.join(OUT, "frames.json"), "w"), indent=1)
# contact sheet: face crops, 4 per row
tiles = []
for name, f in sheet:
    c = f[160:540, 170:550].copy()
    cv2.putText(c, name, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    tiles.append(c)
while len(tiles) % 4:
    tiles.append(np.zeros_like(tiles[0]))
rows = [np.hstack(tiles[i:i+4]) for i in range(0, len(tiles), 4)]
cv2.imwrite(os.path.join(OUT, "..", "contact-sheet.jpg"), np.vstack(rows), q)
print(json.dumps(meta))
