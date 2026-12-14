import sys, re
src, out = sys.argv[1:3]   # usage: patch_main_routes.py main.py main.py  (adds the manifest + icon routes)
import os
icon = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'icon192.b64')).read().strip()
s = open(src, encoding='utf-8').read()
anchor = '@app.route("/")\ndef index():'
assert s.count(anchor) == 1
wrapped = '\n'.join('    "%s"' % icon[i:i+96] for i in range(0, len(icon), 96))
block = '''_HOLLY_ICON_B64 = (
%s
)


@app.route("/manifest.webmanifest")
def web_manifest():
    """Web app manifest so Holly can be added to a home screen as a full-screen app."""
    from flask import url_for
    root = url_for("index")
    resp = jsonify({
        "name": "Holly",
        "short_name": "Holly",
        "start_url": root,
        "scope": root,
        "display": "fullscreen",
        "display_override": ["fullscreen", "standalone"],
        "background_color": "#000000",
        "theme_color": "#000000",
        "icons": [{"src": url_for("holly_icon"), "sizes": "192x192", "type": "image/png", "purpose": "any"}],
    })
    resp.mimetype = "application/manifest+json"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/holly-icon.png")
def holly_icon():
    import base64 as _b64
    resp = Response(_b64.b64decode(_HOLLY_ICON_B64), mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


''' % wrapped
s = s.replace(anchor, block + anchor)
open(out, 'w', encoding='utf-8').write(s)
print('ok', len(s))
