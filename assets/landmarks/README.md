# 城市目录与图景

工作台从 [places.json](places.json) 读取 300 个地点，用于地名查找和模式预报选点。地点坐标不代表观测站位置。已有城市沿用工作台原有经纬度，以兼容账户关注名单。查询时按纬度和经度识别地点，地标还需与 [catalog.json](catalog.json) 的名称或别名匹配。

2026 年 12 月 13 日核对目录。地级市名称与代码取自 [modood 中国行政区划数据](https://github.com/modood/Administrative-divisions-of-China/blob/master/dist/cities.json) 中 293 条市级记录，另保留四个直辖市、香港、澳门和台北。地区、别名和坐标参考[和风天气常用地区列表](https://github.com/qwd/LocationList/blob/master/China-City-List-latest.csv) v202506200，补入本项目常用拼音和地标别名。台北的编码仅作目录检索。

[scenes.json](scenes.json) 记录晴、多云、阴、雨、雾各 41 幅，雪 27 幅，另有 7 幅通用天空。41 城各有晴夜、阴夜、雨夜 3 幅专属灯光图，共计 362 幅。卡片优先使用 1024 像素宽的 AVIF，兼容图为 720 像素宽的 WebP。浏览器按支持情况选一张，各自不超过 85 KiB。进入预报后使用原始像素尺寸的 WebP 大图，文件名中的 12 位版本号取自各文件的 SHA-256。颜色与尺寸用于延伸预报页宽幅背景。图景为项目插画，不能代替实况照片。

更新素材时分别校验 `static/weather/art/cards/` 和 `static/weather/art/scenes/`，同步修改文件名与清单。`python tools/package_web.py` 会检查图景内容和版本是否一致。带版本的插画返回一年的缓存期限及 `immutable`、`no-transform`，要求中间缓存保留预编码的 AVIF 和 WebP 质量。账户接口不缓存。目录不会预请求天气或图片。晴夜使用同城 `-clear-night`，晴间多云、多云与阴夜使用 `-overcast-night`，各类雨夜使用 `-rain-night`。专属夜图直接显示，雾、雪和缺少专属夜图的场景保留原有夜间处理。普通城市仍使用无地标的天空。大雨、强阵雨、强雷雨和强雷雨伴冰雹使用雨景和网页雨幕，保留资料源天气名称。未给出强度的降水不加雨幕。
