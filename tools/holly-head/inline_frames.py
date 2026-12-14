#!/usr/bin/env python3
"""Make an overlay copy of templates/index.html with the head frames inlined.

The Holly containers bind-mount single files (index.html, style.css, ...), so a
new static/holly-head/ folder is not visible inside a running container until it
is recreated with an extra mount. This writes a self-contained index.html that
carries the frames as data: URIs, for overlay deployments.

usage: inline_frames.py templates/index.html static/holly-head OUT.html
"""
import base64, json, os, sys

src, frames, out = sys.argv[1:4]
html = open(src, encoding="utf-8").read()
marker = "<!-- HOLLY_HEAD_INLINE -->"
assert html.count(marker) == 1, "marker missing"
meta = json.load(open(os.path.join(frames, "frames.json")))
inline = {}
for name in meta["files"]:
    mime = "image/jpeg" if name.endswith(".jpg") else "image/webp"
    with open(os.path.join(frames, name), "rb") as fh:
        inline[name] = "data:%s;base64," % mime + base64.b64encode(fh.read()).decode()
html = html.replace(marker, "<script>window.HOLLY_HEAD_INLINE = " + json.dumps(inline) + ";<" + "/script>")
with open(out, "w", encoding="utf-8") as fh:
    fh.write(html)
print(out, len(html), "bytes,", len(inline), "frames")
