#!/usr/bin/env python3
"""Contact sheets that composite the shipped WebP patches the way the runtime does."""
import json, os, sys
import numpy as np, cv2
D = sys.argv[1] if len(sys.argv) > 1 else "frames"
OUTP = sys.argv[2] if len(sys.argv) > 2 else "."
meta = json.load(open(os.path.join(D, "frames.json")))
base = cv2.imread(os.path.join(D, "base.jpg")).astype(np.float32)
def patch(name):
    return cv2.imread(os.path.join(D, name), cv2.IMREAD_UNCHANGED)
def put(canvas, name, box, alpha=1.0):
    p = patch(name)
    x0, y0, x1, y1 = box
    a = (p[..., 3:4].astype(np.float32) / 255.0) * alpha
    canvas[y0:y1, x0:x1] = canvas[y0:y1, x0:x1] * (1 - a) + p[..., :3].astype(np.float32) * a
def face(fam="n", vis="rest", gaze="c", lid="open", brow=None, bw=1.0, mw=1.0):
    c = base.copy()
    for b, w in ([(brow, bw)] if brow else []):
        put(c, "b-%s.webp" % b, meta["browBox"], w)
    if lid == "closed":
        put(c, "e-closed.webp", meta["eyeBox"])
    elif gaze != "c" or lid != "open":
        put(c, "e-%s-%s.webp" % (gaze, lid), meta["eyeBox"])
    if not (fam == "n" and vis == "rest"):
        put(c, "m-%s-%s.webp" % (fam, vis), meta["mouthBox"], mw)
    return c
def crop(c, label, box=(150, 140, 570, 520)):
    t = c[box[1]:box[3], box[0]:box[2]].clip(0, 255).astype(np.uint8).copy()
    cv2.putText(t, label, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    return t
def sheet(tiles, cols, path):
    while len(tiles) % cols: tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]
    cv2.imwrite(path, np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 88])
# 1 expressions + eye states
t = []
t.append(crop(face(), "neutral"))
t.append(crop(face("s", "smile"), "gentle smile"))
t.append(crop(face(brow="up", lid="wide"), "brows up"))
t.append(crop(face(brow="frown", lid="half", gaze="ur"), "thinking: frown + glance"))
t.append(crop(face("w", "smile", brow="wry"), "wry half-smile"))
t.append(crop(face("s", "ee", brow="up", bw=0.5), "speaking, smile + brows"))
for g in ["l", "r", "u", "ul", "ur"]:
    t.append(crop(face(gaze=g), "gaze " + g))
t.append(crop(face(lid="half"), "lids half"))
t.append(crop(face(lid="closed"), "blink closed"))
t.append(crop(face(lid="wide"), "lids wide"))
sheet(t, 4, os.path.join(OUTP, "contact-sheet-expressions.jpg"))
# 2 visemes, neutral family, tight mouth crop
vt = []
for v in meta["visemes"]:
    vt.append(crop(face("n", v), v, (300, 280, 560, 480)))
sheet(vt, 4, os.path.join(OUTP, "contact-sheet-mouths.jpg"))
# 3 big zoom of 4 mouths for seam inspection
zt = []
for v in ["ah", "oh", "ee", "eh"]:
    c = crop(face("n", v), v, (340, 330, 520, 450))
    zt.append(cv2.resize(c, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
sheet(zt, 2, os.path.join(OUTP, "zoom-mouths.jpg"))
