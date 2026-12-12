"""Exercise the production observation routes with isolated, offline sessions."""
from io import BytesIO
from zipfile import ZipFile

import pandas as pd
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from api.core import Session
from api.observations import routes

ROOT = "/api/observations/"


@pytest.fixture
def client():
    app = Starlette(routes=routes)
    isolated = Session(offline=True)

    async def bind(request, call_next):
        request.state.session = isolated
        return await call_next(request)

    from starlette.middleware.base import BaseHTTPMiddleware
    app.add_middleware(BaseHTTPMiddleware, dispatch=bind)
    with TestClient(app) as test:
        yield test


def test_import_range_charts_and_exact_word_preview(client):
    df = pd.DataFrame({
        "timestamp": [*pd.date_range("2026-01-01", periods=23, freq="h"),
                      pd.Timestamp("2026-01-01 23:59:59.500"), pd.Timestamp("2026-01-02")],
        "temperature": [35.] * 24 + [5.], "pressure": range(990, 1015),
        "wind_speed": 2., "wind_direction": 270., "station_id": "001",
        "precipitation": 0.1, "pm25": 15., "humidity": 50.,
    })
    upload = client.post(ROOT + "import", files={"file": ("test.csv", df.to_csv(index=False).encode())})
    assert upload.status_code == 200 and upload.json()["preview"][0]["station_id"] == "001"
    span = {"range": ["2026-01-01", "2026-01-01"]}
    for mode in ("dashboard", "wind", "relation", "stats", "hist", "air", "dual"):
        view = client.post(ROOT + "charts", json=dict(span, mode=mode)).json()
        assert view["rows"] == 24 and (view["figures"] or view["tables"]), mode
    for style in ("professional", "plain"):
        preview = client.post(ROOT + "export", json=dict(span, action="preview", style=style)).json()
        assert preview["obsRows"] == 24 and preview["preview"]
        word = client.post(ROOT + "export", json={"action": "word", "token": preview["token"]})
        from modules.report.preview import preview_html
        assert preview_html(word.content) == preview["preview"]
    csv = client.post(ROOT + "export", json=dict(span, action="observations"))
    assert len(pd.read_csv(BytesIO(csv.content))) == 24
    assert client.post(ROOT + "thresholds", json={"thunder": {"hours": 0}}).status_code == 400
    assert client.post(ROOT + "export", json={"action": "word", "token": "wrong"}).status_code == 400


def test_era5_selected_time_levels_and_generated_pack(client):
    from modules.era5_guide import LAND, PRESSURE, MONTHLY
    catalog = client.get(ROOT + "era5").json()
    assert len(catalog["times"]) == 24 and len(catalog["levels"]) == 37
    assert catalog["products"][PRESSURE]["years"][0] == 1940
    form = dict(product=PRESSURE, variables=["relative_humidity", "specific_cloud_ice_water_content"],
                levels=["500", "850"], years=["1941"], months=["2"], days=["28", "29"],
                times=["06:00", "18:00"], area=[29, 115, 28, 116])
    result = client.post(ROOT + "era5", json=form).json()
    assert result["count"] == 8 and result["batches"] == 1
    archive = client.post(ROOT + "era5", json=dict(form, zip=True))
    with ZipFile(BytesIO(archive.content)) as pack:
        ns = {"__name__": "_era5_test"}
        exec(compile(pack.read("era5_download.py"), "era5_download.py", "exec"), ns)
    params, = ns["REQUESTS"]
    assert params["year"] == ["1941"] and params["month"] == ["02"] and params["day"] == ["28"]
    assert params["time"] == form["times"] and params["pressure_level"] == form["levels"]
    assert ns["SHORT_NAMES"]["ciwc"] == "specific_cloud_ice_water_content"
    for error in ({"times": ["01:30"]}, {"levels": ["999"]}, {"days": ["29"]},
                  {"product": MONTHLY, "variables": ["2m_temperature"]},
                  {"product": LAND, "variables": ["2m_temperature"]}):
        assert client.post(ROOT + "era5", json={**form, **error}).status_code == 400


def test_manual_merge_era_and_quota(client):
    data = {"kind": "manual", "append": True, "rows": [{"timestamp": "2026-01-01", "temperature": 15}]}
    for _ in range(2):
        assert client.post(ROOT + "import", json=data).json()["rows"] == 1
    params = {"kind": "both", "start": "2026-01-01", "end": "2026-01-03", "lat": 28, "lon": 115}
    assert client.post(ROOT + "import", json=params).status_code == 503
    assert client.get(ROOT + "quality").json()["rows"] == 1
    spec = next(iter(client.get(ROOT + "era5").json()["presets"].values()))
    body = dict(spec, years=["2024"], months=["1"], area=[41, 115, 39, 118], zip=True)
    out = client.post(ROOT + "era5", json=body)
    assert "era5_download.py" in ZipFile(BytesIO(out.content)).namelist()
    body["variables"] = ["unknown"]
    assert client.post(ROOT + "era5", json=body).status_code == 400


@pytest.mark.parametrize("column,rows", [
    ("__sequence__", "station_id,temperature\n" + "001,42\n" * 24),
    (None, "station_id,time,temperature\n" + "".join(f"001,{hour:02}:00,42\n" for hour in range(24))),
    (None, "station_id,time,temperature\n" + "".join(f"001,{hour:02}00,42\n" for hour in range(24))),
])
def test_synthetic_time_survives_cloud_manual_and_codec(column, rows):
    from starlette.exceptions import HTTPException
    from api.observations import parse_file, _import, _analyze
    from api.forecast import _paired_frame
    from api.vision import _append
    from modules import dataset

    original, _ = parse_file(rows.encode(), "demo.csv", column)
    assert original.timestamp.dt.hour.tolist() == list(range(24))
    saved = dataset.to_text(original)
    session = Session(offline=True)
    session.adopt(dataset.from_text(saved).df, "cloud")

    def check():
        assert dataset.time_note(session.df)
        assert not _analyze(session, session.df)["warnings"]
        with pytest.raises(HTTPException, match="真实时间"):
            _paired_frame(session.df, "001", "观测")

    check()
    _import(session, {"kind": "manual", "append": True,
                      "rows": [{"timestamp": "2020-01-01T00:00", "temperature": 18, "station_id": "002"}]})
    check()
    session.state["codec"] = dict(id="case", type="METAR", canAdd=True,
                                  values=dict(timestamp="2020-01-01T01:00", station_id="002", temperature=20))
    _append(session, {"id": "case"})
    check()
    _import(session, {"kind": "manual", "append": False,
                      "rows": [{"timestamp": "2020-01-01T00:00", "temperature": 18}]})
    assert not dataset.time_note(session.df)
    assert "synthetic_time" not in dataset.to_text(session.df)
