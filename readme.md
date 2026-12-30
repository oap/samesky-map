# 同世地图 (SameSky Map)

> 原来他们曾活在同一片天空下。

[![License: MIT](https://img.shields.io/badge/Code_License-MIT-blue.svg)](./LICENSE)
[![Data License](https://img.shields.io/badge/Demo_Data-CC_BY--NC--SA_4.0-lightgrey.svg)](#数据来源与许可协议)

**同世地图（SameSky Map）** 是一个纯前端、零后端的历史人物时空对比互动地图。选择两位历史人物并拖动时间轴，直观查看他们在同一年份的**年龄、所在地理位置、当年经历与直线距离**，打破传统历史学习中“时间扁平化”和“中外割裂”的错觉。

- **在线体验**：[https://oap.github.io/samesky-map/](https://oap.github.io/samesky-map/) *(开启 GitHub Pages 后生效)*
- **经典瞬间示例**：
  - `744 年`：43 岁的李白与 32 岁的杜甫在洛阳同城相遇
  - `1840 年`：55 岁的林则徐在广州虎门，5 岁的慈禧还在北京胡同里
  - `1687 年`：33 岁的康熙在紫禁城，44 岁的牛顿在剑桥发表《自然哲学的数学原理》

---

## 核心特性

- **经典同框预设**：一键切换多组最具时空反差感的历史人物组合，也支持任意自由混搭。
- **生命交集高亮**：时间轴自动计算并高亮显示两人的**共同在世区间**。
- **实时空间连线**：地图动态绘制两人连线并计算直线距离，相距 30 公里以内触发 **同城相遇** 提示。
- **公元前年份支持**：内置负数年份格式化，无缝兼容春秋战国等早期历史人物。
- **URL 瞬间分享**：支持通过 URL 参数（如 `?a=linzexu&b=cixi&y=1840`）直接定位并分享指定同框画面。
- **多语言免 Key 底图**：默认使用 OpenFreeMap 矢量底图（中文优先、英语兜底），右上角支持一键切换 `中文 / 中英 / EN` 以及 Esri / OSM 备用底图。
- **单人历史轨迹与迁徙路线**：支持在「双人同框」与「单人轨迹」模式间切换，单人模式展示已走过实线 / 未来虚线迁徙路径、可点击途经节点圆点、底部生平足迹节点条与累计迁徙里程；双人模式也可按需点击「轨迹」叠加显示两人迁徙路线。
- **搜索选人与“啊哈”发现**：轻量搜索选择器支持按姓名、朝代、地名与年份检索（每次最多渲染 60 条，兼容 IME 输入法），并提供「仅看与 A 同世」筛选和「🎲 发现同框」按钮用于挖掘中外或同城“啊哈”案例。

---

## 本地运行

项目为纯静态网页，无需安装 Node 依赖或构建工具：

```bash
git clone git@github.com:oap/samesky-map.git
cd samesky-map

# 启动本地静态服务器（指向 docs/ 目录）
python3 -m http.server 8000 -d docs
```

在浏览器访问 `http://localhost:8000` 即可预览。

如需从本地 CBDB SQLite 数据库重新导出中国历代人物数据（方案 A：导出全部有明确迁徙轨迹且清洗后 ≥ 2 站的人物，默认紧凑 JSON 输出；依赖 `opencc-python-reimplemented` 做繁转简）：

```bash
.venv/bin/python scripts/export_cbdb.py --db cbdb.db --out docs/data/people.json
```

如需通过 Wikidata SPARQL 离线 ETL 重新导出世界历史人物数据（默认使用高速 QLever 端点，也可加 `--endpoint https://query.wikidata.org/sparql`）：

```bash
# 试验性导出前 150 位高知名度人物
.venv/bin/python scripts/export_wikidata.py --min-sitelinks 80 --limit 150 --out docs/data/world_people.json

# 扩展至更多人物（例如 sitelinks >= 50）
.venv/bin/python scripts/export_wikidata.py --min-sitelinks 50 --limit 3000 --out docs/data/world_people.json
```

---

## 项目文件结构

```text
samesky-map/
├── docs/
│   ├── index.html          # 前端主页面（Leaflet + OpenFreeMap 矢量底图，支持 GitHub Pages）
│   └── data/
│       ├── people.json       # CBDB 导出的中国历代有轨迹人物数据（方案 A：4,691 人，紧凑 JSON）
│       └── world_people.json # Wikidata 离线 ETL 导出的世界历史人物数据（试验性前 150 人）
├── scripts/
│   ├── export_cbdb.py      # 从本地 CBDB SQLite 清洗并导出标准 JSON 的脚本
│   └── export_wikidata.py  # 从 Wikidata SPARQL 按 wikibase:sitelinks 离线导出的 ETL 脚本
├── .gitignore              # 忽略本地数据库、压缩包、虚拟环境与系统文件
├── readme.md               # 项目说明文档
└── LICENSE                 # MIT 源代码开源协议
```

> 本地原始数据库 `cbdb.db`、下载的压缩包（`data/latest.zip`、`data/latest/`）及 Python 虚拟环境（`.venv/`）已通过 `.gitignore` 忽略，不纳入版本控制。

---

## 项目架构与数据规范

前端代码与历史人物数据完全解耦，采用统一的轻量化 JSON Schema（支持任意数据源接入）：

```json
{
  "id": "libai",
  "name": "李白",
  "short": "白",
  "era": "唐",
  "birth": 701,
  "death": 762,
  "timeline": [
    {
      "start": 744,
      "end": 745,
      "place": "洛阳",
      "lat": 34.62,
      "lng": 112.45,
      "note": "赐金放还，在洛阳与杜甫初遇"
    }
  ]
}

```

* 公元前年份使用负数表示（例如 `-551` 代表公元前 551 年）。
* 后续扩展 `data/*.json` 时，可使用 `scripts/validate_data.py` 自动校验年份连续性与经纬度合法性。

---

## 开发路线图 (Roadmap)

* [x] **v0.1 原型上线**：Leaflet 交互地图、时间轴交集高亮、距离计算与 URL 分享。
* [ ] **v0.2 数据接入与搜索**：接入 CBDB 清洗脚本跑通数百位中国历代人物，升级带拼音/朝代过滤的模糊搜索框，绘制人物一生迁徙轨迹线。
* [ ] **v0.3 独立数据集与社区化**：替换为完全独立整理的开放数据集（覆盖春秋战国至民国 + 世界名人），支持 3–4 人同框及一键生成分享卡片。

---

## 数据来源与许可协议

本项目严格区分**源代码**与**演示数据**的授权协议：

1. **源代码**：采用 MIT License 开源，可自由使用、修改与分发。
2. **历史人物数据**：
* **中国历代人物数据**（`docs/data/people.json`）：源自 **中国历代人物传记资料库（CBDB）**（哈佛大学费正清中国研究中心、北京大学中国古代史研究中心、中研院历史语言研究所联合维护），遵循 **CC BY-NC-SA 4.0（署名-非商业性使用-相同方式共享）** 协议。
* **世界历史人物数据**（`docs/data/world_people.json`）：通过 Wikidata SPARQL 离线提取（基于 `wikibase:sitelinks` 筛选），遵循 **CC0 1.0 公共领域贡献协议**。



---

## 参与贡献

欢迎通过 Issue 或 Pull Request 参与共建：

* 推荐有趣的“打破时间错觉”历史人物组合
* 纠错现有年表中的时间、地点或坐标误差
* 改进前端交互体验与移动端适配

