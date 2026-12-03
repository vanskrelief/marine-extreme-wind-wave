# Intelligent Extreme Wind and Wave Event Analysis System for Marine Environmental Safety

面向海洋环境安全保障的极端风和浪事件的智能分析系统

系统依据 ERA5 历史资料建立逐月阈值，使用 ECMWF IFS 风浪预报识别复合极端事件。Streamlit 界面提供风浪地图、全球事件目录、预报版本对比和历史案例，支持点位诊断、事件回放及报告导出。

## 数据快照

运行需要下载与源码版本对应的数据包，并将下列内容解压到仓库根目录，使 `data/`、`outputs/` 与 `src/` 同级。

| 路径 | 用途 |
| --- | --- |
| `data/` | 已发布阈值、历史案例风浪数据和台风路径、预报更新所需的 IFS 原始归档 |
| `outputs/` | 发布索引、风浪格点帧、点位统计、区域事件、历史回放和关联材料 |
| `config/forecast_active_source.json` | 与数据快照匹配的活动预报指针 |
| `config/automatic_forecasts_inputs/` | 既有发布引用的输入配置快照 |

当前目录是源码发布版。配套数据包的下载链接将在数据发布后补充。项目成员持有现行本地副本时，可从该副本复制上表列出的数据和配置。源码自带历史路径映射，合并数据时使用仓库内的 `share_path_map.json`。

对应的本地数据快照包含 67 个扩域归档轮次和 4 个固定演示发布。全球事件目录收录 2026 年 11 月 10 日至 26 日的 63 轮预报，标准历史目录提供 10 个案例窗和 36 条事件，地图还提供 7 个扩域历史回放。页面时间以 UTC 标示。

## Windows 安装与启动

使用 64 位 Python 3.12，在仓库根目录打开 PowerShell。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run src/member_c/app.py --server.address 127.0.0.1 --server.port 8501
```

如果使用自带的 Python 3.12 环境，可用该解释器运行 `python -m venv .venv`。服务启动后，打开 [本地页面](http://127.0.0.1:8501/)。安装完成后也可以双击 `run_project.bat`。

发布索引和数据文件使用 SHA-256 校验。请配套解压完整的数据快照，保留其中的相对路径和文件原始内容。卫星底图需要联网，本地海岸线资源随源码提供。

## 手动更新预报

在配套数据已就位的仓库根目录执行。更新使用 ECMWF Open Data，需要联网。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-development.txt
.\.venv\Scripts\python.exe -X utf8 -m src.member_b.automatic_forecasts --once
.\.venv\Scripts\python.exe -X utf8 -m src.member_b.automatic_forecasts --status
```

更新程序下载近期完整轮次，分析并校验后发布到 `outputs/`。发布完成后，在地图或预报版本对比里选择新的起报轮次。若会话出现「切换到新扩域发布」，点选后可载入新结果。全球事件目录目前使用 2026 年 11 月 10 日至 26 日的固定窗口。

全球阈值当前覆盖 10 月和 11 月。其他月份可以浏览可用的物理风浪场，极端事件分析会标注阈值覆盖情况。

## 数据口径与地图资源

- [事件识别规则](docs/事件识别规则_v0.1.md)
- [成员 A 数据口径](docs/成员A第二阶段数据口径_v1.md)
- [成员 B 到成员 C 的交接说明](docs/成员B第三阶段最终交付_B到C接入说明.md)
- [海岸线与本地地图资源](assets/map/README.md)
- [MapLibre 许可证](assets/map/vendor/LICENSE-maplibre.txt)