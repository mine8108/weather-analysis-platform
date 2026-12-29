"""Build a standalone ASGI release. Run with python tools/package_web.py."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]

# Include lazy imports for report generation, model polling, ERA5, and Plotly figures.
# Do not copy entire folders: local uploads, credentials, and jobs can live beside code.
MODULES = """
    __init__ ai_report_model analysis_service analyzer aqi chart_core chart_theme
    city_catalog city_landmarks codec data_quality dataset design_tokens era5_guide
    era5_script_pack era5_variables forecast_context gfs_cache manual observation_io observation_validity observations
    reporter supabase_backend verify vision_service vision_transport visualizer
    warn_rules weather_view_model weather_scenes
    nwp/__init__ nwp/calc nwp/contract nwp/figures nwp/presentation nwp/time_window
    report/__init__ report/base report/plain report/preview report/professional
""".split()
API = "__init__ accounts core forecast forecast_air main observations vision weather_sources".split()
WEB = """
    index.html style.css app.js common.js workspace.js
    observations.js observations.css forecast.js forecast.css city-wall.js city-wall.css weather-effects.js vision.js vision.css
    era5-guide.html era5-guide.css era5-guide.pdf era5-example.csv
    fonts/noto-sans-sc-ui.woff2 fonts/OFL.txt
""".split()
ART = """
    brand-cloud.png cloud-layer.webp rain-layer.webp snow-layer.webp cities.webp sky.webp
    cloudy.jpg fog.jpg night.jpg overcast.jpg partly-cloudy.jpg
    rain.jpg snow.jpg sunny.jpg thunder.jpg
""".split()


def source(relative: str) -> Path:
    path = ROOT / relative
    if not path.is_file() or path.resolve() != path:
        raise ValueError(f"Missing or linked release source: {relative}")
    return path


def manifest() -> dict[str, Path]:
    catalog = "assets/landmarks/catalog.json"
    entries = json.loads(source(catalog).read_text(encoding="utf-8"))["cities"]
    assets = {item["asset"] for item in entries}
    if not assets or not all(re.fullmatch(r"[a-z-]+\.webp", name) for name in assets):
        raise ValueError("Invalid landmark catalog")
    scenes = "assets/landmarks/scenes.json"
    versions = json.loads(source(scenes).read_text(encoding="utf-8"))
    artwork = []
    for key, entry in versions.items():
        for field, folder, ext in (("cards", "cards", "webp"), ("avif", "cards", "avif"),
                                   ("scenes", "scenes", "webp")):
            digest = entry[field]
            if not re.fullmatch(r"[a-z-]+", key) or not re.fullmatch(r"[0-9a-f]{12}", digest):
                raise ValueError("Invalid scene metadata")
            path = f"static/weather/art/{folder}/{key}.{digest}.{ext}"
            if not hashlib.sha256(source(path).read_bytes()).hexdigest().startswith(digest):
                raise ValueError(f"Scene content changed without updating its version: {key}")
            artwork.append(path)
    paths = [
        scenes, "assets/landmarks/places.json", *artwork,
        "LICENSE", "runtime.txt", "constraints.txt", "config.py", "utils.py", catalog,
        "docs/用户使用手册.md", "docs/独立工作台部署与回退.md", "docs/云端数据集版本迁移与验收.md",
        "templates/data_template.csv",
        "modules/ui/weather_frontend/weather.js", "modules/ui/weather_frontend/weather.css",
        *(f"api/{name}.py" for name in API),
        *(f"modules/{name}.py" for name in MODULES),
        *(f"web/{name}" for name in WEB),
        *(f"static/weather/{name}" for name in ART),
        *(f"static/weather/landmarks/{name}" for name in assets),
    ]
    return {**{name: source(name) for name in paths}, "requirements.txt": source("requirements-web.txt")}


def package(output: Path) -> None:
    if output.suffix.lower() != ".zip" or output.is_symlink():
        raise ValueError("Output must be a regular .zip file")
    files = manifest()
    archive = io.BytesIO()
    # Keep ordering, file permissions and timestamps independent of the build host.
    with ZipFile(archive, "w") as bundle:
        for name, path in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            bundle.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED, compresslevel=9)
    data = archive.getvalue()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)
    print(f"{output.resolve()} ({len(files)} files, {len(data):,} bytes)")
    print(f"SHA256 {hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "weather-web.zip")
    package(parser.parse_args().output)
