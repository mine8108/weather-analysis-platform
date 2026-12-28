# 气象数据交互分析平台 · Weather Data Analysis Platform

气象工作台支持 Streamlit Community Cloud 和独立部署，两个入口共用同一套界面和接口。用户可以导入气温、气压、湿度、风、云、能见度、天气现象等观测数据，平台自动完成**数据可视化**、**国家预警标准匹配**、**多要素耦合分析**，并生成**公众出行 / 农业生产建议**与可导出的分析报告。

> 默认气象和空气质量渠道无需额外申请密钥。OpenWeather 空气质量备用预报可按需启用。进入主程序需先登录，Supabase 配置见下方「登录与多用户私有数据」。

---

## ✨ 核心功能

| 模块 | 功能 |
|------|------|
| **数据导入** | 支持 CSV / Excel 上传、网页手动逐条录入、Open-Meteo API 按经纬度+时间自动拉取；智能列名识别；标准模板下载；API 区含 **ERA5（CDS）变量 catalogue 与脚本包下载**（4 款产品全量变量 / 37 个气压层 / 9 组预设 / 按日历和字段数分批下载） |
| **数据质控** | 内置于「数据导入」向导第 2 步，导入后默认展示质量报告：物理量范围校验（温度/气压/湿度/风速等）、相邻时次突跳检测、缺失率统计、百分制数据质量评分 |
| **可视化分析** | 温/压/湿/风多要素综合看板、风向风速玫瑰图、要素关系散点矩阵、统计摘要；**要素分布直方图（默认含降水量，可叠加多要素对比）** |
| **AI 读图解析** | 上传气象图（天气图 / 卫星云图 / 雷达回波 / 模式形势图），由多模态模型输出**六段式结构化解读**（图面要素 → 分布特征 → 关键数值 → 趋势演变 → 风险结论）；图片四重上限（5 张 / 原始 1.5MB / 提交 1.5MB / 合计 7.5MB）；**用量记账与配额**（服务端每用户每日配额，次数与 token 双维度，刷新页面不可绕过；默认每日 10 次 / 8 万 token，默认 DeepSeek Flash，可选 GPT-6.3 Astra，单次生成上限32768且受本次预留预算约束，管理员可在面板按用户调配额；失败同样计费故按尝试计数，并显示本会话累计真实消耗）；**不依赖已导入数据**；可导出 Word（含原图）与 Markdown。调用失败不做文本降级 |
| **报文解码** | 粘贴 METAR / SYNOP 标准报文，自动解析为结构化数据 |
| **报告导出** | 处理后数据与 GFS 预报数据导出 CSV；一键生成 Word 分析报告（专业版为表格化排版、通俗版为叙述式），报告内不含图片 |
| **城市天气** | 个人天气墙最多 6 城。内置 300 个地点，另可在线搜索或直接查询坐标。41 城配有专属晴夜、阴夜和雨夜图，普通城市只展示天气。候选地点不取天气，临时查预报不会改关注名单。[图景与地点目录](assets/landmarks/README.md) |
| **数值预报 (GFS)** | 仅使用 NOAA GFS，最长 16 天。可在 Open-Meteo 和 Dynamical 之间自动切换或手动选择。提供逐日预报、气温与降水趋势、未来 72 小时气温与降温幅度、风玫瑰图和预报验证。空气质量单独获取。天气墙可另用 7Timer!，卡片标明来源。 |
| **明暗主题** | 浅色 / 暗色一键切换（登录用户偏好云端同步，未登录时本地保存）；全站配色由 `design_tokens` 单一真相源驱动，图表随主题重绘，明暗切换不重载数据 |
| **用户手册** | 侧边栏「📖 用户使用手册」入口，**14 章**详细说明，不占用 Tab 编号；正文唯一真相源为 `docs/用户使用手册.md`，应用内阅读并可现场导出独立 HTML |

---

## 独立工作台

浏览器端使用原生 ES 模块，服务端为 Starlette + Uvicorn，复用 Python 气象计算、Supabase 账户与配额。两端以同源 HTTP API 通信。使用 Python 3.12 安装 `requirements-web.txt`，在项目根目录执行 `python -m uvicorn api.main:app --host 127.0.0.1 --port 8765 --workers 1 --no-proxy-headers`。无云端配置时可先在本机设置环境变量 `WEATHER_LOCAL_PREVIEW=1`，打开 http://127.0.0.1:8765/ 选择离线入口。

部署、代理、持久化与回退步骤见[独立工作台部署与回退](docs/独立工作台部署与回退.md)。执行 `python tools/package_web.py` 可生成仅含独立站运行文件的发布包。下文 Streamlit 部署步骤使用同一套新版工作台。

## 🛠 技术栈

- **云端托管框架**：[Streamlit](https://streamlit.io/) 1.66.1
- **数据处理**：pandas 3.0 / numpy 2.5
- **可视化**：Plotly 6.8（交互式，支持导出 HTML）
- **报告生成**：python-docx 1.2（Word）
- **登录与存储**：Supabase（邮箱密码登录 + RLS 行级安全）
- **外部数据**：Open-Meteo Archive / Forecast / Air-Quality API（均无需密钥）
- **部署目标**：Streamlit Community Cloud / 任意 Python 主机

---

## 📁 项目结构

```
weather_app/
├── api/                        # 独立 Python 服务和会话管理
├── web/                        # 独立浏览器界面
├── requirements-web.txt        # 独立服务端依赖
├── app.py                      # Streamlit Cloud 入口，挂载同源工作台
├── streamlit_page.py           # 承载工作台的全屏页面
├── streamlit_bridge.py         # 处理挂载路径、HTTPS 和来源限制
├── legacy_app.py               # 保留的旧版 Streamlit 入口
├── auth.py                     # Supabase 邮箱密码登录 / 邀请码注册
├── db.py                       # 用户数据集云端持久化（按 user_id 隔离）
├── utils.py                    # DataFrame 指纹、API 重试、预加载缓存
├── config.py                   # 国家预警阈值、字段映射、风力等级表、防御指南
├── requirements.txt            # 运行依赖（版本固定，含 supabase==2.33.0）
├── constraints.txt             # 传递依赖版本锁（CI 复现解析结果）
├── requirements-dev.txt        # 开发依赖（pytest，不参与线上部署）
├── runtime.txt                 # Streamlit Cloud Python 版本声明
├── LICENSE                     # MIT
├── SECURITY.md                 # 安全说明
├── sql/
│   └── schema.sql              # datasets 表建表脚本 + RLS 策略
├── .streamlit/
│   ├── config.toml             # 部署配置（headless / 主题）
│   └── secrets.toml.example    # 密钥模板（复制为 secrets.toml 后填写）
├── templates/
│   └── data_template.csv       # 标准数据模板（下载显示名仍为「气象数据模板.csv」）
├── docs/
│   └── 用户使用手册.md          # 手册唯一真相源（应用内阅读 + 现场导出 HTML）
├── tests/                      # 自测脚本（无 pytest 亦可直接运行）
│   ├── conftest.py
│   ├── test_analyzer.py        # 预警检测与耦合分析 95 条
│   ├── test_aqi.py             # AQI 断点表结构 / 分指数 / 综合指数 35 条
│   ├── test_app_state.py       # 会话重置作用域（保留客户端与登录态）4 条
│   ├── test_data_quality.py    # 数据质控 9 条
│   ├── test_auth_session.py    # 登录会话 9 条
│   ├── test_codec.py           # 报文解码回归
│   ├── test_codec_render.py    # 解码持久化与能见度展示 4 条
│   ├── test_era5_guide.py      # ERA5 目录、参数和请求分批
│   ├── test_era5_script_pack.py # ERA5 脚本包、单位换算与 CSV 回导
│   ├── test_dataset.py         # 数据集归一 / 版本化序列化 / 云端往返 9 条
│   ├── test_import_merge.py    # 手动录入合并幂等 6 条
│   ├── test_session_isolation.py # 自定义阈值跨会话隔离 2 条
│   ├── test_state_registry.py  # 会话状态注册表完整性 5 条
│   ├── test_manual.py          # 手册结构与内容契约 25 条
│   ├── test_nwp_calc.py        # GFS 预报纯计算层 7 条
│   ├── test_report_export.py   # Word / CSV 报告导出 8 条
│   ├── test_theme_assets.py    # 主题样式资源与变量作用域 4 条
│   ├── test_warn_rules.py      # 预警阈值与等级串单一出口 7 条
│   ├── test_chart_reader.py    # 读图管线 / 编码策略 / 用量记账 / prompt / 接线 45 条
│   ├── test_ai_narrative.py    # 多模态请求体、空正文诊断、用量回传与报告导出 28 条
│   ├── test_vision_quota.py    # 读图配额：schema 安全契约 / 数据层 / 纯函数 26 条
│   ├── test_supabase_backend.py # Supabase 后端契约：自检 / 缓存 RPC / 配额 / 会话 / 邀请码 26 条
│   ├── test_release_surface.py # 版本 / 依赖 / Secrets / CI 契约 18 条
│   ├── test_weather_wall.py    # 天气墙（依赖 pytest；单跑需登录态）
│   └── test_smoke.py           # 导入冒烟检查
├── 示例数据/
│   ├── 示例气象数据.csv          # 可直接测试的演示数据
│   └── generate_demo.py        # 演示数据生成脚本
└── modules/
    ├── __init__.py
    ├── data_loader.py          # CSV/Excel/手动/API 导入
    ├── data_quality.py         # 数据质量控制与评分
    ├── visualizer.py           # 可视化引擎（7 个子面板）
    ├── analyzer.py             # 国标事件检测 + 耦合分析 + 建议生成（纯逻辑，不渲染页面）
    ├── aqi.py                  # AQI 分指数与综合指数唯一实现
    ├── codec.py                # SYNOP/METAR 解码
    ├── nwp_forecast.py         # GFS 数值预报接入 + 时间图/空气质量/风玫瑰/预报验证
    ├── gfs_cache.py            # GFS 二级缓存读写契约（updated_at / service_role 写入）
    ├── dataset.py              # 数据集契约：列名归一 / 版本化序列化 / 云端往返
    ├── warn_rules.py           # 预警阈值解析与等级串（观测侧与预报侧共用）
    ├── nwp/                    # GFS 预报纯计算层（calc.py，不依赖 Streamlit）
    ├── admin/                  # 管理员面板（邀请码 / 用户 / 配额 / 安全自检）
    ├── report/                 # 报告排版与专业版 / 通俗版正文（base/professional/plain）
    ├── theme_assets/           # 外置 CSS 资源（base.css，非 Python 字符串）
    ├── supabase_backend.py     # 安全自检判定（纯逻辑，不依赖 Streamlit）
    ├── verify.py               # GFS 预报 vs 实况 的定量验证
    ├── reporter.py             # Word/CSV 报告导出
    ├── chart_reader.py         # AI 读图解析（图片校验压缩 + 读图 prompt + 页面）
    ├── ai_narrative.py         # 多模态调用 + 报告排版与 docx/md 导出
    ├── era5_variables.py       # ERA5 变量分组、单位、短名、参数号及产品归属
    ├── era5_guide.py           # ERA5 目录、时次、校验、计算及分批
    ├── era5_script_pack.py     # ERA5 脚本包六个文件与 ZIP 打包
    ├── manual.py               # 用户手册加载 / 章节解析 / 应用内渲染 / HTML 导出
    ├── weather_wall.py         # 城市天气获取与关注城市管理
    ├── theme_aether.py         # 主题注入与明暗切换（会话级，无需重载）
    ├── design_tokens.py        # 配色 token 单一真相源（浅色/暗色双套，含对比度校验）
    ├── theme_css.py            # 全站主题样式表（暗色覆盖层按 html[data-dsh-theme] 作用域）
    ├── chart_theme.py          # Plotly 主题模板（图表配色随明暗同步）
    ├── city_prefs.py           # 天气墙城市列表持久化
    ├── geocode.py              # 城市名 ↔ 经纬度双向解析
    └── geolocate.py            # 浏览器定位组件封装
├── research/                   # 审计工具与核查记录（不参与线上部署）
│   ├── darkmode_contrast_probe.py  # WCAG 2.1 AA 对比度审计（双主题）
│   ├── check_py_vars.py            # CSS 变量引用完整性检查
│   ├── check_plotly_cssvar.py      # 图表误用 CSS var() 检查
│   ├── check_chart_colors.py       # 图表颜色实值检查（防 token 名泄漏进 Plotly）
│   ├── era5_variable_enums_2026-09-13.json  # CDS constraints 接口实测的变量枚举快照
│   └── 内部不一致清单-2026-09-13.md          # 跨文件不一致审计与处置归属
```

---

## 🚀 本地运行

要求 Python ≥ 3.11（推荐 3.12）。

```bash
# 1. 进入项目目录
cd weather_app

# 2. 安装依赖（建议使用虚拟环境）
pip install -r requirements.txt -c constraints.txt

# 3. 启动应用
streamlit run app.py
```

启动后终端会显示本地地址（默认 `http://localhost:8501`），浏览器打开即可使用。运行旧版时改用 `streamlit run legacy_app.py`。

> ⚠️ 注意：`pip install` 与 `streamlit run` 是**终端命令**，请在系统命令行 / Anaconda Prompt 中执行，不要写进 `.py` 文件用 IDE 运行。

**最短上手路径**：Tab1 数据导入（上传 `示例数据/示例气象数据.csv`，在第 2 步查看质量报告）→ Tab2 可视化分析 → **Tab4 报告导出**生成 Word 报告。Tab3 的「AI 读图解析」**不依赖已导入数据**，可随时上传一张天气图体验。完整操作见侧边栏「📖 用户使用手册」或 `docs/用户使用手册.md`。

---

## 🧪 测试

`tests/` 下为自测脚本。其中十一个可直接运行，无需安装 pytest（CI 的门禁就是用这种方式跑的）：

```bash
python -B tests/test_analyzer.py         # 预警检测与耦合分析 95 条
python -B tests/test_data_quality.py     # 数据质控 9 条
python -B tests/test_auth_session.py     # 登录会话 9 条
python -B tests/test_codec.py            # 报文解码
python -B tests/test_aqi.py              # AQI 断点表 / 分指数 / 综合指数 35 条
python -B tests/test_era5_guide.py       # ERA5 目录、参数和请求分批
python -B tests/test_manual.py           # 手册结构与内容契约 25 条
python -B tests/test_chart_reader.py     # 读图管线、编码策略与用量记账 45 条
python -B tests/test_vision_quota.py     # 读图配额与 schema 安全契约 26 条
python -B tests/test_supabase_backend.py # Supabase 后端契约 26 条
python -B tests/test_release_surface.py  # 版本/依赖/Secrets/CI 契约 18 条
```

其余用例用 pytest 运行全部（当前共 **728** 项，`tests/test_weather_wall.py` 依赖 pytest，其中的 AppTest 用例单跑需要登录态）。

```bash
pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
pytest tests -q
```

### 数据库安全契约的集成测试（staging）

`integration_tests/` 下有三条需要真实 Supabase 的用例：并发 `save_dataset` 配额、并发 `begin_outbound_call` 配额、邀请码函数执行权。默认跳过，**只在独立 staging 项目**上运行，配置方式见 `integration_tests/README.md`。

```bash
pytest integration_tests -q
```

**每次发布前一律跑一遍下面四项审计**，全部以退出码 0 为通过。不要按「这次改了什么」决定跑不跑：`check_py_vars` 曾因这条旧措辞（「改配色后另跑」）被连续几个版本漏跑，其间它一直报着一个误报，谁也没发现——长期存在的假阳性会训练人忽略检查。

```bash
python -B research/darkmode_contrast_probe.py   # 双主题 WCAG 对比度，须 0 项不达标
python -B research/check_py_vars.py             # CSS 变量引用是否有未定义项
python -B research/check_plotly_cssvar.py       # 图表是否误用了浏览器才认的 var()
python -B research/check_chart_colors.py        # 图表颜色是否为 Plotly 认可的实值
```

> 前三项是静态检查，第四项会真实调用图表函数并检查 figure 内的颜色属性，用于拦截「token 名泄漏进 Plotly」这类只在运行时才暴露的问题。

上游数据源会变，所以另有一项**联网**核对，建议每季度跑一次（不进 CI，避免上游故障导致流水线变红）：

```bash
python -B research/check_era5_variables.py --cache .cache-era5   # ERA5 变量名与 CDS 线上枚举
```

> 它通过 CDS 公开的 process 描述接口核对两件事：本地展示的变量名是否都真实存在（防上游改名）、标注为「不支持」的变量是否确实不在枚举中（防误导用户）。需要 CDS 账号与 API Key 才能下载数据，但这项核对**不需要任何凭据**。退出码 0 一致、1 不一致、2 联网失败（2 不等于通过）。

**发布后核对实际页面。** 以前曾发生 GitHub 已更新、线上仍显示 v2.3.0 旧页面的情况。请在原域名检查「气象分析工作台」登录页和邀请码注册切换，确认生产没有离线入口。登录后确认天气卡、导入和图表。若仍显示旧页面，在 Streamlit Cloud 对该应用执行 **Reboot app**，等待启动后刷新。

---

## 📊 数据格式

标准字段（列名不区分大小写，支持中英文别名自动识别）：

| 字段 | 含义 | 单位 |
|------|------|------|
| `timestamp` | 观测时间 | YYYY-MM-DD HH:MM[:SS] |
| `temperature` | 气温 | ℃ |
| `pressure` | 本站气压 | hPa |
| `humidity` | 相对湿度 | % |
| `wind_speed` | 风速 | m/s |
| `wind_direction` | 风向 | °（0–360） |
| `cloud_cover` | 总云量 | 成（0–10） |
| `visibility` | 能见度 | km |
| `precipitation` | 降水量 | mm |
| `weather_code` | WMO 天气现象代码 | 整数 |
| `station_id` | 站点编号 | 字符串 |

可直接下载 `templates/data_template.csv` 作为填写模板。

---

## 🌐 部署到 Streamlit Community Cloud（免费）

本仓库已按 Streamlit Cloud 规范准备好（`app.py` 在根目录、`requirements.txt`、`runtime.txt`、`.streamlit/config.toml` 齐全）。

`app.py` 使用 `st.App` 同端口挂载 `/workbench/`，不需要额外服务器。云端保留现有 Secrets，关闭 `WEATHER_LOCAL_PREVIEW`。若使用其他域名，请在 Secrets 顶层将 `WEATHER_ORIGIN` 设为该站精确的 HTTPS 来源，不含路径。Community Cloud 过滤应用 Cookie 和部分请求头，工作台用同源 POST 和仅存在于当前标签页内存中的随机会话标识。刷新、关闭页面或重启实例前请先保存或导出数据，重新进入时需要登录。旧站的完整回退点为 `rollback/streamlit-20261212`，可通过还原发布提交再重启恢复。

**代码更新后的发布步骤**：为避免多用户同时热重载时的模块导入竞争，生产配置关闭了文件监听。推送代码并确认 CI 通过后，在 Streamlit Cloud 的应用管理菜单选择 **Reboot app**，等待应用重新启动，再用真实页面核对登录与关键功能。重启会短暂中断访问并结束当前会话；仅推送代码不能确认新版本已生效。本地需要热重载时，可在启动前设置 `STREAMLIT_SERVER_FILE_WATCHER_TYPE=auto`。

1. 将本仓库推送到你的 GitHub 账号（见下方「推送代码」）。
2. 打开 [share.streamlit.io](https://share.streamlit.io)，使用 GitHub 登录。
3. 点击 **New app** → 选择本仓库 → 分支 `main` → 主文件填写 `app.py`。
4. 点击 **Deploy**，约 1–2 分钟后获得公开访问链接。

线上部署需配置 `SUPABASE_URL`、`SUPABASE_ANON_KEY`、`SUPABASE_SERVICE_ROLE_KEY` 和 `ADMIN_PASSWORD`。用户登录后才能查询天气与预报。

天气墙按坐标批量查询，天气缓存 15 分钟，空气质量预报缓存 30 分钟。手动刷新复用近 5 分钟的结果。卡片按最低温、最高温排列，优先采用北京时间当日的逐日数据或完整的 24 个整点。全天资料不足时，标明“未来24小时”，取同一来源的 24 个逐小时或 8 个三小时预报值。所需时次不完整时提示暂缺。Dynamical 的雨雪分类仅用于选择图景，混合或不明相态使用阴天图。

同一进程内，天气和空气质量分别按坐标合并正在进行的查询。重叠地点等待已有结果，其余地点按需组批。实际出站请求仍校验发起账户的配额。每个账户独立保存卡片数据，城市监测值依照各自地点重新匹配。失败后允许再次查询，仍遵守上游的限流等待时间。

空气质量优先使用 Open-Meteo 提供的 CAMS 预报。在服务端环境变量或 Streamlit Secrets 顶层设置 `OPENWEATHER_AIR_KEY` 可启用 OpenWeather 备用预报。未配置时自动跳过该渠道。缺少有效预报时，若有匹配城市的近期监测值，页面单独显示监测城市和时间。

排查 Open-Meteo 限流时，在服务端日志中查找含 `provider=Open-Meteo` 和 `status=429` 的行。每次上游拒绝记录一条，`at` 使用 UTC，`operation` 标明请求用途。`reason` 区分分钟、小时、日配额和并发限制，`reason_source` 标明依据是响应正文分类还是限额窗口推断，无法判断时为 `unknown`。`retry_after_s` 是上游建议等待秒数，`cooldown_s` 是预报服务实际采用的等待秒数。可用时记录窗口秒数、额度、剩余额度和重置时间戳，缺失的数值用 `-` 表示。不记录请求参数、账号、地址或响应原文。一次 429 无法单独证明共享出口上的其他应用用尽了额度。

**读图解析默认使用 [DeepSeek Flash](https://api-docs.deepseek.com/guides/vision/)**（`deepseek-flash`），也可选择 [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra)（`gpt-6.3-astra`，推理强度 `high`）。每次只调用所选模型。DeepSeek 通过官方 Chat Completions 接口流式接收 JSON。Astra 通过 Responses 接口提交一次后台任务，自动查询 180 秒后可手动取回。切换模型与导出不会重新生成。两种模型的输出上限均为 32,768 token，同时受本次预留预算约束，正文目标为 800 至 2,000 字。

在服务端环境变量或 Streamlit Secrets 顶层分别设置 `DEEPSEEK_API_KEY` 和 `OPENAI_API_KEY`。两家凭据独立，缺少所选服务商密钥时禁用生成。旧 Qwen 凭据不会用于 DeepSeek。独立工作台不加载 `.env.local`，仅旧版 Streamlit 入口支持用该文件补充本地密钥。

---

## 🔔 预警标准

预警阈值体系依据**中国气象局《气象灾害预警信号发布与传播办法》（第 16 号令）**的国家标准实现，覆盖高温、寒潮、大风、大雾、暴雨、霜冻、雷电、霾八类灾害的蓝/黄/橙/红四级。侧边栏「自定义检测阈值」面板提供**七组**输入：高温、大风、大雾、暴雨、霜冻、霾、雷电（雷电为时间窗口而非数值阈值）。默认值即国家标准值，修改后点「[OK] 应用自定义阈值」生效，仅影响当前会话；`analyzer.set_custom_thresholds()` 亦可在代码侧覆盖。

天气墙和数值预报从逐小时模式浓度按 HJ 633—2026 估算 AQI，标注为“模式估算”。城市监测值沿用发布值，不用于生成未来曲线。其他模块仍沿用 `config.AQI_STANDARD_LABEL` 和 `config.LIMIT_STANDARD_LABEL` 分别标注 AQI 计算口径与浓度达标限值。

---

## 📄 许可证

[MIT](LICENSE) © 2026 郑昊 (mine8108)

---

## 🔐 登录与多用户私有数据（Supabase）

平台已内置基于 Supabase 的邮箱密码登录，每位用户的数据按账号**私有隔离**。

### 1. 创建 Supabase 项目
- 注册 [supabase.com](https://supabase.com) → New Project。
- Authentication → Providers → Email：
  - 生产环境建议开启 `Confirm email`（线上已开启）；本地联调可临时关闭。
  - **关闭 `Allow new users to sign up`（允许公开注册）**：本平台采用「邀请码授权注册」，注册账号必须经管理员发放的邀请码、由服务端建账号，因此必须关闭公开注册。
- 复制 Project URL 与 `anon public` 密钥（Settings → API）。
- 复制 `service_role` 密钥（Settings → API，标记为 secret，**切勿在前端暴露**），用于服务端管理操作。

### 2. 建表与行级安全

- 新项目在 Supabase SQL Editor 执行 `sql/schema.sql`。已有项目先核查版本、授权差异和备份，待在途读图结算后在隔离库验证升级。数据库已为 `2026-12-12` 且权限自检通过时，无需因更换网站而重放 SQL。
- 当前版本检查 9 张表、4 条策略、17 个函数及审计序列。普通客户端只可读取本人的数据集、档案和读图计数，并可删除本人数据集。写入通过配额函数。缓存与邀请码由服务端处理。
- 旧版 `record_vision_usage` 已停止授权。自 2026-10-23 的账本版本起，应用须配套使用 `begin_vision_call` 和 `settle_vision_call`。回退站点时请保留新库权限和账本。

读图现在先原子预留每日剩余预算，再发起模型请求，同一用户通常同时只允许一笔在途调用。可信用量到达后幂等结算并释放余量；超时或缺少可靠用量时按全额预留预算计入配额。配额服务不可用、结算服务未配置、供应商拒绝输出预算参数时停止调用。`SUPABASE_SERVICE_ROLE_KEY` 还用于可信结算，必须仅存在于服务端。进程中断后未结算的预留不会自动返还，当日新调用受限，次日使用新账期；不要未经核账直接清零。

本地 PostgreSQL 行为验证可单独执行，使用 PGlite 运行仓库实际 SQL，不连接生产项目：

```bash
npm ci --prefix tests/sql --ignore-scripts --no-audit --no-fund
npm test --prefix tests/sql
```

### 3. 配置密钥
- 本地：复制 `.streamlit/secrets.toml.example` 为 `.streamlit/secrets.toml` 并填入。
- Streamlit Cloud：Settings → Secrets 粘贴：
  ```
  SUPABASE_URL = "https://xxxx.supabase.co"
  SUPABASE_ANON_KEY = "eyJ..."              # anon public 密钥（可前端暴露）
  SUPABASE_SERVICE_ROLE_KEY = "eyJ..."     # service_role 密钥（仅服务端，严禁泄露）
  ADMIN_PASSWORD = "你的管理员密码"          # 管理员面板解锁密码
  ```
  可选项见 `.streamlit/secrets.toml.example`。读图使用 `DEEPSEEK_API_KEY` 和 `OPENAI_API_KEY`，按需配置。若还有旧版 Terra 或 Sol 任务待取回，请保留原 OpenAI 服务地址和密钥，直至任务结算完成。

### 4. 部署
- `requirements.txt` 已加入 `supabase`，推送至 GitHub 后 Streamlit Cloud 自动安装。
- 未配置密钥时页面会提示如何设置，不会崩溃。

### 5. 邀请码注册与存储配额
- **注册授权**：公开注册已关闭。管理员在登录页底部「🔧 管理员入口」输入 `ADMIN_PASSWORD` 解锁后，可生成邀请码（128 bit、每码一次性、默认 7 天有效）发给用户；管理员可一键作废全部未使用邀请码。用户注册时填邀请码 → 服务端校验并建账号 → 自动登录。
- **存储配额**：每位用户默认 10 MB（数据以 CSV 文本存于 `datasets.csv_text`，名称字节也计入）。保存数据集前按 `OCTET_LENGTH(csv_text) + OCTET_LENGTH(name)` 累计校验，超额拒绝并提示。管理员可在面板内按用户调整配额（MB）。
- 侧边栏实时显示「☁️ 云存储 已用 / 配额 MB」进度条，30 秒缓存，保存/删除后自动失效。

### 6. 保活与备份
- `.github/workflows/keep-alive.yml` 每 6 小时 ping 一次 Streamlit 与 Supabase REST。需要在 GitHub 仓库 Settings → Secrets 配置 `SUPABASE_URL` 与 `SUPABASE_ANON_KEY`（anon key 可公开）；未配置时 Supabase ping 会自动跳过。
- 备份按 Supabase 当前计划的保留策略执行。重要数据建议定期 `pg_dump` 或升级计划，并至少做一次恢复演练。

### 使用说明
- 未登录只显示登录/注册页；登录后进入主程序。
- 导入数据后点「💾 保存到云端」，数据存到本人账号下。
- 重新登录会自动载入最近一次保存的数据集；侧边栏「📂 我的数据集」可切换/删除。
- 退出登录会清空当前会话的工作数据，避免串号。
