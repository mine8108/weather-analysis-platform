"""Rebuild the optional Noto Sans SC web subset. The deployed site needs no font tools.

Install fonttools[woff] in a build environment. Pass the local NotoSansSC[wght].ttf
from https://github.com/google/fonts/tree/main/ofl/notosanssc as the only argument.
The font and its bundled license web/fonts/OFL.txt are distributed under the OFL.
"""
from hashlib import sha256
from pathlib import Path
import sys

from fontTools import subset
from fontTools.ttLib import TTFont
from package_web import API, MODULES, ROOT, WEB

SOURCE_SHA256 = "a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da"


def build(source):
    if sha256(source.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise ValueError("Check the Noto Sans SC version and license before updating the font.")
    paths = [
        "config.py", "utils.py", "docs/用户使用手册.md", "assets/landmarks/catalog.json",
        "modules/ui/weather_frontend/weather.js", "modules/ui/weather_frontend/weather.css",
        *(f"api/{name}.py" for name in API),
        *(f"modules/{name}.py" for name in MODULES),
        *(f"web/{name}" for name in WEB if name.endswith((".js", ".html", ".css"))),
    ]
    used = set(range(32, 127))
    for name in paths:
        used.update(map(ord, (ROOT / name).read_text(encoding="utf-8-sig")))
    options = subset.Options()
    options.name_IDs += [13, 14]  # Preserve OFL data in addition to the accompanying text.
    options.hinting = False
    font = TTFont(source, recalcTimestamp=False)
    worker = subset.Subsetter(options=options)
    worker.populate(unicodes=sorted(used))
    worker.subset(font)
    font.flavor = "woff2"
    target = ROOT / "web/fonts/noto-sans-sc-ui.woff2"
    font.save(target)
    print(f"{target.name}: {len(font.getBestCmap())} characters, {target.stat().st_size} bytes")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
