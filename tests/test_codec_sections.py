"""A trend cannot change a measured value, including after the API appends a row."""
from datetime import datetime, timezone

import pandas as pd
import pytest
from starlette.exceptions import HTTPException

from api import vision
from api.core import Session
from modules.codec import decode_metar, decode_synop

REF = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
BASE = "METAR ZBAA 290800Z 18005MPS 9999 SCT030 24/12 Q1018"
SYNOP = "AAXX 29081 54511 11580 81805 1//// 2//// 30180 60001 70000"


@pytest.mark.parametrize("marker", ["TEMPO", "BECMG", "RMK", "INTER", "NOSIG", "PROB30", "PROB40"])
def test_metar_only_uses_observed_groups(marker):
    before, after = {}, {}
    expected, _ = decode_metar(BASE, REF, provenance=before)
    result, errors = decode_metar(BASE + " " + marker + " 27015MPS 1000 TSRA BKN010CB 10/05 Q1000=",
                                  REF, provenance=after)
    assert not errors and result == expected
    assert before == after and after["wind_speed"]["token"] == "18005MPS"
    assert result["wind_speed"] == 5 and result["visibility"] == 9.999


@pytest.mark.parametrize("marker", ["222//", "22200", "333", "444", "555"])
def test_missing_synop_observation_remains_missing(marker):
    raw = SYNOP + " " + marker + " 10345 20110 30001 60102 79504"
    result = vision._decode({"type": "SYNOP", "raw": raw})
    assert result["extension"].startswith(marker)
    assert not ({"temperature", "dewpoint"} & result["values"].keys())
    assert result["values"]["weather_code"] == 0
    assert result["values"]["precipitation"] == 0
    assert not ({"temperature", "dewpoint"} & result["sources"].keys())


def test_synop_header_that_resembles_a_section_and_relative_humidity_group():
    values, errors = decode_synop("AAXX 22201 22211 22280 22205 10125 29080 333 20311=", REF)
    assert not errors and values["station_id"] == "22211" and values["temperature"] == 12.5
    assert values["wind_direction"] == 220 and "dewpoint" not in values


def test_codec_append_status_is_scoped_to_the_current_data():
    session = Session("local", offline=True)
    report = vision._decode({"type": "METAR", "raw": BASE + " TEMPO 27015MPS 1000 TSRA BKN010CB"})
    session.state["codec"] = report
    payload = {"id": report["id"]}
    assert not vision._codec_view(session)["added"]
    vision._append(session, payload)
    assert session.df.iloc[0].wind_speed == 5 and session.df.iloc[0].timestamp.hour == 16
    assert vision._codec_view(session)["added"]
    same_key = session.df.assign(wind_speed=6)
    session.adopt(same_key, "同站同一时次的其他资料")
    assert vision._codec_view(session)["duplicate"] and not vision._codec_view(session)["added"]
    with pytest.raises(HTTPException, match="同一站点"):
        vision._append(session, payload)
    session.adopt(pd.DataFrame([dict(station_id="001", timestamp=pd.Timestamp("2026-01-01"))]), "切换站点")
    assert not vision._codec_view(session)["duplicate"] and not vision._codec_view(session)["added"]
    assert vision._append(session, payload)["rows"] == 2
    session.df = None
    assert not vision._codec_view(session)["added"]
    assert vision._append(session, payload)["rows"] == 1


def test_surface_report_cannot_overwrite_upper_air_or_land_in_a_changed_workspace():
    session = Session(offline=True)
    result = vision._decode({"type": "METAR", "raw": BASE})
    session.state["codec"] = result
    from modules.dataset import canonicalize
    upper = canonicalize(pd.DataFrame([result["values"]])).assign(temperature=-46, pressure_level_hpa=300)
    session.adopt(upper, "同站同时的高空记录")
    assert not vision._codec_view(session)["duplicate"]
    with pytest.raises(HTTPException, match="变更"):
        vision._append(session, {"id": result["id"], "expectedRevision": 0})
    assert len(session.df) == 1
    assert vision._append(session, {"id": result["id"], "expectedRevision": session.revision})["rows"] == 2
    assert list(session.df.temperature) == [-46, 24]
