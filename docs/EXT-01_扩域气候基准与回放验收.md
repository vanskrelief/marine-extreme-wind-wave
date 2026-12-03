# 扩域气候基准与回放验收

2026-11-11，完成 2001–2020 年 10 月、11 月共 40 个月的扩域风浪配对核验。80 份来源文件包括 48 份 CDS 原始文件、1 份 CDS 空间裁剪文件、24 份 Earth Data Hub 导出和 7 份带精度压缩说明的 Earth Data Hub 导出。每月收据记录两份原始文件及各自 SHA-256，组员交付文件同时绑定交付清单。[40 个月输入清单](../data/processed/era5/expanded_climatology/n00_n60_e100_e180/v1/download_manifest.json)

统一按 UTC 3 小时、0.5°、`121 × 161` 原格点配对。所有来源核对年月时次、原坐标、变量、单位和小域重叠区缺测分布。CDS 保留原有逐值容差，Earth Data Hub 保留同格点的实际数值差异。重叠区 Earth Data Hub 风分量最大差异为 0.01128 m/s，有效波高为 0.00390 m，缺测位置一致。

| 月份 | 每格预期时次 | 风速 P95 与旧小域最大差异 | 波高 P95 与旧小域最大差异 |
|---|---:|---:|---:|
| 10 月 | 4,960 | 0.004138 m/s | 0.001834 m |
| 11 月 | 4,800 | 0.003775 m/s | 0.001618 m |

按月份发布 P95、P99 和有效样本计数。独立排序与线性插值复算覆盖每月全部 19,481 个格点，四项分位数与发布数组逐值一致。旧小域重叠的 841 个格点中，风速和浪高阈值的缺测位置也分别一致。[基准清单与独立复算](../data/processed/era5/expanded_climatology/n00_n60_e100_e180/v1/baseline/manifest.json)

## 四轮事件识别

| 起报 UTC | 区域事件数 | 11 月有效时次 | 旧小域共同可分析格点时次 | 联合超阈分类差异 |
|---|---:|---:|---:|---:|
| `2026102812` | 9 | 0 | 17,275 | 0 |
| `2026102818` | 9 | 0 | 17,275 | 0 |
| `2026102900` | 13 | 1 | 17,275 | 0 |
| `2026102906` | 15 | 3 | 17,275 | 0 |

四轮识别出的事件均在旧小域格点范围之外。各轮的事件掩膜、180°E 轮廓处理、UTC 月份阈值选择和缺测标记通过复核。另用内存测试阈值验证合法零事件与缺月阈值的处理。扩域预报对应时刻的海冰覆盖记为未知。[事件发布及逐轮回执](../outputs/member_B_expanded_forecast_pilot_v1/releases/5c6a0b20227bab1be8b4c6bbfb04806792bc33384ebf20c27ff90ce3affedb9e/manifest.json)

## 扩域预览验收

已从独立扩域预览入口核对播放暂停、10 月至 11 月切帧、真实事件轮廓、180°E 与西南边界点选和域外点击。浏览器实际下载的点位 ZIP 有 25 行逐时数据，四个内容文件与对应发布版本逐项一致。[预览清单](../outputs/member_C_expanded_vis_preview_v1/preview_entry.json) · [浏览器回执](../outputs/member_C_expanded_vis_preview_v1/browser_event_validation.json) · [点位下载样例](../outputs/member_C_expanded_vis_preview_v1/browser_event_point.zip)

在本机无头 Chrome 的软件 WebGL 测试中，完整通过的一次首图为 2.46 秒，五次换帧提交为 0.11–0.46 秒，东边界首次点选为 1.15 秒。较早一次测试记录到首图 8.73 秒和一次 4.25 秒的换帧，后续因验收脚本语法错误中断。现有结果保留为扩域独立预览，常规入口接入待性能复验。

本地预览启动命令如下。

```powershell
.\.venv-wind\Scripts\python.exe -X utf8 -B -m streamlit run scripts/preview_expanded_vis.py --server.address 127.0.0.1 --server.port 8511
```

已导入资料可从项目根目录继续计算、事件识别及预览生成。

```powershell
.\.venv-wind\Scripts\python.exe -X utf8 -B -u scripts/run_expanded_climatology_pipeline.py --from-verified-data
```

## 原系统接入

在项目根目录运行 `run_project.bat`。原「预报事件」默认打开扩域，提供单轮预报、回放和指定有效时刻的更新对比。「原研究区」选项可打开既有预报、事件和回验资料。扩域对比使用同一有效时刻、两版共同覆盖的原格点，轮廓按起报版本叠加。

「历史分析 → 事件详情」提供 0–60°N、100–180°E 扩域视图。案例地图标明历史风浪资料的实际覆盖边界，沿用既有目录和台风路径。预报和历史地图可切换全球视角，离线时显示 Natural Earth 全球陆地。

已有三小时自动更新任务从完成核验的 IFS 原始归档生成扩域发布，并在每轮验证完成后原子更新轮次索引。首次从本地完整归档生成 `2026111012`、`2026111018`、`2026111100`、`2026111106` 四轮，分别识别 15、18、16、14 个区域事件。每轮重新核验 75 份 GRIB，与旧小域逐值比对风浪物理量、有效时间和缺测掩膜。10 月、11 月按 UTC 有效时间使用各自 P95。缺阈值月份显示风浪物理场，超阈与事件分析标为资料不足。扩域预报的台风关联后续接入。[扩域轮次索引](../outputs/member_B_expanded_forecasts/cycles.json)

原入口的浏览器验收覆盖历史扩域视图、离线全球底图、跨月播放、事件轮廓、边界点选和实际 ZIP 下载。本机无头 Chrome 软件 WebGL 下，选中归档轮次至首图约 5.65 秒，换帧约 0.52–1.14 秒。[原入口浏览器回执](../outputs/member_C_expanded_vis_preview_v1/integrated_browser_event_validation.json)

常规入口浏览器验收命令如下。

```powershell
node scripts/check_expanded_vis_browser.cjs http://127.0.0.1:8501 --integrated
```
