"""Word / CSV 报告导出的行为契约。

批次 4 把 reporter 拆成 base / professional / plain 三个模块，
这里用真实 docx 生成验证拆分后两条报告路径仍可用。
"""
import io
import os
import sys
import zipfile

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.reporter import export_data_csv, export_report_word  # noqa: E402


def _df():
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-07-01 08:00", periods=6, freq="h"),
        "temperature": [30.0, 31.0, 32.0, 33.0, 34.0, 35.0],
        "humidity": [60, 61, 62, 63, 64, 65],
        "wind_speed": [3.0] * 6,
        "precipitation": [0.0] * 6,
        "pressure": [1000.0] * 6,
    })


WARNINGS = [{
    "type": "高温", "level": "橙色", "level_num": "Ⅱ级",
    "detail": "24h 内最高气温 ≥37℃", "icon": "[火]",
}]


def _document_xml(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        return zf.read("word/document.xml").decode("utf-8")


def test_csv_export_has_header_and_rows():
    text = export_data_csv(_df()).decode("utf-8-sig")
    assert "temperature" in text
    assert "2026-07-01" in text


def test_professional_report_contains_warning_section():
    blob = export_report_word(_df(), WARNINGS, 85.0, source="测试数据")
    assert blob and blob[:2] == b"PK"
    xml = _document_xml(blob)
    assert "高温" in xml
    assert "Ⅱ级" in xml
    detail = "站点 001，观测截至 2001-07-01 23:00，" + "有效观测资料，" * 10 + "日最高气温 39℃"
    full = export_report_word(_df(), [dict(WARNINGS[0], detail=detail)], 85.0, source="测试数据")
    assert _document_xml(full).count(detail) == 1


def test_professional_report_keeps_rows_intact_and_repeats_only_data_headers():
    from docx import Document
    from docx.oxml.ns import qn

    doc = Document(io.BytesIO(export_report_word(_df(), WARNINGS, 85.0, source="测试数据")))
    assert len(doc.tables) >= 2
    for n, table in enumerate(doc.tables):
        for i, row in enumerate(table.rows):
            props = row._tr.trPr
            assert props.find(qn("w:cantSplit")) is not None
            assert (props.find(qn("w:tblHeader")) is not None) == (n > 0 and i == 0)
    toc = [p for p in doc.paragraphs if p.text.strip().startswith("•")]
    assert len(toc) > 1 and all(p.paragraph_format.keep_with_next for p in toc[:-1])
    assert not toc[-1].paragraph_format.keep_with_next


def test_plain_report_generates_docx():
    blob = export_report_word(_df(), WARNINGS, 85.0, source="测试数据",
                              plain_language=True)
    assert blob and blob[:2] == b"PK"
    assert len(blob) > 4000


def test_csv_export_prefixes_formula_like_cells():
    """SEC-36：公式注入清洗要覆盖前导空白/制表符后的危险前缀。"""
    df = pd.DataFrame({
        "note": ["=1+1", " =2+2", "\t=3+3", "normal"],
    })
    text = export_data_csv(df).decode("utf-8-sig")
    assert text.count("'") == 3


def test_report_without_data_still_returns_docx():
    blob = export_report_word(pd.DataFrame(), [], 0.0, source="")
    assert blob and blob[:2] == b"PK"


def test_professional_toc_matches_continuous_body_sections():
    from docx import Document

    cases = [
        (None, _df(), [], None, None, ["报告说明", "数值预报概况", "技术说明"]),
        (_df(), None, [], None, None, ["报告说明", "观测数据统计摘要", "技术说明"]),
        (_df(), _df(), WARNINGS, None, {"clothing": {"level": "夏装"}},
         ["报告说明", "观测数据统计摘要", "观测时段事件回顾", "数值预报概况",
          "生活出行指南", "技术说明"]),
        (_df(), _df(), WARNINGS, {"warnings": WARNINGS}, {"clothing": {"level": "夏装"}},
         ["报告说明", "观测数据统计摘要", "观测时段事件回顾", "数值预报概况",
          "生活出行指南", "技术说明", "预报时段防御建议"]),
        (None, None, [], None, None, ["报告说明", "技术说明"]),
    ]
    for obs, forecast, warnings, analysis, life, names in cases:
        blob = export_report_word(obs, warnings, 0, forecast_df=forecast, forecast_analysis=analysis, life_indices=life)
        doc = Document(io.BytesIO(blob))
        expected = [f"{number}、{name}" for number, name in zip("一二三四五六七", names)]
        first_body = next(i for i, p in enumerate(doc.paragraphs)
                          if p.style.name == "Heading 1" and "、" in p.text)
        toc = [p.text.strip().removeprefix("•").strip() for p in doc.paragraphs[:first_body]
               if p.text.strip().startswith("•")]
        headings = [p.text for p in doc.paragraphs
                    if p.style.name == "Heading 1" and "、" in p.text]
        assert toc == headings == expected


def test_professional_forecast_tables_keep_rows_with_optional_fields_absent():
    from docx import Document

    forecast = _df().rename(columns={"temperature": "temperature_2m"})
    forecast = forecast.drop(columns=["humidity"])
    forecast.loc[0, "precipitation"] = 1.2
    forecast.loc[0, "wind_speed"] = 6.1
    next_day = forecast.iloc[[0]].copy()
    next_day["timestamp"] += pd.Timedelta(days=1)
    next_day["wind_speed"] = 8.1
    forecast = pd.concat([forecast, next_day], ignore_index=True)
    blob = export_report_word(None, [], 0, forecast_df=forecast)
    doc = Document(io.BytesIO(blob))
    tables = {tuple(c.text for c in table.rows[0].cells): table for table in doc.tables}
    hourly = tables[("时间", "气温(℃)", "体感(℃)", "湿度")]
    assert len(hourly.rows) == 7
    assert [c.text for c in hourly.rows[1].cells] == ["08:00", "30.0", "—", "—"]
    rain = tables[("时间", "降水量(mm)", "概率")]
    assert [c.text for c in rain.rows[1].cells] == ["07-01 08:00", "1.2", "—"]
    assert rain.cell(2, 0).text == "07-02 08:00"
    wind = tables[("时间", "风速(m/s)", "风力等级")]
    assert [c.text for c in wind.rows[1].cells] == ["07-02 08:00", "8.1", "清风"]
    assert [c.text for c in wind.rows[2].cells] == ["07-01 08:00", "6.1", "和风"]


def test_professional_observation_daily_table_is_present():
    from docx import Document

    doc = Document(io.BytesIO(export_report_word(_df(), [], 0)))
    daily = next(table for table in doc.tables if table.cell(0, 0).text == "日期")
    assert len(daily.rows) == 2
    assert daily.cell(1, 0).text == "2026-07-01"
    assert daily.cell(1, 1).text == "32.5/35.0/30.0"


if __name__ == "__main__":
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            _fn()
            print("PASS", _name)
