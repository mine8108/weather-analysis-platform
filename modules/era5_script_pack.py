"""ERA5 脚本包交付：把合法请求体渲染成可在本机运行的六文件 ZIP。

设计依据：`docs/superpowers/specs/2026-09-13-chart-reader-and-era5-delivery-design.md`
第 5.4.2 / 5.4.3 节与附录 A（对 Copernicus CDS API 的在线实测结论）。

本模块只依赖标准库（`io` / `zipfile` / `textwrap` / `json` / `datetime`），
永不 import `cdsapi` / `xarray` / `netCDF4` / `streamlit` / `pandas`：
生成的脚本正文以字符串模板存放，重依赖只在用户本机运行时才需要。

对外接口：

- :func:`render_script` — 生成 `era5_download.py`
- :func:`render_readme` — 生成 `README.txt`
- :func:`render_cdsapirc_example` — 生成 `.cdsapirc.example`
- :func:`render_requirements` — 生成 `requirements.txt`
- :func:`render_bat` / :func:`render_sh` — 生成可选的批处理加速器
- :func:`build_era5_zip` — 打包为 ZIP 字节串
"""

import io
import json
import math
import textwrap
import zipfile
from datetime import datetime

__all__ = [
    "render_script",
    "render_readme",
    "render_cdsapirc_example",
    "render_requirements",
    "render_bat",
    "render_sh",
    "build_era5_zip",
]


# --------------------------------------------------------------------------
# 请求体归一化
# --------------------------------------------------------------------------

def _clean_payload(payload):
    """校验并归一化请求体，返回新字典。

    - `format` 键在 2024-09 迁移后已废弃（四个数据集均返回 HTTP 422），
      出现即视为调用方违约，直接报错而不是静默丢弃；
    - 缺少 `data_format` 时服务端会**静默返回 GRIB**，故补齐默认值；
    - 缺少 `download_format` 时服务端默认 `unarchived`，同样补齐。
    """
    if not isinstance(payload, dict):
        raise TypeError("payload 必须是 dict，实际为 %s" % type(payload).__name__)
    if "format" in payload:
        raise ValueError("payload 含已废弃的 format 键；"
                         "请改用 data_format（grib/netcdf）与 download_format"
                         "（zip/unarchived）")
    clean = dict(payload)
    clean.setdefault("data_format", "netcdf")
    clean.setdefault("download_format", "unarchived")
    return clean


def _py_literal(value, level=0):
    """把请求体渲染成合法、可读、缩进良好的 Python 字面量。

    不使用 JSON 是因为 JSON 的 true/false/null 不是合法的 Python 字面量；
    字符串一律用 `json.dumps` 转义，保证中文与引号安全。
    """
    pad = "    " * level
    inner = "    " * (level + 1)
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = [
            "%s%s: %s" % (inner, json.dumps(key, ensure_ascii=False),
                          _py_literal(item, level + 1))
            for key, item in value.items()
        ]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        scalar = all(isinstance(item, (str, int, float, bool)) or item is None
                     for item in value)
        if scalar and len(value) <= 6:
            return "[" + ", ".join(_py_literal(item, level) for item in value) + "]"
        items = ["%s%s" % (inner, _py_literal(item, level + 1)) for item in value]
        return "[\n" + ",\n".join(items) + "\n" + pad + "]"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "True" if value else "False"
    if value is None:
        return "None"
    if isinstance(value, float):
        # 安全修复（SEC-38）：NaN/Inf 会生成 nan/inf 名称，脚本运行时 NameError
        if not math.isfinite(value):
            raise ValueError("payload 含 NaN/Inf，无法生成可执行脚本")
        return repr(value)
    if isinstance(value, int):
        return repr(value)
    return json.dumps(str(value), ensure_ascii=False)


# --------------------------------------------------------------------------
# 生成脚本正文
# --------------------------------------------------------------------------

_SCRIPT_TEMPLATE = textwrap.dedent('''\
    #!/usr/bin/env python3
    """ERA5 数据下载脚本（由气象网站 ERA5 引导页生成）。

    用法：先手工打开终端，然后执行

        python era5_download.py

    凭证只从本机 ~/.cdsapirc 读取，本脚本不接受任何命令行密钥参数。
    PARAMS 记录页面选择，REQUESTS 是按有效日期和字段上限拆分的实际请求。
    """

    import math
    import os
    import zipfile

    PARAMS = @@PARAMS@@

    DATASET = @@DATASET@@
    REQUESTS = @@REQUESTS@@
    SHORT_NAMES = @@SHORT_NAMES@@
    PARAM_IDS = @@PARAM_IDS@@
    INVARIANTS = @@INVARIANTS@@
    CATEGORIES = @@CATEGORIES@@
    DIRECTION_FIELDS = @@DIRECTION_FIELDS@@
    CDS_API_URL = "https://cds.climate.copernicus.eu/api"
    DATASET_PAGE = "https://cds.climate.copernicus.eu/datasets/" + DATASET
    CDS_RC_PATH = os.path.join(os.path.expanduser("~"), ".cdsapirc")

    # =====================================================================
    # 单位换算（纯函数，可离线校验）
    # =====================================================================

    def k_to_c(v):
        """开尔文 → 摄氏度。"""
        return v - 273.15


    def m_to_mm(v):
        """米 → 毫米（降水等累计量）。"""
        return v * 1000.0


    def pa_to_hpa(v):
        """帕 → 百帕。"""
        return v / 100.0


    def frac_to_pct(v):
        """0–1 比例 → 百分数。"""
        return v * 100.0


    def geopotential_to_height(v):
        """位势 → 位势高度（标准重力加速度 9.80665 m/s²）。"""
        return v / 9.80665


    def uv_to_speed_dir(u, v):
        """u/v 分量 → (风速, 气象风向)。

        气象风向指风**来自**的方位：正北为 0°，顺时针增大。
        """
        speed = math.hypot(u, v)
        direction = (270.0 - math.degrees(math.atan2(v, u))) % 360.0
        return speed, direction


    # =====================================================================
    # CSV 列名映射与换算表（与气象网站「数据导入」Tab 的字段一致）
    # =====================================================================

    CSV_COLUMN_NAMES = {
        "2m_temperature": "temperature",
        "2m_dewpoint_temperature": "dewpoint",
        "skin_temperature": "skin_temperature",
        "surface_pressure": "pressure",
        "mean_sea_level_pressure": "mslp",
        "total_precipitation": "precipitation",
        "total_cloud_cover": "cloud_cover",
        "cloud_cover": "cloud_cover",
        "snow_depth": "snow_depth",
        "relative_humidity": "humidity",
        "geopotential": "geopotential_height",
    }

    SCALE_BY_VARIABLE = {
        "2m_temperature": "K2C",
        "2m_dewpoint_temperature": "K2C",
        "skin_temperature": "K2C",
        "soil_temperature_level_1": "K2C",
        "temperature": "K2C",
        "surface_pressure": "PA2HPA",
        "mean_sea_level_pressure": "PA2HPA",
        "total_precipitation": "M2MM",
        "potential_evaporation": "M2MM",
        "total_cloud_cover": "FRAC2TENTHS",
        "cloud_cover": "FRAC2TENTHS",
        "geopotential": "GEOPOT2HEIGHT",
    }

    SCALE_BY_VARIABLE.update(@@SCALES@@)

    WIND_PAIRS = (
        ("100m_u_component_of_wind", "100m_v_component_of_wind"),
        ("10m_u_component_of_wind", "10m_v_component_of_wind"),
        ("u_component_of_wind", "v_component_of_wind"),
    )

    PREFERRED_COLUMNS = (
        "timestamp", "temperature", "dewpoint", "skin_temperature",
        "pressure", "mslp", "precipitation", "humidity", "cloud_cover",
        "snow_depth", "wind_speed", "wind_direction", "geopotential_height",
    )


    def csv_column_name(variable):
        """ERA5 变量名 → CSV 列名；未列入映射表的变量保留原名。"""
        return CSV_COLUMN_NAMES.get(variable, variable)


    def convert_value(variable, value):
        """按变量名应用单位换算；无换算的变量原样返回。"""
        if value is None:
            return value
        scale = SCALE_BY_VARIABLE.get(variable)
        if scale == "K2C":
            return k_to_c(value)
        if scale == "M2MM":
            return m_to_mm(value)
        if scale == "PA2HPA":
            return pa_to_hpa(value)
        if scale == "FRAC2TENTHS":
            return value * 10.0
        if scale == "FRAC2PCT":
            return frac_to_pct(value)
        if scale == "GEOPOT2HEIGHT":
            return geopotential_to_height(value)
        return value


    def column_order(variables):
        """列出平台匹配的优先列。原风分量另附在数据列末尾。"""
        names = []
        for variable in variables:
            if any(variable in pair and all(x in variables for x in pair) for pair in WIND_PAIRS):
                continue
            column = csv_column_name(variable)
            if column not in names:
                names.append(column)
        present = set(variables)
        for u_name, v_name in WIND_PAIRS:
            if u_name in present and v_name in present:
                suffix = "_100m" if u_name.startswith("100m_") else ""
                for extra in ("wind_speed" + suffix, "wind_direction" + suffix):
                    if extra not in names:
                        names.append(extra)

        def sort_key(name):
            if name in PREFERRED_COLUMNS:
                return (0, PREFERRED_COLUMNS.index(name), name)
            return (1, 0, name)

        return sorted(names, key=sort_key)


    def format_timestamp(value):
        """datetime / numpy.datetime64 / 字符串 → ISO 8601 字符串。"""
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1]
        text = text.replace(" ", "T")
        if "." in text:
            text = text.split(".", 1)[0]
        if "+" in text[10:]:
            text = text[:text.index("+", 10)]
        return text


    # =====================================================================
    # 可读报错
    # =====================================================================

    def classify_error(text):
        """把 CDS / HTTP 错误文本归类，返回 (类别, 中文处置提示)。"""
        low = (text or "").lower()
        if ("terms and conditions" in low or "not agreed" in low
                or "licence" in low or "license" in low):
            return "licence", (
                "数据集许可尚未接受。请登录 CDS 后打开 %s ，"
                "在该数据集下载页手工勾选并接受许可（API 无法代办，"
                "可在个人资料页确认已接受的许可清单），然后重新运行本脚本。"
                % DATASET_PAGE
            )
        if "422" in low or "unprocessable" in low:
            return "http_422", (
                "请求参数不被该数据集接受（HTTP 422）。"
                "本脚本提交的键集为：%s 。请登录 CDS 下载表单核对；"
                "注意已废弃的 format 键必须换成 data_format 与 download_format，"
                "且变量名必须在该数据集的可用枚举内。" % ", ".join(sorted(PARAMS))
            )
        if "cost limits exceeded" in low or ("403" in low and "cost" in low):
            return "cost_limit", (
                "已触发 CDS 的 netCDF 成本限额（HTTP 403，cost limits exceeded）。"
                "请缩小请求范围：减少变量、缩短时段或缩小区域后再试。"
            )
        if "queued requests" in low or "temporarily limited" in low:
            return "queue_limit", (
                "该数据集的排队请求数已达上限"
                "（Number of API queued requests for this dataset is temporarily "
                "limited）。请等待已有请求完成，或减少请求规模后稍后重试。"
            )
        if "401" in low or "unauthorized" in low or "invalid key" in low or "invalid token" in low:
            return "auth", (
                "凭证无效或缺失。请检查 %s 中的 url 与 key"
                "（新版 API 没有 uid 字段）。" % CDS_RC_PATH
            )
        if "429" in low:
            return "rate_limit", "CDS 请求频率受限。请在 Your Requests 检查已有任务，稍后再试。"
        if "timeout" in low or "connection" in low or "ssl" in low:
            return "network", "无法连接 CDS。请检查网络与证书后重试。"
        if "no data" in low or "no matching" in low or "400" in low:
            return "no_data", "请核对所选日期、时次、区域和变量是否已在 CDS 发布。"
        return "other", "下载或解包失败，已完成的文件保留在脚本目录。"


    def check_config():
        """检查本机 ~/.cdsapirc；返回 (是否可用, 提示文本)。"""
        if os.path.exists(CDS_RC_PATH):
            return True, ""
        lines = [
            "未找到配置文件：%s" % CDS_RC_PATH,
            "请在用户主目录新建 .cdsapirc，内容为两行（新版 API 没有 uid 字段）：",
            "  url: %s" % CDS_API_URL,
            "  key: <你的 API Key>",
            "提示：旧式「uid:key」会走已废弃的 LegacyClient 分支而失败。",
            "可参考脚本包内的 .cdsapirc.example。",
        ]
        return False, "\\n".join(lines)


    # =====================================================================
    # 下载与解包
    # =====================================================================

    def script_dir():
        """脚本所在目录；被 exec 加载（没有 __file__）时退回当前工作目录。"""
        path = globals().get("__file__")
        return os.path.dirname(os.path.abspath(path)) if path else os.getcwd()


    def download(client, params, target):
        """下载完成且文件头通过检查后再替换原文件。"""
        partial = target + ".part"
        client.retrieve(DATASET, params, partial)
        if zipfile.is_zipfile(partial):
            target = os.path.splitext(target)[0] + ".zip"
        else:
            with open(partial, "rb") as stream:
                if not stream.read(8).startswith((b"\\x89HDF", b"CDF")):
                    raise RuntimeError("CDS 返回内容不是 NetCDF 或 ZIP，请查看 CDS 任务结果。")
        os.replace(partial, target)
        return target


    def safe_extract(archive, out_dir):
        """仅解包本批次 NetCDF 文件，不扫描目录中的旧文件。"""
        root = os.path.realpath(out_dir)
        paths = []
        for item in archive.infolist():
            name = item.filename.replace("\\\\", "/")
            if name.startswith("/") or ":" in name or ".." in name.split("/"):
                raise RuntimeError("压缩包内含不安全路径")
            if item.is_dir() or not name.lower().endswith((".nc", ".nc4", ".netcdf")):
                continue
            path = os.path.realpath(os.path.join(root, name))
            if os.path.commonpath([root, path]) != root:
                raise RuntimeError("压缩包路径超出目标目录")
            paths.append(archive.extract(item, root))
        if not paths:
            raise RuntimeError("ZIP 中没有找到 NetCDF 数据文件")
        return paths


    def unpack_if_zip(path):
        if not zipfile.is_zipfile(path):
            return [path]
        folder = os.path.join(script_dir(), "era5_nc", os.path.splitext(os.path.basename(path))[0])
        with zipfile.ZipFile(path) as archive:
            paths = safe_extract(archive, folder)
        print("已解包 %d 个 NetCDF 文件。" % len(paths))
        return paths


    def open_netcdf(path):
        """Windows 下 netCDF-C 对部分中文路径报错，HDF5 文件直接交给 h5netcdf。"""
        import xarray as xr

        with open(path, "rb") as stream:
            hdf = stream.read(4) == b"\\x89HDF"
        if hdf:
            return xr.open_dataset(path, engine="h5netcdf")
        return xr.open_dataset(path, engine="netcdf4")


    def time_dim_name(dataset):
        for candidate in ("valid_time", "time"):
            if candidate in dataset.dims:
                return candidate
        raise KeyError("NetCDF 中缺少 valid_time 或 time 维")


    def merge_expver(dataset):
        """优先最终再分析（1 或 0001），用 ERA5T 填补缺测。"""
        if "expver" not in dataset.dims:
            return dataset.drop_vars("expver", errors="ignore")
        labels = [str(x).strip().lstrip("0") for x in dataset["expver"].values]
        merged = None
        for i in sorted(range(len(labels)), key=lambda i: labels[i] != "1"):
            part = dataset.isel(expver=i, drop=True)
            merged = part if merged is None else merged.combine_first(part)
        return merged


    def variable_name(key, data):
        """优先匹配请求中的 API 名和参数编号，兼容 CDS 短名及旧版 NetCDF。"""
        if key in PARAMS["variable"]:
            return key
        param = str(data.attrs.get("GRIB_paramId", ""))
        short = data.attrs.get("GRIB_shortName", key)
        if param in PARAM_IDS:
            return PARAM_IDS[param]
        return SHORT_NAMES.get(key, SHORT_NAMES.get(short, key))


    def reduce_to_series(data, variable):
        """仅对经纬度求格点平均，保留垂直层次。分类变量取最常见的有效代码。"""
        import numpy as np
        import xarray as xr

        spatial = [d for d in ("latitude", "longitude", "lat", "lon") if d in data.dims]
        for dim in set(data.dims) - set(spatial) - {"time", "pressure_level_hpa"}:
            if data.sizes[dim] != 1:
                raise ValueError(f"{variable} 含未识别的维度 {dim}，请查看原始文件。")
            data = data.isel({dim: 0}, drop=True)
        if not spatial:
            return data
        if variable in CATEGORIES:
            def most_frequent(values):
                valid = values[np.isfinite(values)]
                if not valid.size:
                    return np.nan
                codes, counts = np.unique(valid, return_counts=True)
                return float(codes[counts.argmax()])
            return xr.apply_ufunc(most_frequent, data, input_core_dims=[spatial],
                                  vectorize=True, output_dtypes=[float])
        if variable in DIRECTION_FIELDS:
            radians = np.deg2rad(data)
            angle = np.arctan2(np.sin(radians).mean(dim=spatial, skipna=True),
                               np.cos(radians).mean(dim=spatial, skipna=True))
            return np.rad2deg(angle) % 360
        return data.mean(dim=spatial, skipna=True, dtype="float64")


    def dataset_frame(dataset):
        """将每个变量化为时间和气压层索引的序列。按坐标对齐，不跨层求平均。"""
        import pandas as pd

        dataset = merge_expver(dataset)
        time_name = time_dim_name(dataset)
        if time_name != "time":
            dataset = dataset.rename({time_name: "time"})
        if DATASET == "reanalysis-era5-land-monthly-means":
            # 分时月均的分析场、GRIB1 和 GRIB2 预报场可能分别标在月初、2 日和月末。
            # 仅对齐月均标签，原始文件的有效时间不变。
            raw = pd.DatetimeIndex(dataset["time"].values)
            labels = raw.to_period("M").to_timestamp() + pd.to_timedelta(raw.hour, unit="h")
            if labels.has_duplicates:
                raise ValueError("同一文件含重复的月份和时次，请检查原始 NetCDF。")
            dataset = dataset.assign_coords(time=labels)
        for level in ("pressure_level", "level", "isobaricInhPa"):
            if level in dataset.dims:
                dataset = dataset.rename({level: "pressure_level_hpa"})
                break
        if "pressure_level" in PARAMS and "pressure_level_hpa" not in dataset.dims:
            levels = PARAMS["pressure_level"]
            if len(levels) != 1:
                raise ValueError("多层资料缺少气压层坐标，请检查原始 NetCDF。")
            dataset = dataset.expand_dims(pressure_level_hpa=[int(levels[0])])
        series = {}
        for key, data in dataset.data_vars.items():
            name = variable_name(key, data)
            if name not in PARAMS["variable"] or "time" not in data.dims:
                continue
            reduced = reduce_to_series(data, name)
            dims = ["time"] + (["pressure_level_hpa"] if "pressure_level_hpa" in reduced.dims else [])
            series[name] = reduced.transpose(*dims).to_series()
        if not series:
            raise RuntimeError("未能匹配已请求的变量，文件含 " + ", ".join(dataset.data_vars))
        return pd.DataFrame(series)


    def convert_frame(frame):
        """字段合并后再处理成对风分量和跨月累计量，保留原始风分量。"""
        import numpy as np
        import pandas as pd

        result = {}
        for name in frame.columns:
            column = csv_column_name(name)
            values = convert_value(name, frame[name])
            if name == "total_precipitation" and DATASET == "reanalysis-era5-land":
                # 01 UTC 为当天首小时，00 UTC 为上一日 24 小时累计；缺前一小时不猜测。
                result["precipitation_accumulated_mm"] = values
                consecutive = frame.index.to_series().diff() == pd.Timedelta(hours=1)
                values = values.diff().where(consecutive).mask(frame.index.hour == 1, values)
                if values.isna().all():
                    continue
            elif name == "total_precipitation" and DATASET == "reanalysis-era5-land-monthly-means":
                column = ("precipitation_mm_per_day" if PARAMS["product_type"] == ["monthly_averaged_reanalysis"]
                          else "precipitation_accumulated_mm")
            result[column] = values
        for u_name, v_name in WIND_PAIRS:
            if u_name in frame and v_name in frame:
                u, v = frame[u_name], frame[v_name]
                suffix = "_100m" if u_name.startswith("100m_") else ""
                speed = np.hypot(u, v)
                result["wind_speed" + suffix] = speed
                result["wind_direction" + suffix] = ((270 - np.degrees(np.arctan2(v, u))) % 360).where(speed > 0)
        out = pd.DataFrame(result, index=frame.index)
        ordered = [c for c in column_order(frame.columns) if c in out]
        out = out[ordered + [c for c in out if c not in ordered]].reset_index()
        out = out.rename(columns={"time": "timestamp"})
        out["timestamp"] = out["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        if "pressure_level_hpa" in out:
            out["pressure_level_hpa"] = out["pressure_level_hpa"].astype(int)
            out.insert(1, "station_id", out["pressure_level_hpa"].astype(str) + "hPa")
        return out


    def save_csv(out, csv_path):
        """保留完整表。超过网站回导列数时，另存带相同时间轴的分列表。"""
        def write(frame, path):
            frame.to_csv(path + ".part", index=False, encoding="utf-8-sig")
            os.replace(path + ".part", path)

        write(out, csv_path)
        if len(out.columns) <= 200:
            return
        keys = [c for c in ("timestamp", "station_id", "pressure_level_hpa") if c in out]
        fields = [c for c in out if c not in keys]
        width = 200 - len(keys)
        stem = os.path.splitext(csv_path)[0]
        for i, start in enumerate(range(0, len(fields), width), start=1):
            write(out[keys + fields[start:start + width]], f"{stem}_part_{i:02d}.csv")
        print("完整 CSV 超过 200 列，另存了 %d 份分列表供逐份回导。文件大小、行数和单元格限制仍适用。"
              % math.ceil(len(fields) / width))


    def export_csv(paths, csv_path):
        """按时次和层次合并本次的所有分卷，检查每个选择的变量。"""
        import pandas as pd

        frames = []
        for path in paths:
            with open_netcdf(path) as dataset:
                frames.append(dataset_frame(dataset))
        if not frames:
            raise RuntimeError("没有可转换的 NetCDF 文件")
        frame = pd.concat(frames, axis=0, sort=False)
        frame = frame.groupby(level=list(range(frame.index.nlevels)), sort=True).first()
        missing = set(PARAMS["variable"]) - set(INVARIANTS) - set(frame.columns)
        if missing:
            raise RuntimeError("CDS 返回的文件缺少变量 " + ", ".join(sorted(missing))
                               + "。请核对产品可用时段，必要时单独请求缺失的变量。")
        if DATASET == "reanalysis-era5-land-monthly-means":
            requested = {(int(y), int(m), int(t[:2])) for y in PARAMS["year"]
                         for m in PARAMS["month"] for t in PARAMS["time"]}
            if {(v.year, v.month, v.hour) for v in frame.index} != requested:
                raise RuntimeError("返回的月均数据与所选月份或 UTC 时次不符，请核对原始文件。")
        if "pressure_level" in PARAMS:
            levels = set(map(int, frame.index.get_level_values("pressure_level_hpa")))
            if levels != set(map(int, PARAMS["pressure_level"])):
                raise RuntimeError("返回的气压层与选择不符，请检查 NetCDF。")
        if frame.empty:
            raise RuntimeError("CDS 未返回任何时次。")
        # 大请求被拆成多批，不能仅凭全局变量名存在就认定每一批都齐全。
        expected, received = {}, {}
        for part in REQUESTS:
            rows = math.prod(len(part[k]) if isinstance(part.get(k), list) else 1
                             for k in ("year", "month", "day", "time", "pressure_level"))
            for name in part["variable"]:
                expected[name] = expected.get(name, 0) + rows
        for piece in frames:
            for name in piece:
                received[name] = received.get(name, 0) + len(piece)
        for name, actual in received.items():
            if actual != expected[name]:
                print(f"[提示] {name} 预计 {expected[name]} 条时次与层次组合，实际 {actual} 条，请检查原始网格。")
        empty = [k for k in frame if frame[k].isna().all()]
        if empty:
            print("[提示] 以下变量在所选区域全部缺测，请核对海陆范围及时间：" + ", ".join(empty))
        out = convert_frame(frame)
        save_csv(out, csv_path)
        return len(out)


    def main():
        print("ERA5 数据下载 · " + DATASET)
        print("数据集下载页：" + DATASET_PAGE)
        print("变量：" + ", ".join(PARAMS["variable"]))
        print("区域 [北, 西, 南, 东]：", PARAMS.get("area", "全球"))
        available, hint = check_config()
        if not available:
            print(hint)
            return 2
        print("共 %d 批。CDS 可能排队，请保持终端开启。" % len(REQUESTS))
        if PARAMS.get("product_type") == ["monthly_averaged_reanalysis"] and any(
                r.get("product_type") == ["monthly_averaged_reanalysis_by_hour_of_day"] for r in REQUESTS):
            print("根据 ECMWF 说明，2022-09 至 2024-02 受影响的累计场使用 00 UTC 分时月均。")
        files = []
        try:
            import cdsapi
            client = cdsapi.Client(progress=True)
            for i, part in enumerate(REQUESTS, start=1):
                suffix = "_%03d" % i if len(REQUESTS) > 1 else ""
                target = os.path.join(script_dir(), "era5_download" + suffix + ".nc")
                print("[%d/%d] 正在提交 %d 个变量…" % (i, len(REQUESTS), len(part["variable"])), flush=True)
                saved = download(client, part, target)
                paths = unpack_if_zip(saved)
                print("已保存 %s（%d 字节）" % (saved, os.path.getsize(saved)))
                if set(part["variable"]).issubset(INVARIANTS):
                    print("固定场已保存为全球 NetCDF，不导出时间序列。")
                else:
                    files.extend(paths)
        except ImportError as exc:
            print("缺少依赖 %s，请执行 python -m pip install -r requirements.txt" % exc.name)
            return 1
        except Exception as exc:
            kind, hint = classify_error(str(exc))
            print("[错误 %s] %s" % (kind, hint))
            if kind == "other":
                print("请检查 CDS 任务记录。异常类型：" + type(exc).__name__)
            return 1
        if files:
            csv_path = os.path.join(script_dir(), "era5_export.csv")
            try:
                rows = export_csv(files, csv_path)
            except Exception as exc:
                print("[警告] CSV 转换失败：%s" % exc)
                print("原始 NetCDF 已保留。请核对依赖及文件内容。")
                return 3
            print("已生成 CSV：%s（%d 行，时间为 UTC）" % (csv_path, rows))
            print("CSV 时间使用 UTC，回导网站后显示北京时间。")
        return 0


    if __name__ == "__main__":
        raise SystemExit(main())
    ''')


def render_script(payload, dataset, *, batches=None, variables=None):
    """将所选字段的短名、参数编号和各批真实参数嵌入独立脚本。"""
    clean = _clean_payload(payload)
    variables = variables or {}
    parts = batches or [clean]
    # 常用短名也兼容未传入目录的独立调用。
    aliases = {"t2m": "2m_temperature", "d2m": "2m_dewpoint_temperature",
               "u10": "10m_u_component_of_wind", "v10": "10m_v_component_of_wind",
               "tp": "total_precipitation", "sp": "surface_pressure", "msl": "mean_sea_level_pressure",
               "tcc": "total_cloud_cover", "t": "temperature", "z": "geopotential",
               "r": "relative_humidity", "u": "u_component_of_wind", "v": "v_component_of_wind"}
    aliases.update({v["short"]: name for name, v in variables.items()})
    aliases.update({v["nc_name"]: name for name, v in variables.items() if v.get("nc_name")})
    for old, current in (("2t", "t2m"), ("2d", "d2m"), ("10u", "u10"), ("10v", "v10"),
                         ("100u", "u100"), ("100v", "v100"), ("ci", "siconc"), ("10fg", "fg10")):
        if current in aliases:
            aliases[old] = aliases[current]
    tokens = {
        "PARAMS": _py_literal(clean), "DATASET": _py_literal(dataset),
        "REQUESTS": "[PARAMS]" if parts == [clean] else "[\n    " + ",\n    ".join(map(repr, parts)) + "\n]",
        "SHORT_NAMES": _py_literal(aliases),
        "PARAM_IDS": _py_literal({str(v["param_id"]): n for n, v in variables.items()}),
        "INVARIANTS": _py_literal([n for n, v in variables.items() if v["invariant"]]),
        "CATEGORIES": _py_literal([n for n, v in variables.items() if v["unit"] == "代码"]),
        "DIRECTION_FIELDS": _py_literal([n for n, v in variables.items() if v["unit"] == "°"]),
        "SCALES": _py_literal({n: v["scale"] for n, v in variables.items() if v["scale"]}),
    }
    source = _SCRIPT_TEMPLATE
    for key, value in tokens.items():
        source = source.replace("@@" + key + "@@", value)
    return source


# --------------------------------------------------------------------------
# README
# --------------------------------------------------------------------------

def _payload_lines(payload):
    """请求摘要同时适用于时变和固定场。"""
    labels = {"variable": "变量", "product_type": "平均方式或资料类型", "year": "年", "month": "月",
              "day": "月内日期", "time": "UTC 时次", "pressure_level": "气压层（hPa）",
              "area": "区域 [北, 西, 南, 东]", "data_format": "数据格式", "download_format": "打包方式"}
    lines = []
    for key, label in labels.items():
        if key in payload:
            value = payload[key]
            text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            lines.append(f"  {label}　{text}")
    return lines


def render_readme(payload, dataset, product_label, *, batches=None, variables=None):
    """生成与本次请求一致的本地运行和资料解释说明。"""
    clean = _clean_payload(payload)
    variables = variables or {}
    page = "https://cds.climate.copernicus.eu/datasets/" + dataset
    lines = [
        "=" * 68,
        "ERA5 数据下载脚本包",
        product_label,
        f"CDS 数据集　{dataset}",
        "生成时间　%s" % datetime.now().strftime("%Y-%m-%d %H:%M"),
        "=" * 68, "",
        "1. 首次运行前",
        "  登录 Copernicus CDS，打开下面的产品页，在下载表单底部手工接受数据许可。",
        "  " + page + "?tab=download",
        "  访问 https://cds.climate.copernicus.eu/how-to-api 获取个人访问令牌。",
        "  将 .cdsapirc.example 复制到用户主目录，改名为 .cdsapirc，按示例填写令牌。",
        "  Windows 用户主目录为 %USERPROFILE%，macOS 和 Linux 为 ~。",
        "  url: https://cds.climate.copernicus.eu/api",
        "  key: <你的个人访问令牌>",
        "  key 只填令牌，不带 uid。凭证请保留在本机，无需提交给网站。", "",
        "2. 解压后打开终端",
        "  Windows 可在解压目录打开 PowerShell，或按 Win + R 输入 cmd。",
        "  macOS 可在「应用程序」的「实用工具」中打开终端。",
        "  进入解压目录，使用同一个 Python 环境执行以下命令（建议 Python 3.12）。",
        "  cd 解压后的目录路径",
        "  python -m pip install -r requirements.txt",
        "  python era5_download.py", "",
        "  可选方式为 Windows 的「一键运行.bat」或 macOS/Linux 的「运行.sh」。",
        "  已用终端执行上述命令时不需要再运行辅助脚本。",
        "  按 ECMWF 建议，同一账号一次只运行一个脚本。等待期间保持联网和终端开启。",
        "  可在 CDS 的 Your Requests 中查看队列。已有任务排队时请勿反复提交。", "",
        "3. 本次选择",
        *_payload_lines(clean),
        f"  实际请求共 {len(batches or [clean]):,} 批，详见脚本 REQUESTS。逐月跳过无效日期。",
        "  每批依次提交。不同网格和存档编码分开下载，ERA5-Land 固定场单独下载全球文件。", "",
        "4. 如何使用结果",
        "  era5_download*.nc 是原始网格。若 CDS 返回 ZIP，保留 .zip 并解压到 era5_nc/。",
        "  固定场不受区域限制，保留全球原文件，不生成虚构时间序列。",
        "  era5_export.csv 可用于气象网站的「数据导入」。timestamp 以 Z 标明 UTC，网站回导后显示北京时间。",
        "  CSV 对各时次、各气压层分别做有效格点算术平均，未按面积加权。",
        "  方向取圆平均，类型代码取众数。区域平均 u、v 合成矢量风速和来向，保留分量。",
        "  气压层另存 pressure_level_hpa，站号 station_id 用于回导时区分各层。",
        "  气温和土壤温度等由 K 转为 ℃，气压用 hPa，位势高度用 m。",
        "  总云量 cloud_cover 按平台使用 0–10 十分量，其他云量比例转为百分数。",
        "  大文件可直接使用 NetCDF。网站回导上限为 20 MiB、20 万行、200 列及 200 万个单元格。",
        "  超过 200 列时另存 era5_export_part_01.csv 等分列表，保留同一时间轴，可逐份查看。",
    ]
    if dataset == "reanalysis-era5-land":
        lines.extend([
            "  ERA5-Land 小时累计量从当日 00 UTC 起算，00 UTC 的值对应前一天全天。",
            "  precipitation_accumulated_mm 保留原始累计口径（mm）。",
            "  仅在 01 UTC 或前一小时齐全时写入 precipitation 单小时降水量。",
            "  所选时段缺少可差分的时次时只保留累计列。请勿将日内累计值直接相加。",
        ])
    if dataset == "reanalysis-era5-land-monthly-means":
        lines.extend([
            "  整月平均的累计量按日计。precipitation_mm_per_day 为平均日降水量（mm/日）。",
            "  求月总量时乘当月实际天数。分时月均按各预报步长解释，保留累计量。",
            "  分时月均的预报场和分析场分开下载。不同存档的时间坐标可能标为当月 1 日、2 日或月末。",
            "  CSV 中月均时间统一用当月 1 日及对应 UTC 时次表示，仅作月份标签。原始时间见 NetCDF。",
        ])
        if clean.get("product_type") == ["monthly_averaged_reanalysis"] and any(
                p.get("product_type") == ["monthly_averaged_reanalysis_by_hour_of_day"] for p in batches or []):
            lines.extend([
                "  本次选择包含 ECMWF 已确认的有误整月累计场（2022-09 至 2024-02）。",
                "  仅对受影响的累计量，按官方说明改取分时月均 00 UTC 的 24 小时累计均值。",
                "  其他日期和非累计变量不变。详见 ERA5-Land 文档的 Known issues 第 7 项。",
                "  https://confluence.ecmwf.int/spaces/CKB/pages/140385202/ERA5-Land+data+documentation",
            ])
    if any(name.startswith("evaporation_from_") for name in clean["variable"]):
        lines.append("  使用蒸散分量前请查阅 ECMWF 的 ERA5-Land 已知问题，脚本不交换原字段。")
    if variables:
        lines.extend(["", "5. 所选变量（API 名、常用短名及不同的 NetCDF 名、中文名、原单位与换算）"])
        for name, v in variables.items():
            note = "全球固定场" if v["invariant"] else {
                "K2C": "→ ℃", "M2MM": "→ mm", "PA2HPA": "→ hPa", "FRAC2PCT": "→ %",
                "FRAC2TENTHS": "→ 0–10", "GEOPOT2HEIGHT": "→ 位势高度 m",
            }.get(v["scale"], "")
            daily = "/日" if (v["accumulated"] and clean.get("product_type") == ["monthly_averaged_reanalysis"]) else ""
            field_type = v.get("field_type", "")
            short = " / ".join(dict.fromkeys((v["short"], v.get("nc_name", v["short"]))))
            lines.append(f'  {name} ({short})　{v["label"]}　{v["unit"]}{daily} {note}{daily if note else ""} {field_type}'.rstrip())
    lines.extend([
        "", "常见错误",
        "  Client has not agreed to the required terms and conditions",
        "  请在目标数据集网页手工接受许可。", "",
        "  HTTP 401 或找不到 .cdsapirc",
        "  检查用户主目录中的文件名及令牌，注意 Windows 不要多加 .txt。", "",
        "  HTTP 422",
        "  在 CDS 下载表单核对变量、时次、层次和实际发布日期。", "",
        "  HTTP 403，cost limits exceeded",
        "  CDS 的成本限制独立于字段上限。可减小区域、减少变量或缩短时段。", "",
        "  Number of API queued requests for this dataset is temporarily limited",
        "  请求队列已满，请等待已有任务完成后重试。", "",
        "  CSV 转换失败",
        "  请检查已安装的依赖及原始 NetCDF。脚本兼容 valid_time、time 和 expver。",
        "  若只需原始网格数据，保留下载的 .nc 文件即可。", "",
    ])
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 其余文件
# --------------------------------------------------------------------------

def render_cdsapirc_example():
    """渲染 `.cdsapirc.example`。"""
    return textwrap.dedent('''\
        # Copernicus CDS 凭证示例（新版 API）
        #
        # 用法：
        #   1. 登录 https://cds.climate.copernicus.eu/ ，在个人资料页复制 API Key；
        #   2. 把本文件复制到用户主目录并改名为 .cdsapirc
        #      Windows：C:\\Users\\<你的用户名>\\.cdsapirc
        #      macOS / Linux：~/.cdsapirc
        #   3. 把下面的 <你的 API Key> 换成你自己的 Key。
        #
        # 注意：新版 API 只有 url 与 key 两行，没有 uid 字段；
        #       写成旧式「uid:key」会走已废弃的 LegacyClient 分支而失败。
        url: https://cds.climate.copernicus.eu/api
        key: <你的 API Key>
        ''')


def render_requirements():
    """渲染 `requirements.txt`：这些库只在用户本机运行脚本时需要。"""
    return textwrap.dedent('''\
        # ERA5 下载脚本的依赖（只在你的本机运行，气象网站本身不安装它们）
        cdsapi>=0.7.7
        xarray
        netCDF4
        h5netcdf>=1.5
        h5py
        numpy
        pandas
        ''')


def render_bat():
    """渲染 `一键运行.bat`：可选加速器，非主路径。"""
    return textwrap.dedent('''\
        @echo off
        chcp 65001 >nul
        cd /d "%~dp0"
        echo [可选加速器] 本文件只是把 README 里的三条命令合并执行。
        echo 不用它也可以：手动打开终端后自行敲命令即可。
        echo.
        echo [1/2] 安装依赖...
        python -m pip install -r requirements.txt
        if errorlevel 1 (
            echo 依赖安装失败，请检查 Python 与网络后重试。
            pause
            exit /b 1
        )
        echo [2/2] 开始下载 ERA5 数据...
        python era5_download.py
        set "result=%errorlevel%"
        echo.
        if "%result%"=="0" (echo 运行完成。) else (echo 运行未完成，请查看上方提示。)
        pause
        exit /b %result%
        ''')


def render_sh():
    """渲染 `运行.sh`：可选加速器，非主路径，带 set -e。"""
    return textwrap.dedent('''\
        #!/usr/bin/env bash
        # [可选加速器] 本文件只是把 README 里的三条命令合并执行。
        # 不用它也可以：手动打开终端后自行敲命令即可。
        set -e
        cd "$(dirname "$0")"
        echo "[可选加速器] 安装依赖..."
        python3 -m pip install -r requirements.txt
        echo "开始下载 ERA5 数据..."
        python3 era5_download.py
        echo "运行结束。"
        ''')


# --------------------------------------------------------------------------
# ZIP 打包
# --------------------------------------------------------------------------

def _zip_date_time():
    """ZIP 条目时间戳（DOS 格式需要 6 元组，年份下限 1980）。"""
    now = datetime.now()
    return (now.year, now.month, now.day, now.hour, now.minute, now.second)


def build_era5_zip(payload, dataset, product_label, *, batches=None, variables=None):
    """把六个文件打包成 ZIP，返回字节串（供 `st.download_button` 使用）。"""
    entries = (
        ("era5_download.py", render_script(payload, dataset, batches=batches, variables=variables), 0o644),
        (".cdsapirc.example", render_cdsapirc_example(), 0o644),
        ("README.txt", render_readme(payload, dataset, product_label, batches=batches, variables=variables), 0o644),
        ("requirements.txt", render_requirements(), 0o644),
        ("一键运行.bat", render_bat().replace("\n", "\r\n"), 0o644),
        ("运行.sh", render_sh(), 0o755),
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text, mode in entries:
            info = zipfile.ZipInfo(name, date_time=_zip_date_time())
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (mode & 0xFFFF) << 16
            archive.writestr(info, text.encode("utf-8"))
    return buffer.getvalue()
