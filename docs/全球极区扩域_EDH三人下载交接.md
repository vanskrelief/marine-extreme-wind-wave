# 全球极区扩域｜Earth Data Hub 三人下载交接

**日期** 2026-11-24　**数据** ERA5 逐小时单层风场与海浪　**交付** 每人 1 个 ZIP 和对应的 SHA-256 文件

本次补齐北纬 60°–90°和南纬 60°–90°的全部经度，供极端风浪项目构建极区历史基准、历史回放和预报事件。现有系统已覆盖 60°S–60°N 及全部经度。组长分配组别、接收并解压交付包，三位组员各负责一组下载。

## 1. 领取分工

| 组别 | 经度范围（度东，左闭右开） | 0.25° 风场首末经度 | 0.5° 海浪首末经度 | 下载数量 | 压缩包 |
| --- | --- | --- | --- | ---: | --- |
| `G1` | `[0, 120)` | `0–119.75` | `0–119.5` | 160 | `ERA5_EDH_POLAR_2001-2020_ON_G1.zip` |
| `G2` | `[120, 240)` | `120–239.75` | `120–239.5` | 160 | `ERA5_EDH_POLAR_2001-2020_ON_G2.zip` |
| `G3` | `[240, 360)` | `240–359.75` | `240–359.5` | 160 | `ERA5_EDH_POLAR_2001-2020_ON_G3.zip` |

- 每组下载两个纬带。`N` 为 **90°N 到 60°N**，`S` 为 **60°S 到 90°S**。两端均列入目标坐标，纬度从北到南排列。±60° 是与旧域的共同边界，供接收方核对。360° 与 0° 是同一条经线，只保留 0°。
- 每组覆盖 **2001–2020 年**，每年 **10 月、11 月**，每个年月 **南北各风、浪两份**，即 `20×2×2×2 = 160` 份，三组合计 **480 份**。
- 用有本机终端权限的 Agent 打开一个空目录，例如 `D:\era5_polar_G1`，把这一个 Markdown 放进去。组长发给你的组别决定全部文件。开始前把下面提示里的 `G1` 换成自己的组别。

> 我是 G1。请读完《全球极区扩域_EDH三人下载交接.md》，按原样提取附录脚本，在当前空目录创建独立 Python 环境，执行离线清单并核对我的 160 个文件。账号注册和密钥配置由我本人完成。配置后先完成并验证 2012 年 10 月南北两块的风、浪共四份，试下载通过后继续本组全量下载。断网后从同一个工作目录续跑，完成后运行离线验收和打包，回报文件数、SHA-256、ZIP 位置及任何异常。请保留已验收的进度，并避免在聊天、日志和交付包中泄露我的密钥。

## 2. 第一次登录 EDH 并配置个人 API key

1. 打开 **Earth Data Hub**，点右上角 **Sign in**，进入 DestinE Platform 登录页。已有 DestinE 账号就直接登录。没有账号时，按登录页的 **Register** 创建免费账号，按页面要求完成邮件验证和条款确认，再回到 EDH 登录。 [Earth Data Hub 官网](https://earthdatahub.destine.eu/) · [DestinE 官方注册说明](https://platform.destine.eu/support-pages/user-registration/)
2. 登录后进入 **Quota & API Keys**，使用默认 API key 或生成一个专供本次使用的 key。账号和 API key 由各组员分别使用。网站上的目录页用于确认产品，实际取数通过脚本读取 EDH Zarr 的所需分块。 [Quota & API Keys](https://earthdatahub.destine.eu/quota-api-keys) · [官方数据访问说明](https://earthdatahub.destine.eu/docs/data-access.html)
3. 把以下配置存入本机**当前用户的主目录**。Windows 用 `%USERPROFILE%\_netrc`，macOS/Linux 用 `~/.netrc`。本人用文本编辑器替换两处 `<你的EDH_API_KEY>`，原有其他服务的配置继续保留。文件用纯文本保存，检查文件名没有 `.txt` 后缀。实际密钥只在本机用户配置中填写，配置好后告诉 Agent「已配置」。 [EDH 官方 netrc 示例](https://earthdatahub.destine.eu/docs/data-access.html#access-protected-datasets)

```text
machine data.earthdatahub.destine.eu
  login edh
  password <你的EDH_API_KEY>

machine api.earthdatahub.destine.eu
  login edh
  password <你的EDH_API_KEY>
```

Windows PowerShell 可用下列命令打开正确路径，然后在记事本手动填写和保存。已有文件会直接打开。

```powershell
$edhNetrcPath = Join-Path $env:USERPROFILE '_netrc'
if (-not (Test-Path -LiteralPath $edhNetrcPath)) {
    New-Item -ItemType File -Path $edhNetrcPath | Out-Null
}
notepad.exe $edhNetrcPath
```

macOS/Linux 保存后可运行 `chmod 600 ~/.netrc`。API key、账号密码和验证码不发到聊天或群里，也不随 ZIP 交付。若误发真实 key，在网页撤销并重新生成，再更新本机文件。

## 3. 下载的数据口径

| 文件类型 | EDH 产品及变量 | 两个半球各自的原生目标网格（纬度 × 经度） | 单位 |
| --- | --- | --- | --- |
| `wind` | ERA5 hourly data on single levels – atmosphere，`u10` 和 `v10` 合存 | 0.25°，`121×480` | `m/s` |
| `wave` | ERA5 hourly data on single levels – ocean waves，`swh` | 0.5°，`61×240` | `m` |

`swh` 是风浪与涌浪合成有效波高。沿用上一轮使用的两个 `v0.zarr` 源。 [ERA5 大气产品](https://earthdatahub.destine.eu/collections/era5/datasets/era5-single-levels-atmosphere) · [ERA5 海浪产品](https://earthdatahub.destine.eu/collections/era5/datasets/era5-single-levels-ocean-waves)

```text
wind  https://data.earthdatahub.destine.eu/era5/era5-single-levels-atmosphere-v0.zarr
wave  https://data.earthdatahub.destine.eu/era5/era5-single-levels-ocean-waves-v0.zarr
```

- 取整月每天 **00、03、06、09、12、15、18、21 UTC** 的瞬时值。10 月 **248 帧**，11 月 **240 帧**。时间维为 `valid_time`，各文件按 `valid_time, latitude, longitude` 排列。
- 交付原生网格上的 `float32` NetCDF，按精确坐标抽取，用无损压缩保存 EDH 解码值。接入时由组长端把风分量精确抽到 0.5°，再算 `hypot(u10, v10)`。下载端保留 `u10`、`v10` 和 `swh`，不要另做月平均、重网格或阈值。
- `swh` 源缺测按 NaN 保留。极区海冰、陆地或源覆盖原因可使部分格点乃至极点整行缺测。有效波高应非负，两个风分量应为有限值。若预期的极点坐标本身缺失、整个扇区整月完全无有效海浪值，或遇到缺块异常，记录源坐标和失败文件后联系组长复核。不要自行添加经纬度、补零、插值或换源。 [ECMWF ERA5 数据说明](https://confluence.ecmwf.int/pages/viewpage.action?pageId=301966210)
- 三个人交付的是历史 ERA5。2001–2020 年 10、11 月的区域回放可直接使用这批数据。ECMWF IFS 归档由组长在系统端复用，组员不需要另外准备预报文件或台风路径。

## 4. 让 Agent 试下载、续跑和打包

建议 Python **3.12**，先确认命令行能运行 `py -3.12 --version`（Windows）或 `python3.12 --version`（macOS/Linux）。没有 Python 时先按操作系统安装，Windows 安装时可启用 Python Launcher。工作目录所在盘建议先留出 **25 GiB** 可用空间。每组原生物理数组不压缩约 **9.51 GiB**，实际 `.nc` 和 ZIP 大小以下载结果为准，打包期间两份并存。选 NTFS、exFAT、APFS 或常见 Linux 文件系统以支持大文件。下载期间保持联网、通电和唤醒。 [Python 下载页](https://www.python.org/downloads/)

Agent 把附录完整保存为 `download_era5_polar.py`。以下命令以 `G1` 为例。`plan` 离线列清单。账号配置好后执行 `pilot`，确认 4 份全部通过，再执行 `download`。最后运行 `verify` 和 `pack`，两个步骤均在本地完成。

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install xarray==2026.9.0 zarr==3.4.2 fsspec==2026.9.0 'dask[array]==2026.8.0' aiohttp==3.14.5 numpy==2.5.4 pandas==3.1.1 h5netcdf==1.8.2 h5py==3.16.0 numcodecs==0.17.1
.\.venv\Scripts\python.exe -X utf8 -u download_era5_polar.py G1 --mode plan
.\.venv\Scripts\python.exe -X utf8 -u download_era5_polar.py G1 --mode pilot
.\.venv\Scripts\python.exe -X utf8 -u download_era5_polar.py G1 --mode download
.\.venv\Scripts\python.exe -X utf8 -u download_era5_polar.py G1 --mode verify
.\.venv\Scripts\python.exe -X utf8 -u download_era5_polar.py G1 --mode pack
```

**macOS / Linux**

```bash
python3.12 -m venv .venv
./.venv/bin/python -m pip install xarray==2026.9.0 zarr==3.4.2 fsspec==2026.9.0 'dask[array]==2026.8.0' aiohttp==3.14.5 numpy==2.5.4 pandas==3.1.1 h5netcdf==1.8.2 h5py==3.16.0 numcodecs==0.17.1
./.venv/bin/python -u download_era5_polar.py G1 --mode plan
./.venv/bin/python -u download_era5_polar.py G1 --mode pilot
./.venv/bin/python -u download_era5_polar.py G1 --mode download
./.venv/bin/python -u download_era5_polar.py G1 --mode verify
./.venv/bin/python -u download_era5_polar.py G1 --mode pack
```

- 试下载为 `201210` 的北极风、浪与南极风、浪。4 份均应为 248 帧。总任务中包含这 4 份，续跑会复用已验收的文件。进程中断后用原组别、原工作目录重跑。同一组同一目录一次启动一个下载或打包进程。
- 默认工作根目录为 `edh_polar_work/`。需要使用另一个数据盘时，每次都加同一个 `--work <目录>`。脚本按单文件提交，只保留本地月文件、验收记录和临时文件，源分块不长期存盘。已经过核验的月文件可复用，正在写入的文件可能需要重新取数。以脚本的成功退出和验收结果判断完成。
- EDH 会按实际读取的 Zarr 分块计请求量。选区后仍可能传输覆盖这个选区的较大分块，流量可以高于交付文件体积。避免同时启动多个进程、全库加载或重复试跑。官方文档列出的配额是个人每月 500,000 次请求，个人用量和重置时间在网页查看。 [EDH 请求配额与缓存](https://earthdatahub.destine.eu/docs/data-access.html#quotas) · [查看个人用量](https://earthdatahub.destine.eu/quota-api-keys)

| 现象 | 处理 |
| --- | --- |
| `401/403` 或找不到 key | 本人确认网站已登录，key 有效，主目录下的文件名和两个 `machine` 主机名正确，确认连接的是 `data.earthdatahub.destine.eu`。配置修好后从同一工作目录重跑。 |
| `429` 或配额耗尽 | 暂停并查看 EDH 用量页面。若为临时限流，等一段时间再续跑。若为月配额已用尽，等配额重置并把已完成数量告知组长。 |
| 断网、超时或 `5xx` | 等网络恢复后重跑原命令，已验收文件继续使用。若同一任务反复失败，记录组别、年月、半球、风/浪及无密钥的报错行。 |
| NetCDF、坐标或哈希复验失败 | 保留异常文件和报错，暂停打包。先检查磁盘、源和对应任务，再隔离出错文件或重取该文件。源文件持续异常时把失败证据发给组长。 |
| 剩余空间不足 | 在合适磁盘上保留整个工作目录后续跑，继续使用同组别。如把工作目录迁到其他盘，用 `--work` 指向迁移后的根目录。 |

## 5. 文件名和交付方式

命名规则为 `era5_polar_<组别>_<N或S>_<YYYYMM>_<wind或wave>.nc`。以 `G1` 为例，成功生成的 ZIP 如下。`manifest.json` 包含本组分工、本地相对路径、来源、网格和逐文件 SHA-256，用于接收时复验。

```text
ERA5_EDH_POLAR_2001-2020_ON_G1.zip
└── ERA5_EDH_POLAR_2001-2020_ON_G1/
    ├── manifest.json
    └── files/
        ├── era5_polar_G1_N_201210_wind.nc
        ├── era5_polar_G1_N_201210_wave.nc
        ├── era5_polar_G1_S_201210_wind.nc
        ├── era5_polar_G1_S_201210_wave.nc
        └── ... 其余 156 份 .nc
```

每人把本组 **`.zip` 和同名 `.zip.sha256`** 发给组长，保留原文件名。附件尺寸受限时可以使用网盘上传原 ZIP 和校验文件。交付消息写明组别、验收数量 `160/160`、压缩包字节数和 SHA-256。`.venv`、`_netrc`/`.netrc`、失败日志、临时文件和下载状态目录无需发送。

## 6. 组长收件及后续系统接入

1. 收到三个 ZIP 后，先比对包的 SHA-256，再解压到同一交接目录。保留 `ERA5_EDH_POLAR_2001-2020_ON_G1/`、`..._G2/`、`..._G3/` 三个顶层目录及各自 `manifest.json`。包在本机时可用 PowerShell 的 `Get-FileHash -Algorithm SHA256 -LiteralPath <ZIP路径>`；macOS 用 `shasum -a 256 <ZIP路径>`，Linux 用 `sha256sum <ZIP路径>`。
2. 把**交接目录的绝对路径**发给负责项目的 Agent，并说明三组是否齐套，以及组员报告过的下载异常。Agent 接收时核对 480 份命名、来源、哈希、时次、网格和物理缺测，按坐标检查 ±60° 与现有 `s60_n60_global_lon` 的边界差异，分别记录有效值差异和缺测位置差异，并检查三个扇区是否无缝覆盖 720 个唯一 0.5° 经度。
3. 通过后以独立版本构建全球 0.5° 历史月文件与 10/11 月 P95/P99。目标几何网格为 `361×720`，±60° 归现有纬度带，新增为两侧 ±60.5° 至两极共 86,400 个格点。旧域数据和阈值继续沿用，波浪缺测保留并参与有效性判断。另行验证跨经线连接、极点的面积和连通处理，以及地图或点位读取在高纬的表现。
4. 从本批覆盖年月中选择有实际资料支持的极区回放窗口，完成区域回放、点位与事件曲线和导出验收。预报侧复用现有全球 IFS 归档，先实测高纬风浪字段能否精确匹配目标坐标，再验证固定轮次、近期轮次、逐时次跨月阈值及原三小时发布入口。物理缺测和阈值不可用的格点，按数据支持情况展示。接入及验收由组长收件后启动。

## 附录 · 下载与交付脚本

完整保存下方 Python 代码为 `download_era5_polar.py`，然后从第 4 节的离线 `plan` 开始。

```python
#!/usr/bin/env python3
"""Earth Data Hub ERA5 polar delivery. Pick exactly one assigned group."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import netrc
import os
from pathlib import Path
import shutil
import struct
import sys
from threading import Lock
import time
from uuid import uuid4
import zipfile

HOST = "data.earthdatahub.destine.eu"
STORES = {
    "wind": f"https://{HOST}/era5/era5-single-levels-atmosphere-v0.zarr",
    "wave": f"https://{HOST}/era5/era5-single-levels-ocean-waves-v0.zarr",
}
BOUNDS = {"G1": (0, 120), "G2": (120, 240), "G3": (240, 360)}
VARIABLES = {"wind": {"u10": 165, "v10": 166}, "wave": {"swh": 140229}}
UNITS = {"wind": "m s**-1", "wave": "m"}
SCHEMA = "era5-edh-polar-handoff-v1"


class CheckError(Exception):
    """Local contract error with no credential details."""


def require(condition, message):
    if not condition:
        raise CheckError(message)


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def tasks():
    months = [(2012, 10)] + [
        (year, month) for year in range(2001, 2021) for month in (10, 11)
        if (year, month) != (2012, 10)
    ]
    return [(year, month, cap, kind) for year, month in months
            for cap in ("N", "S") for kind in ("wind", "wave")]


def filename(group, task):
    year, month, cap, kind = task
    return f"era5_polar_{group}_{cap}_{year}{month:02d}_{kind}.nc"


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def commit_text(path, content):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def write_json(path, content):
    commit_text(path, json.dumps(content, ensure_ascii=False, indent=2) + "\n")


@contextmanager
def group_lock(path):
    # The OS releases the lock on process exit. The empty file can remain.
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            acquire = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            acquire()
        except OSError:
            raise CheckError("这个组的工作目录正在使用，请等待正在运行的进程退出。") from None
        yield


def read_key():
    configured = os.environ.get("NETRC")
    paths = [Path(configured).expanduser()] if configured else [
        Path.home() / ("_netrc" if os.name == "nt" else ".netrc")
    ]
    for path in paths:
        try:
            machine = netrc.netrc(str(path)).hosts.get(HOST)
        except (OSError, UnicodeError, netrc.NetrcParseError):
            continue
        if machine and machine[2] and "<" not in machine[2]:
            return machine[2]
    raise CheckError("凭据文件未配置或格式有误，请在本机检查 data.earthdatahub.destine.eu 条目。")


def configure_zarr():
    import zarr
    from numcodecs import blosc
    from zarr.codecs.blosc import BloscCodec

    blosc.set_nthreads(1)
    zarr.config.set({"async.concurrency": 4, "threading.max_workers": 2})
    lock = Lock()
    original = BloscCodec._decode_sync

    def checked_decode(self, chunk_bytes, chunk_spec):
        payload = memoryview(chunk_bytes.as_numpy_array()).cast("B")
        if len(payload) < 16 or struct.unpack_from("<I", payload, 12)[0] != len(payload):
            raise OSError("Incomplete Blosc payload")
        with lock:
            return original(self, chunk_bytes, chunk_spec)

    BloscCodec._decode_sync = checked_decode


def open_store(kind, key):
    import aiohttp
    import xarray as xr

    return xr.open_dataset(
        STORES[kind],
        engine="zarr",
        chunks={},
        zarr_format=3,
        storage_options={"client_kwargs": {
            "trust_env": True,
            "auth": aiohttp.BasicAuth("edh", key),
            "timeout": aiohttp.ClientTimeout(total=120, connect=25, sock_read=65),
        }},
    )


def coordinates(group, task):
    import numpy as np
    import pandas as pd

    year, month, cap, kind = task
    step = 0.25 if kind == "wind" else 0.5
    north, south = (90, 60) if cap == "N" else (-60, -90)
    west, east = BOUNDS[group]
    first = pd.Timestamp(year, month, 1)
    stop = first + pd.offsets.MonthBegin()
    times = pd.date_range(first, stop, freq="3h", inclusive="left")
    latitude = np.arange(north, south - step / 2, -step)
    longitude = np.arange(west, east, step)
    return times, latitude, longitude


def units_valid(units, kind):
    compact = str(units).replace(" ", "").replace("−", "-").replace("⁻¹", "-1")
    return compact == "m" if kind == "wave" else compact in {"ms-1", "ms**-1", "ms^-1", "m/s"}


def export(source, staged, group, task):
    import dask
    import numpy as np
    import pandas as pd

    year, month, cap, kind = task
    times, latitude, longitude = coordinates(group, task)
    lat_index = pd.Index(source.latitude.values)
    lon_index = pd.Index(np.asarray(source.longitude.values) % 360)
    require(lat_index.is_unique and lon_index.is_unique, "EDH 原生空间坐标有重复。")
    yi = lat_index.get_indexer(latitude)
    xi = lon_index.get_indexer(longitude)
    require((yi >= 0).all() and (xi >= 0).all(),
            "EDH 源缺目标原生坐标，请核对数据集、极点及坐标约定。")
    fields = list(VARIABLES[kind])
    require(set(fields).issubset(source.data_vars), "EDH 源变量与任务不符。")
    month_source = source[fields].sel(valid_time=f"{year}-{month:02d}")
    time_index = pd.DatetimeIndex(month_source.valid_time.values)
    require(time_index.is_unique, "EDH 目标月原生时间轴有重复。")
    ti = time_index.get_indexer(times)
    require((ti >= 0).all(), "EDH 目标月缺少预期 UTC 时次。")
    subset = (month_source.isel(valid_time=ti, latitude=yi, longitude=xi)
              .assign_coords(longitude=longitude)
              .transpose("valid_time", "latitude", "longitude").drop_encoding())
    for name, parameter in VARIABLES[kind].items():
        field = subset[name]
        require(field.dtype == np.dtype("float32") and units_valid(field.attrs.get("units"), kind),
                f"{name} 源精度或单位与约定不符。")
        if "GRIB_paramId" in field.attrs:
            require(str(field.attrs["GRIB_paramId"]) == str(parameter), f"{name} 源参数编号不符。")
        field.attrs = {"units": UNITS[kind], "GRIB_paramId": parameter}
    subset.latitude.attrs["units"] = "degrees_north"
    subset.longitude.attrs["units"] = "degrees_east"
    subset.attrs = {
        "source": "Earth Data Hub ERA5 Zarr mirror",
        "source_url": STORES[kind],
        "handoff_schema": SCHEMA,
        "group": group,
        "cap": cap,
        "subset_method": "exact native coordinates; 3-hour UTC; no interpolation",
        "edh_source_encoding": repr({name: {key: value for key, value in source[name].encoding.items()
                                            if key in ("chunks", "compressors", "filters")}
                                     for name in fields}),
    }
    with dask.config.set(scheduler="threads", num_workers=2):
        subset.load()
    encoding = {name: {"zlib": True, "complevel": 2, "shuffle": True,
                       "dtype": "float32", "_FillValue": np.float32(np.nan)}
                for name in fields}
    subset.to_netcdf(staged, engine="h5netcdf", encoding=encoding)


def inspect(path, group, task):
    import numpy as np
    import pandas as pd
    import xarray as xr

    year, month, cap, kind = task
    times, latitude, longitude = coordinates(group, task)
    dimensions = ("valid_time", "latitude", "longitude")
    data = {}
    with xr.open_dataset(path, engine="h5netcdf") as ds:
        require(set(ds.sizes) == set(dimensions) and set(ds.data_vars) == set(VARIABLES[kind]),
                "NetCDF 维度或变量与任务不符。")
        require(ds.attrs.get("source_url") == STORES[kind] and
                ds.attrs.get("handoff_schema") == SCHEMA and
                ds.attrs.get("group") == group and ds.attrs.get("cap") == cap,
                "NetCDF 来源或分工属性不匹配。")
        require(pd.DatetimeIndex(ds.valid_time.values).equals(times), "UTC 时次清单不符。")
        require(np.array_equal(ds.latitude.values, latitude) and
                ds.latitude.attrs.get("units") == "degrees_north", "纬度坐标或单位不符。")
        require(np.array_equal(ds.longitude.values, longitude) and
                ds.longitude.attrs.get("units") == "degrees_east", "经度坐标或单位不符。")
        source_encoding = ds.attrs["edh_source_encoding"]
        for name, parameter in VARIABLES[kind].items():
            field = ds[name]
            require(field.dims == dimensions and field.dtype == np.dtype("float32") and
                    field.attrs.get("units") == UNITS[kind] and
                    field.attrs.get("GRIB_paramId") == parameter,
                    f"{name} 的轴顺序、精度、单位或参数编号不符。")
            values = field.values
            finite = int(np.count_nonzero(np.isfinite(values)))
            missing = int(np.count_nonzero(np.isnan(values)))
            require(finite + missing == values.size, f"{name} 含无穷大。")
            if kind == "wave":
                require(finite > 0 and not np.any(values < 0),
                        "海浪文件全空或有负波高，须回查来源。")
            else:
                require(missing == 0, f"{name} 含缺测，须回查来源。")
            data[name] = {"units": UNITS[kind], "dtype": "float32",
                          "grib_param_id": parameter, "finite_count": finite,
                          "missing_count": missing,
                          "minimum": float(np.nanmin(values)), "maximum": float(np.nanmax(values))}
    return {
        "path": f"files/{filename(group, task)}",
        "group": group, "cap": cap, "year": year, "month": month, "kind": kind,
        "source_type": "EDH_export", "source_url": STORES[kind], "source_encoding": source_encoding,
        "bytes": path.stat().st_size, "sha256": sha256(path),
        "time_count": len(times), "first_utc": times[0].isoformat() + "Z",
        "last_utc": times[-1].isoformat() + "Z",
        "shape": [len(times), len(latitude), len(longitude)],
        "latitude_first_last": [float(latitude[0]), float(latitude[-1])],
        "longitude_first_last": [float(longitude[0]), float(longitude[-1])],
        "grid_step_degrees": 0.25 if kind == "wind" else 0.5,
        "variables": data,
        "verification": "passed",
    }


def check_existing(final, receipt, group, task, *, full):
    require(final.is_file() and receipt.is_file(), f"{final.name} 或对应回执缺失。")
    try:
        recorded = json.loads(receipt.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise CheckError(f"{final.name} 的本地回执无法读取。") from None
    require(isinstance(recorded, dict) and recorded.get("verified_at_utc"),
            f"{final.name} 的回执缺验收时间。")
    if full:
        current = inspect(final, group, task)
        require(current == {k: v for k, v in recorded.items() if k != "verified_at_utc"},
                f"{final.name} 与回执不符。")
    else:
        require(recorded.get("path") == f"files/{final.name}" and recorded.get("group") == group and
                recorded.get("bytes") == final.stat().st_size and recorded.get("sha256") == sha256(final),
                f"{final.name} 与回执哈希或文件标识不符。")
    return recorded


def exception_chain(error):
    # fsspec and Zarr can wrap the original aiohttp exception.
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or error.__context__


def http_code(error):
    for nested in exception_chain(error):
        code = getattr(nested, "status", None)
        if isinstance(code, int):
            return code
    return None


def download(work, root, state, group, requested):
    import aiohttp

    key = None
    stores = {}
    with ExitStack() as stack:
        for index, task in enumerate(requested, 1):
            name = filename(group, task)
            final = root / "files" / name
            receipt = state / f"{name}.json"
            print(f"[{index}/{len(requested)}] {name}", flush=True)
            if final.exists():
                check_existing(final, receipt, group, task, full=False)
                print("  已验收，跳过", flush=True)
                continue
            require(shutil.disk_usage(work).free >= 2 * 1024**3, "可用空间不足 2 GiB，请更换工作盘。")
            if key is None:
                key = read_key()
                configure_zarr()
            kind = task[3]
            for attempt in range(1, 4):
                staged = final.with_name(f".{name}.{uuid4().hex}.part")
                phase = "EDH"
                try:
                    if kind not in stores:
                        stores[kind] = stack.enter_context(open_store(kind, key))
                    export(stores[kind], staged, group, task)
                    phase = "local"
                    row = inspect(staged, group, task)
                    row["verified_at_utc"] = stamp()
                    # Keep the receipt first. A crash before promotion cannot leave an orphan final file.
                    write_json(receipt, row)
                    staged.replace(final)
                    print(f"  验收通过，{row['bytes']:,} 字节", flush=True)
                    break
                except Exception as exc:
                    code = http_code(exc)
                    transient = any(isinstance(nested, (aiohttp.ClientError, OSError, TimeoutError))
                                    for nested in exception_chain(exc))
                    if phase == "local" or code in (401, 403, 404, 429) or attempt == 3 or not transient:
                        print(f"  当前文件：{name}，失败阶段：{phase}", file=sys.stderr, flush=True)
                        raise
                    print(f"  读取中断（{type(exc).__name__}, HTTP {code}），限次重试", flush=True)
                    time.sleep(4 * attempt)


def verify_group(root, state, group):
    expected = {filename(group, task) for task in tasks()}
    actual = {path.name for path in (root / "files").glob("*.nc") if path.is_file()}
    require(actual == expected,
            f"正式文件清单不符，缺 {len(expected - actual)} 份，多 {len(actual - expected)} 份。")
    rows = []
    for index, task in enumerate(tasks(), 1):
        name = filename(group, task)
        print(f"[{index}/160] 复核 {name}", flush=True)
        rows.append(check_existing(root / "files" / name, state / f"{name}.json", group, task, full=True))
    manifest = {
        "schema": SCHEMA, "group": group, "dataset": "Earth Data Hub ERA5",
        "period": "2001–2020 October and November",
        "utc_sampling_hours": [0, 3, 6, 9, 12, 15, 18, 21],
        "longitude_east_half_open": list(BOUNDS[group]),
        "latitude_bounds_north_south": {"N": [90, 60], "S": [-60, -90]},
        "verified_at_utc": stamp(), "expected_files": 160, "verified_files": len(rows),
        "total_bytes": sum(row["bytes"] for row in rows), "files": rows,
    }
    write_json(root / "manifest.json", manifest)
    return manifest


def pack(work, root, manifest):
    require(shutil.disk_usage(work).free > manifest["total_bytes"] + 64 * 1024**2,
            "剩余空间放不下 ZIP，请扩充工作盘空间。")
    final = work / f"{root.name}.zip"
    staged = work / f".{root.name}.{uuid4().hex}.zip.part"
    members = ["manifest.json"] + [row["path"] for row in manifest["files"]]
    with zipfile.ZipFile(staged, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for name in members:
            archive.write(root / name, f"{root.name}/{name}")
    with zipfile.ZipFile(staged) as archive:
        require(archive.namelist() == [f"{root.name}/{name}" for name in members] and archive.testzip() is None,
                "ZIP 文件数、名称或 CRC 校验失败。")
        for row in manifest["files"]:
            with archive.open(f"{root.name}/{row['path']}") as stream:
                require(hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"],
                        f"ZIP 内文件哈希不符：{row['path']}")
    digest = sha256(staged)
    staged.replace(final)
    commit_text(final.with_name(final.name + ".sha256"), f"{digest}  {final.name}\n")
    print(f"交付 ZIP：{final}\nZIP 字节数：{final.stat().st_size}\nZIP SHA-256：{digest}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=BOUNDS)
    parser.add_argument("--mode", choices=("plan", "pilot", "download", "verify", "pack"), default="plan")
    parser.add_argument("--work", type=Path, default=Path("edh_polar_work"))
    args = parser.parse_args()
    work = args.work.expanduser().resolve()
    root = work / f"ERA5_EDH_POLAR_2001-2020_ON_{args.group}"
    planned = tasks()
    if args.mode == "plan":
        print(f"{args.group} 经度 {BOUNDS[args.group]}（含左端，不含右端），南北各 80 份，共 160 份。")
        for index, task in enumerate(planned, 1):
            marker = " [试下载]" if index <= 4 else ""
            print(f"{index:03} {filename(args.group, task)}{marker}")
        return
    state = work / f"state_{args.group}"
    (root / "files").mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    with group_lock(state / "working.lock"):
        if args.mode in {"pilot", "download"}:
            download(work, root, state, args.group, planned[:4] if args.mode == "pilot" else planned)
            print("4/4 试下载验收通过。" if args.mode == "pilot" else "160/160 份均已下载并验收。")
        else:
            manifest = verify_group(root, state, args.group)
            print("160/160 份离线复核通过，manifest.json 已生成。")
            if args.mode == "pack":
                pack(work, root, manifest)


if __name__ == "__main__":
    try:
        main()
    except CheckError as exc:
        print(f"已停止：{exc}", file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        print("已中断。保留已验收文件，可用同一参数重启。", file=sys.stderr)
        raise SystemExit(130) from None
    except Exception as exc:
        print(f"已停止：{type(exc).__name__}，HTTP 状态 {http_code(exc)}。"
              " 保留已验收文件，核对文档的故障处理。", file=sys.stderr)
        raise SystemExit(1) from None
```
