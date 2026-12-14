#!/usr/bin/env python3
"""Build Holly's talking-head frames (v2) from one original generated portrait, offline.

Everything is 2D: the runtime only composites small feathered WebP patches over
one base frame, so a Pi-class board (ClockworkPi uConsole) can run it.
 - mouth patches: 12 visemes x 3 mouth families (neutral, smile, wry)
 - eye patches:   6 gaze directions x 3 lid states (+ closed)
 - brow patches:  raised, frown (concentration), wry
Every patch carries a feathered alpha edge and is identical to the base outside
its warp, so there is no seam. The area under the nose / philtrum is never warped.
usage: build_frames.py base.jpg OUTDIR
"""
import json, os, sys
import numpy as np, cv2

SRC = sys.argv[1] if len(sys.argv) > 1 else "base.jpg"
OUT = sys.argv[2] if len(sys.argv) > 2 else "frames"
SIZE = 720
os.makedirs(OUT, exist_ok=True)
img0 = cv2.imread(SRC).astype(np.float32)
H, W = img0.shape[:2]
yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
K = SIZE / W

CX, Y0, HALFW = 516.0, 528.0, 69.0
MOUTH_BOX = (376, 470, 656, 704)       # 1024 space
EYE_BOX = (356, 303, 676, 389)
BROW_BOX = (392, 262, 640, 326)
EYES = [dict(cx=424.0, top=331.0, bot=358.0, hw=46.0), dict(cx=602.0, top=331.0, bot=357.0, hw=46.0)]
IRIS = [dict(c=(425.0, 348.0), r=16.0,
             up=[(376, 350), (392, 343), (410, 338.5), (425, 337), (442, 339), (458, 345), (468, 354)],
             lo=[(450, 360), (425, 360.5), (400, 357.5)]),
        dict(c=(599.0, 344.0), r=16.0,
             up=[(557, 353), (570, 345), (585, 337), (600, 334), (620, 335), (636, 340), (652, 350)],
             lo=[(635, 354), (612, 357), (590, 358), (570, 356)])]
BROWS = [dict(cx=441.0, cy=301.0, inner=+1), dict(cx=583.0, cy=299.0, inner=-1)]

def s01(t):
    t = np.clip(t, 0, 1)
    return t * t * (3 - 2 * t)

def lip_seam(x):
    return Y0 + 2.0 * (1 - ((x - CX) / HALFW) ** 2).clip(0, 1)

def lens(x, w=1.0, p=0.8):
    return np.clip(1 - ((x - CX) / (HALFW * w)) ** 2, 0, 1) ** p

# ---------------------------------------------------------------- mouth
def mouth(src, a=0.0, s=1.0, press=0.0, teeth_top=0.0, teeth_bot=0.0, tongue=0.0, tuck=0.0):
    seam = lip_seam(xx)
    below = yy >= seam
    lw = lens(xx, 1.00, 1.05)
    g = np.interp(yy - seam, [0, 40, 120], [1.0, 0.45, 0.0])
    wjaw = np.exp(-((xx - CX) / 125.0) ** 2) * s01((yy - seam) / 30.0) * (1 - s01((yy - 610) / 90.0))
    D = np.where(below, a * (0.75 * lw * g + 0.32 * wjaw), 0.0)
    # upper lip lifts a touch; nothing above the lip (philtrum stays put)
    wup = lens(xx, 1.0, 1.0) * (1 - s01((seam - yy) / 26.0))
    U = np.where(~below, -0.10 * a * wup, 0.0)
    map_y = yy - D - U
    wm = np.exp(-((xx - CX) / 118.0) ** 2) * np.exp(-((yy - Y0 - a * 0.35) / 44.0) ** 2) * s01((yy - 492) / 14.0)
    map_x = xx - (xx - CX) * (1 - 1.0 / s) * wm
    if press:
        wp = np.exp(-((xx - CX) / 90.0) ** 2) * np.exp(-((yy - Y0) / 26.0) ** 2)
        map_y = map_y + (yy - Y0) * press * wp
    out = cv2.remap(src, map_x.astype(np.float32), map_y.astype(np.float32), cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    if a > 0.5:
        xs = xx[0]
        h = (0.75 * a * lens(xs, 0.99, 1.05) - tuck).clip(0, None)
        top = lip_seam(xs) + 0.10 * a * lens(xs, 1.0, 1.0) * -1
        top = np.broadcast_to(top, (H, W)); h2 = np.broadcast_to(h, (H, W))
        width = HALFW * 1.02 * s
        mask = ((yy >= top) & (yy <= top + h2) & (h2 > 0.7)).astype(np.float32)
        mask = cv2.GaussianBlur(mask, (0, 0), 1.3)
        rel = np.clip((yy - top) / np.maximum(h2, 1), 0, 1)
        dark = np.array([22, 14, 42], np.float32)
        mid = np.array([48, 38, 100], np.float32)
        shade = (1 - np.abs(rel - 0.55) * 1.4).clip(0, 1)[..., None]
        inside = dark * (1 - shade) + (mid * 0.8 + dark * 0.2) * shade
        side = (np.abs(xx - CX) / max(width, 1)).clip(0, 1)[..., None]
        inside = inside * (1 - 0.6 * side)
        if teeth_top:
            th = np.minimum(h2 * 0.45, 12.0) * teeth_top
            tm = ((yy - top) <= th) & (np.abs(xx - CX) < width * 0.78)
            gl = (1 - (np.abs(xx - CX) / (width * 0.78)) ** 2).clip(0, 1)[..., None]
            tooth = np.array([186, 194, 204], np.float32) * (0.62 + 0.38 * gl)
            seams_ = (np.abs(((xx - CX) / 13.0) - np.round((xx - CX) / 13.0)) < 0.04)[..., None]
            tooth = np.where(seams_, tooth * 0.9, tooth)
            inside = np.where(tm[..., None], tooth, inside)
        if teeth_bot:
            th = np.minimum(h2 * 0.28, 7.0) * teeth_bot
            tm = ((top + h2 - yy) <= th) & (np.abs(xx - CX) < width * 0.55)
            inside = np.where(tm[..., None], np.array([172, 182, 192], np.float32), inside)
        if tongue:
            tmask = (((xx - CX) / (width * 0.6)) ** 2 + ((yy - (top + h2)) / (h2 * 0.42 * tongue + 1)) ** 2) < 1
            tmask &= yy > top + h2 * 0.55
            inside = np.where(tmask[..., None], np.array([74, 74, 156], np.float32), inside)
        inside = cv2.GaussianBlur(inside, (0, 0), 0.8)
        out = out * (1 - mask[..., None]) + inside * mask[..., None]
        sh = ((yy - top) > 0) & ((yy - top) < 4) & (mask > 0.5)
        out = np.where(sh[..., None], out * 0.82, out)
    return out

VISEMES = {
    "rest":   dict(),
    "mbp":    dict(press=0.28),
    "slight": dict(a=9, teeth_top=0.6),
    "ah":     dict(a=31, teeth_top=0.7, tongue=0.6),
    "eh":     dict(a=17, s=1.10, teeth_top=1.0, teeth_bot=0.5),
    "ee":     dict(a=8, s=1.16, teeth_top=1.0, teeth_bot=0.8),
    "oh":     dict(a=24, s=0.82, tongue=0.3),
    "oo":     dict(a=9, s=0.72),
    "fv":     dict(a=5, s=1.03, teeth_top=1.0, tuck=1.5),
    "ss":     dict(a=5, s=1.10, teeth_top=1.0, teeth_bot=1.0),
    "th":     dict(a=14, teeth_top=0.8, tongue=1.0),
    "smile":  dict(a=3, s=1.10, teeth_top=0.8),
}

def corner_warp(src, up_l=0.0, up_r=0.0, out_l=0.0, out_r=0.0):
    """lift / widen the mouth corners (+ a little cheek). Nothing above y~470."""
    mx, my = xx.copy(), yy.copy()
    for side, up, outw in ((-1, up_l, out_l), (1, up_r, out_r)):
        cx = CX + side * HALFW
        w = np.exp(-(((xx - cx) / 24.0) ** 2 + ((yy - (Y0 + 1)) / 28.0) ** 2))
        my = my + up * w
        mx = mx - side * outw * w
        wc = np.exp(-(((xx - (cx + side * 30)) / 52.0) ** 2 + ((yy - (Y0 - 18)) / 34.0) ** 2)) * s01((yy - 486) / 16.0)
        my = my + 0.45 * up * wc
    return cv2.remap(src, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)

FAMILIES = {
    "n": None,
    "s": dict(up_l=9.5, up_r=9.5, out_l=4.5, out_r=4.5),
    "w": dict(up_l=1.5, up_r=8.5, out_l=0.5, out_r=3.0),
}

# ---------------------------------------------------------------- eyes
def eyes_lids(base, close=0.0, wide=0.0, warm=0.0):
    map_x, map_y = xx.copy(), yy.copy()
    for e in EYES:
        ex = (xx - e["cx"]) / e["hw"]
        wx = 1 - s01((np.abs(ex) - 0.95) / 0.35)
        top_c = e["top"] + 15.0 * ex ** 2
        bot_c = e["bot"] - 4.0 * ex ** 2
        if close:
            s0 = top_c - 24.0
            L = top_c + (bot_c - top_c) * close
            band = (yy >= s0) & (yy <= L)
            srcy = s0 + (yy - s0) * (top_c - s0) / np.maximum(L - s0, 1)
            map_y = np.where(band, map_y * (1 - wx) + srcy * wx, map_y)
        if wide:
            cy = (e["top"] + e["bot"]) / 2
            wy = 1 - s01((np.abs(yy - cy) - 18) / 30.0)
            map_y = map_y - (yy - cy) * (1 - 1 / (1 + 0.16 * wide)) * wy * wx
    if warm:
        for e in EYES:
            ex = (xx - e["cx"]) / e["hw"]
            wx = 1 - s01((np.abs(ex) - 0.95) / 0.35)
            bot_c = e["bot"] - 4.0 * ex ** 2
            lo = bot_c + 13.0
            band = (yy >= bot_c - 2) & (yy <= lo)
            srcy = bot_c - 2 + (yy - (bot_c - 2)) * (lo - bot_c + 2 + 3.2 * warm) / (lo - bot_c + 2)
            srcy = lo - (lo - yy) * (lo - bot_c + 2) / (lo - bot_c + 2 - 5.5 * warm)
            map_y = np.where(band, map_y * (1 - wx) + srcy * wx, map_y)
    out = cv2.remap(base, map_x.astype(np.float32), map_y.astype(np.float32), cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    if close >= 0.95:
        for e in EYES:
            ex = (xx - e["cx"]) / e["hw"]
            lash_y = e["bot"] - 4.0 * ex ** 2 - 1.5
            lm = (np.abs(yy - lash_y) < 1.6) & (np.abs(ex) < 0.95)
            lm = cv2.GaussianBlur(lm.astype(np.float32), (0, 0), 1.0)
            out = out * (1 - 0.55 * lm[..., None]) + np.array([30, 28, 35], np.float32) * 0.55 * lm[..., None]
    return out

def disc(cx, cy, r, soft=1.2):
    d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    return np.clip((r - d) / soft + 0.5, 0, 1)

def opening_mask(e):
    pts = e["up"] + e["lo"]
    poly = np.array([[x * 16, y * 16] for x, y in pts], np.int32)
    m = np.zeros((H, W), np.float32)
    cv2.fillPoly(m, [poly], 1.0, lineType=cv2.LINE_AA, shift=4)
    return cv2.GaussianBlur(m, (0, 0), 0.7)

def gaze_img(src, dx, dy):
    out = src.copy()
    for e in IRIS:
        cx, cy = e["c"]; r = e["r"]
        om = opening_mask(e)
        d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        lum = src.mean(axis=2)
        cols = []
        for sgn in (-1, 1):
            m = (om > 0.95) & (d > r + 3) & (np.sign(xx - cx) == sgn)
            vals = src[m]
            if len(vals) > 20:
                l = vals.mean(axis=1)
                vals = vals[l >= np.percentile(l, 55)]
                cols.append(vals.mean(axis=0))
            else:
                cols.append(None)
        if cols[0] is None: cols[0] = cols[1]
        if cols[1] is None: cols[1] = cols[0]
        t = np.clip((xx - (cx - 45)) / 90.0, 0, 1)[..., None]
        plate = cols[0] * (1 - t) + cols[1] * t
        ux = np.array([p[0] for p in e["up"]], np.float32); uy = np.array([p[1] for p in e["up"]], np.float32)
        yup = np.interp(xx[0], ux, uy)
        dist = (yy - yup[None, :]).clip(0, None)
        plate = plate * (1 - 0.30 * np.exp(-dist / 6.0))[..., None]
        ar = om * disc(cx, cy, r + 2.6, 1.5)
        out = out * (1 - ar[..., None]) + plate * ar[..., None]
        M = np.float32([[1, 0, dx], [0, 1, dy]])
        spr = cv2.warpAffine(src, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
        aa = om * disc(cx + dx, cy + dy, r + 0.6, 1.2)
        out = out * (1 - aa[..., None]) + spr * aa[..., None]
        out = clean_sclera(out, e, om, cx + dx, cy + dy, r)
    return out

def clean_sclera(img, e, om, icx, icy, r):
    """v3e: make the eye white a clean natural off-white (keeps luminance shading), for every gaze.
    Only pixels inside the eye opening and outside the moved iris are touched; skin, lids and lashes stay."""
    b, g, rr = img[..., 0], img[..., 1], img[..., 2]
    lum = 0.114 * b + 0.587 * g + 0.299 * rr
    # sclera: inside opening, outside iris, not dark (lashes / pupil / lid line), not skin-toned red
    iris = disc(icx, icy, r + 1.2, 1.6)
    bright = s01((lum - 95.0) / 35.0)
    # skin / lid tones are strongly red vs blue; sclera is milder. fade out where R-B is very large and pixel is mid-tone
    rb = rr - b
    notskin = 1 - s01((rb - 70.0) / 30.0) * (1 - s01((lum - 120.0) / 40.0))
    m = np.clip(om * (1 - iris) * bright * notskin, 0, 1)
    m = cv2.GaussianBlur(m.astype(np.float32), (0, 0), 0.8) * np.clip(om * (1 - iris), 0, 1)
    # target off-white: neutral with a faint cool tint, luminance preserved but lifted slightly in the darker shaded edges
    L = np.clip(lum * 1.02 + 4.0, 0, 246)
    tgt = np.stack([np.clip(L * 1.0 + 3.0, 0, 255), np.clip(L * 0.995 + 1.0, 0, 255), L], axis=2)  # BGR: slight blue lift
    k = (0.88 * m)[..., None]
    return img * (1 - k) + tgt * k

GAZE = {"l": (-10, 0), "r": (10, 0), "u": (0, -5), "ul": (-9, -5), "ur": (9, -5)}
LIDS = {"half": dict(close=0.55), "wide": dict(wide=1.0), "low": dict(close=0.2), "warm": dict(warm=1.0)}

# ---------------------------------------------------------------- brows
def brow_warp(src, lift=(0.0, 0.0), inner_extra=(0.0, 0.0), squeeze=0.0):
    """lift>0 raises. inner_extra adds lift weighted towards the inner end."""
    mx, my = xx.copy(), yy.copy()
    for b, lf, ie in zip(BROWS, lift, inner_extra):
        t = (xx - b["cx"]) * b["inner"]                 # + towards the nose
        wxp = np.exp(-(t / 40.0) ** 2) if False else np.exp(-((xx - b["cx"]) / 46.0) ** 2)
        outer_ramp = s01((t + 42) / 40.0)               # fades at the outer end (hair)
        wyp = np.exp(-(((yy - b["cy"]) / 17.0) ** 2))
        wyp = np.maximum(wyp, 0.0)
        inner_w = np.clip((t + 10) / 40.0, 0, 1)
        amt = (lf + ie * inner_w) * wxp * outer_ramp * wyp
        my = my + amt
        mx = mx - squeeze * b["inner"] * wxp * outer_ramp * wyp * -1.0
    return cv2.remap(src, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)

BROWSETS = {
    "up":    dict(lift=(16.0, 16.0)),
    "frown": dict(lift=(-4.0, -4.0), inner_extra=(-8.0, -8.0), squeeze=2.5),
    "wry":   dict(lift=(16.0, -2.0)),
}

# ---------------------------------------------------------------- alpha masks / output
def ell(cx, cy, rx, ry, lo=0.6):
    d = np.sqrt(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2)
    return 1 - s01((d - lo) / (1.0 - lo))

def alpha_mouth():
    x0, y0, x1, y1 = MOUTH_BOX
    ax = s01((xx - x0) / 34.0) * s01((x1 - xx) / 34.0)
    ay = s01((yy - 480) / 30.0) * s01((y1 - yy) / 40.0)
    return ax * ay
def alpha_eyes():
    return np.maximum(ell(423, 347, 66, 40), ell(603, 345, 66, 40))
def alpha_brows():
    return np.maximum(ell(441, 300, 50, 30, 0.5), ell(583, 299, 50, 30, 0.5))

def small(f):
    return cv2.resize(np.clip(f, 0, 255).astype(np.uint8), (SIZE, SIZE), interpolation=cv2.INTER_AREA)
def box(b):
    return tuple(int(round(v * K)) for v in b)

WQ = [cv2.IMWRITE_WEBP_QUALITY, 88]
total = 0
def save_patch(name, frame, alpha, bx):
    global total
    b = box(bx)
    f = small(frame)[b[1]:b[3], b[0]:b[2]]
    a = cv2.resize(np.clip(alpha * 255, 0, 255).astype(np.uint8), (SIZE, SIZE), interpolation=cv2.INTER_AREA)[b[1]:b[3], b[0]:b[2]]
    cv2.imwrite(os.path.join(OUT, name), np.dstack([f, a]), WQ)
    total += os.path.getsize(os.path.join(OUT, name))

am, ae, ab = alpha_mouth(), alpha_eyes(), alpha_brows()
cv2.imwrite(os.path.join(OUT, "base.jpg"), small(img0), [cv2.IMWRITE_JPEG_QUALITY, 90])
total += os.path.getsize(os.path.join(OUT, "base.jpg"))
files = ["base.jpg"]
for fam, cw in FAMILIES.items():
    src = img0 if cw is None else corner_warp(img0, **cw)
    for v, p in VISEMES.items():
        nm = "m-%s-%s.webp" % (fam, v)
        save_patch(nm, mouth(src, **p), am, MOUTH_BOX); files.append(nm)
for g, (dx, dy) in list(GAZE.items()):
    gi = gaze_img(img0, dx, dy)
    save_patch("e-%s-open.webp" % g, gi, ae, EYE_BOX); files.append("e-%s-open.webp" % g)
    for l, p in LIDS.items():
        nm = "e-%s-%s.webp" % (g, l)
        save_patch(nm, eyes_lids(gi, **p), ae, EYE_BOX); files.append(nm)
for l, p in LIDS.items():
    nm = "e-c-%s.webp" % l
    save_patch(nm, eyes_lids(img0, **p), ae, EYE_BOX); files.append(nm)
save_patch("e-closed.webp", eyes_lids(img0, close=1.0), ae, EYE_BOX); files.append("e-closed.webp")
for n, p in BROWSETS.items():
    nm = "b-%s.webp" % n
    save_patch(nm, brow_warp(img0, **p), ab, BROW_BOX); files.append(nm)

meta = {"size": SIZE, "mouthBox": box(MOUTH_BOX), "eyeBox": box(EYE_BOX), "browBox": box(BROW_BOX),
        "visemes": list(VISEMES), "families": list(FAMILIES), "gaze": ["c"] + list(GAZE), "brows": list(BROWSETS),
        "files": files}
json.dump(meta, open(os.path.join(OUT, "frames.json"), "w"), indent=1)
print(len(files), "files", total, "bytes")
