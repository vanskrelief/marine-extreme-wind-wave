# Intelligent Extreme Wind and Wave Event Analysis System for Marine Environmental Safety

面向海洋环境安全保障的极端风和浪事件的智能分析系统

## 项目简介

本项目面向海洋环境安全保障，结合 ERA5 历史气候基准与 ECMWF IFS 风浪预报。在同一格点、同一时刻，风速和有效波高同时超过各自的月度 P95 阈值时，系统通过空间连通和时间追踪识别区域性极端风浪事件。用户可以查看事件的位置、范围、持续时间和峰值，以及这些指标随预报版本的变化。

## 功能展示

### 风浪事件地图

在三维地图上切换风速和有效波高，沿时间轴回放预报过程。点选格点可查看风浪数值，选择事件可查看范围、峰值和逐时演变。

![风浪事件地图全屏展示，包含风矢量、事件轮廓和回放时间轴](docs/images/wind-wave-event-map.png)

*2026 年 11 月 26 日 06:00 UTC 起报的风速回放。白色轮廓为画面所示时刻的事件范围。*

### 全球事件目录

按有效时间浏览全球事件分布，可高亮或隐藏指定起报版本，并从地图上的事件点打开详情。图例用颜色区分预报提前量。

![全球事件目录全屏展示，包含有效时间筛选、起报版本和事件代表点](docs/images/global-event-catalog.png)

*2026 年 11 月 21 日至 22 日的时段概览。地图上的点是各事件在所选时段内的峰值代表点。*

### 其他功能

- **预报版本对比**。选定同一有效时刻，对比不同起报版本的同一格点风速、有效波高和事件范围。
- **历史案例回放**。回放已收录的台风案例，结合历史风浪场、台风路径和事件轮廓查看过程。
- **事件分析与报告**。查看风浪峰值、持续时间和逐时过程，导出事件分析报告。

## 下载运行数据

1. 从 [运行数据 Release `runtime-data-20261126-v1`](https://github.com/vanskrelief/marine-extreme-wind-wave/releases/tag/runtime-data-20261126-v1) 下载配套源码 **`marine-extreme-wind-wave-source.zip`**。
2. 在同一页面下载全部 `runtime-data-20261126-v1-part*.zip`（共 33 卷）和 `runtime-data-20261126-v1-manifest.json`。

配套源码 ZIP 对应已验证的公开版数据清单。GitHub 自动生成的 **Source code (zip)** 保存了原标签的历史提交。

将配套源码 ZIP 解压到短路径，例如 `D:\mww`。数据分卷和清单放在同一个下载目录，例如 `D:\mww-data`。数据下载约 **40 GiB**，解压后约 **56 GiB**。若下载和解压使用同一磁盘，需为两者合计预留空间。

已使用 GitHub CLI 登录的用户可批量下载分卷和清单。

```powershell
gh release download runtime-data-20261126-v1 --repo vanskrelief/marine-extreme-wind-wave --pattern 'runtime-data-20261126-v1-part*.zip' --pattern 'runtime-data-20261126-v1-manifest.json' --dir 'D:\mww-data'
```

进入解压后的**源码根目录**，用 Python 3.12 按下面的顺序先核对每个 ZIP 的 SHA-256，再将所有 ZIP 解压到当前目录。各卷可单独打开，合起来是一套完整数据。如果 `python` 已指向 Python 3.12，可在解压命令中用 `python` 替换 `py -3.12`。

```powershell
$download = 'D:\mww-data'
$tag = 'runtime-data-20261126-v1'
$manifestPath = Join-Path $download ($tag + '-manifest.json')
$manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.tag -ne $tag -or $manifest.revision -ne 'public-r1' -or @($manifest.parts).Count -ne 33) {
    throw '数据清单的版本或分卷数不匹配。'
}
foreach ($part in $manifest.parts) {
    if ($part.filename -notmatch '^runtime-data-20261126-v1-part[0-9]{2}\.zip$') {
        throw '清单包含意外的分卷文件名。'
    }
    $zip = Get-Item -LiteralPath (Join-Path $download $part.filename) -ErrorAction Stop
    if ($zip.Length -ne $part.bytes -or (Get-FileHash -LiteralPath $zip.FullName -Algorithm SHA256).Hash -ine $part.sha256) {
        throw "校验失败，请重新下载 $($part.filename)"
    }
}
foreach ($part in $manifest.parts) {
    py -3.12 -m zipfile -e (Join-Path $download $part.filename) (Get-Location).Path
    if ($LASTEXITCODE -ne 0) { throw "解压失败：$($part.filename)" }
}
```

解压后，`data/`、`outputs/` 与 `src/` 应在同一级目录。数据包也包含 `config/forecast_active_source.json` 及 `config/automatic_forecasts_inputs/`，用于还原配套的预报发布入口和更新记录。

这份快照包含 67 个扩域归档轮次和 4 个固定演示发布。全球事件目录收录 2026 年 11 月 10 日至 26 日的 63 轮预报，标准历史目录提供 10 个案例窗和 36 条事件，地图还提供 7 个扩域历史回放。页面时间以 UTC 标示。

公开版保留预报、事件和历史回放结果，将人工判读姓名改为代号，将历史资料的本机路径改为可移植路径。公开包省略本机工作日志，外部网页通过原始链接提供。公开版清单记录分卷的实际 SHA-256，配套源码对需要迁移的历史清单保留逐文件校验。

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

- **风浪预报**。© European Centre for Medium-Range Weather Forecasts (ECMWF)。原始预报来自 [ECMWF IFS Open Data](https://www.ecmwf.int/en/forecasts/datasets/open-data)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用。项目对变量、区域和预报时效进行选取与处理，并派生地图、事件目录和统计结果。
- **ERA5 再分析**。包含修改后的 Copernicus Climate Change Service 信息。原始 [ERA5 单层逐小时数据](https://doi.org/10.24381/cds.adbb2d47) 由 ECMWF 为 C3S 生产。扩域数据还使用 DestinE Earth Data Hub 的 [大气单层](https://earthdatahub.destine.eu/collections/era5/datasets/era5-single-levels-atmosphere)和[海浪单层](https://earthdatahub.destine.eu/collections/era5/datasets/era5-single-levels-ocean-waves)产品。各数据集许可见来源页面。项目对数据进行裁剪、网格与时间整理，并派生月度阈值及历史事件结果。
- **热带气旋路径**。使用 [JMA/RSMC Tokyo 最佳路径资料](https://www.jma.go.jp/jma/jma-eng/jma-center/rsmc-hp-pub-eg/besttrack.html)、[NOAA/NCEI IBTrACS v4r01](https://doi.org/10.25921/82ty-9e16) 和 [NOAA/NHC ATCF](https://www.nhc.noaa.gov/data/#atcf)。JMA 的原始台风通报由 [NII Digital Typhoon](https://agora.ex.nii.ac.jp/cps/jmaxml/) 归档。项目将路径与风浪数据对齐，并据此关联事件。
- **历史参考资料**。[Digital Typhoon 台风案例页](https://agora.ex.nii.ac.jp/digital-typhoon/summary/wnp/l/202626.html.en)及 [CCF 推荐目录](https://www.ccf.org.cn/Academic_Evaluation/By_category/)由各来源网站提供。
- [事件识别规则](docs/事件识别规则_v0.1.md)
- [成员 A 数据口径](docs/成员A第二阶段数据口径_v1.md)
- [成员 B 到成员 C 的交接说明](docs/成员B第三阶段最终交付_B到C接入说明.md)
- [海岸线与本地地图资源](assets/map/README.md)
- [MapLibre 许可证](assets/map/vendor/LICENSE-maplibre.txt)
