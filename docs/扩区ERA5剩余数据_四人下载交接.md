# 扩区 ERA5 历史风浪数据四人下载交接

分工版本 `20261111`。本批补齐极端风浪项目扩区 P95 所需的 34 份 ERA5 原始文件。已收齐并完成整月核验的是 2001–2011 年每年的 10 月和 11 月，以及 2012 年 10 月，共 46 份。

## 1. 领取分工

组长把本文件转发给另外三人，并分别指定 B、C、D。每人只执行自己的组别。表中每个年月的「风＋浪」代表两份文件。

| 组别 | 年月和文件 | 数量 | 交付压缩包 |
| --- | --- | ---: | --- |
| A（组长） | 2012-11、2013-10、2013-11、2014-10 均为风＋浪 | 8 | `ERA5_EXPANDED_20261111_A.zip` |
| B | 2014-11、2015-10、2015-11、2016-10 均为风＋浪 | 8 | `ERA5_EXPANDED_20261111_B.zip` |
| C | 2016-11、2017-10、2017-11、2018-10 均为风＋浪，另加 2018-11 风 | 9 | `ERA5_EXPANDED_20261111_C.zip` |
| D | 2018-11 浪，另加 2019-10、2019-11、2020-10、2020-11 的风＋浪 | 9 | `ERA5_EXPANDED_20261111_D.zip` |

组 A 使用组长此前提交下载的同一个 CDS 账号。2012-11 风场已有服务端请求，脚本会查找并复用匹配原参数的请求。各成员在自己的账号内一次处理一个请求，当前文件完成后再提交下一份。服务端排队时间由 CDS 决定。 [ECMWF 服务公告](https://forum.ecmwf.int/t/data-stores-service-protection-measures-affecting-data-downloads-and-account-access-cds-ads-ewds-ecds/15481)

把 Markdown 文件放到本机空目录（如 `D:\era5_team_B`），用有本机终端权限的 Agent 打开该目录。发送这段话，替换括号内的组别。

> 读完这个目录下的《扩区ERA5剩余数据_四人下载交接.md》。我是【B】组，只处理我的分工。请把附录 Python 代码原样保存为 download_era5_team.py，创建虚拟环境并安装依赖，先用 --plan 核对清单。我本人完成官网注册、许可和 API key 配置。配置好后请用官方 API 运行本组脚本，保留进度以便续跑，下载后校验并生成本组 ZIP。请不要读取到聊天里或发送我的账号凭据。运行需等待时，保留同一个进程并查看实际排队状态。

## 2. 首次注册、接受许可、配置 API

1. 打开 Copernicus Climate Data Store（CDS），点击右上角 **Register** 创建个人 ECMWF 账号，优先用学校邮箱。按网页填写真实的个人资料，完成邮件验证，再登录 CDS。已注册者直接登录。 [CDS 官网](https://cds.climate.copernicus.eu/)
2. 打开 **ERA5 hourly data on single levels from 1940 to present** 的 **Download** 页。在表单底部的 **Terms of use** 阅读并接受数据集许可。若网页另要求接受 CDS 使用条款或补充资料，按页面提示完成。 [ERA5 数据集下载页](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels?tab=download)
3. 登录后打开 **Your profile**，找到 **API key**，把官网显示的两行配置完整保存到**自己电脑的用户主目录**下的 `.cdsapirc`。配置格式如下，第二行使用网页给出的个人 token。由本人粘贴，避免在聊天、终端历史、日志或 ZIP 中出现真实 key。 [CDS 个人资料与 API key](https://cds.climate.copernicus.eu/profile?tab=profile) · [官方 API 配置说明](https://cds.climate.copernicus.eu/how-to-api)

```text
url: https://cds.climate.copernicus.eu/api
key: <官网显示的个人 token>
```

Windows 用 PowerShell 执行以下两行，手动在记事本粘贴并保存。这样文件名会是 `.cdsapirc`，不会多出 `.txt`。macOS / Linux 在自己常用的编辑器中打开 `~/.cdsapirc` 后保存。

```powershell
$cdsConfigPath = Join-Path $env:USERPROFILE '.cdsapirc'
if (-not (Test-Path -LiteralPath $cdsConfigPath)) { New-Item -ItemType File -Path $cdsConfigPath | Out-Null }
notepad $cdsConfigPath
```

## 3. 让 Agent 启动下载

准备 Python 3.11 或 3.12 和约 1.5 GB 可用磁盘。脚本写入当前目录下的本组数据目录和同名 ZIP。下载和打包时电脑须保持联网和唤醒。以下命令以 B 组为例，其他组替换最后的 `B`。

Windows PowerShell：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install "cdsapi==0.7.7" "ecmwf-datastores-client==0.5.3" xarray h5netcdf h5py netCDF4
.\.venv\Scripts\python.exe -u download_era5_team.py B --plan
.\.venv\Scripts\python.exe -u download_era5_team.py B
```

macOS / Linux：

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install "cdsapi==0.7.7" "ecmwf-datastores-client==0.5.3" xarray h5netcdf h5py netCDF4
./.venv/bin/python -u download_era5_team.py B --plan
./.venv/bin/python -u download_era5_team.py B
```

- `--plan` 无需登录，也不会提交请求。核对年份、风浪和总数后，再启动正式命令。已装 Python 3.11 的 Windows 用户可以把第一行换为 `py -3.11 -m venv .venv`。
- 每份提交时保存请求回执，排队时每分钟查一次。进程中断或断网后，从同一目录用同一组别重跑，沿用已存在的 CDS 任务和已校验文件。只中断本地程序即可，保留服务端任务和本地 `state/`。未完成的字节传输可能需要从头取回，但仍用原任务。
- 终端显示 HTTP 401/403 时，先在官网确认 token、数据许可和账号状态。服务端仍在排队时保持等待。429、拒绝、任务失效或无法确认是否提交成功时，保留状态，在 CDS 的 **Your requests** 核对后再处理。确认没有提交成功，或原任务已失败、取消、过期，并解决原因后，可归档本地对应的 `state/YYYYMM_kind.json` 并重跑。确认原任务仍可用时，使用同一账号取回结果。 [CDS 请求列表](https://cds.climate.copernicus.eu/requests)
- 可在 CDS 网页从已完成的同一请求直接下载未打包的 NetCDF，按第 4 节命名放入本组 `files/` 后重跑校验与打包。校验失败先核对请求和文件类型，把错误文件移出 `files/` 后再重跑。排队、错误页和部分下载文件均不能作为成品。

## 4. 数据规格与交付

每次请求为一个年月的一种类型，来源为 `reanalysis-era5-single-levels`，产品类型 `reanalysis`。区域按 North / West / South / East 填 `[60, 100, 0, 180]`。日期选整月全部天数，每天按 UTC 取 00、03、06、09、12、15、18、21 时。10 月应有 248 个时次，11 月应有 240 个。

| 类型 | CDS API 变量 | 下载文件名 | CDS 原始网格 |
| --- | --- | --- | --- |
| 风 | `10m_u_component_of_wind` 和 `10m_v_component_of_wind`，在同一个请求中 | `era5_YYYYMM_wind.nc` | 0.25°，241 × 321 |
| 浪 | `significant_height_of_combined_wind_waves_and_swell` | `era5_YYYYMM_wave.nc` | 0.5°，121 × 161 |

CDS 格式选 **NetCDF**，下载类型选 **Unarchived**。保留原始 NetCDF 字节、变量、坐标和缺测。组长归档后用项目流水线把风场按坐标取样到 0.5° 的 121 × 161 公共网格。

脚本逐份检查完整 UTC 时间轴、原始网格坐标、变量和单位，记录字节数、SHA-256、可用的 CDS 请求 ID 与请求参数。全部通过后生成并验证本组 ZIP。交付示例：

```text
ERA5_EXPANDED_20261111_B.zip
└── ERA5_EXPANDED_20261111_B/
    ├── manifest.json
    └── files/
        ├── era5_201411_wind.nc
        ├── era5_201411_wave.nc
        └── ... 本组其余 6 个 .nc
```

每位成员将本组 ZIP 发给组长。如果需要网盘传输，保持 ZIP 原名。组长把各 ZIP 分别解压到同一个交接目录，保留四个包目录，把交接目录路径交给负责项目的 Agent。

项目接收时先核对分工覆盖、SHA-256 和 NetCDF 内容，保留 `manifest.json` 作为来源记录。无冲突的数据从 `files/era5_YYYYMM_kind.nc` 导入开发目录的 `data/raw/era5/expanded_climatology/n00_n60_e100_e180/v1/YYYY/MM/kind/source.nc`。若目标已存在，按哈希比对，冲突留待复核。确认 80 份原始文件齐备后再运行项目原扩区流水线，做风浪配对和旧区重叠核验，之后推进正式 P95、四轮事件识别和 VIS 验收。

## 附录 · 下载脚本

把下面代码完整保存为 `download_era5_team.py`。组别参数决定唯一清单，脚本可独立运行。

```python
import argparse
import calendar
import hashlib
import json
import os
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import cdsapi
import numpy as np
import xarray as xr

DATASET = "reanalysis-era5-single-levels"
ACTIVE = {"accepted", "running", "queued"}
KINDS = {
    "wind": (0.25, {
        "u10": ("10m_u_component_of_wind", 165, {"m s**-1", "m/s"}),
        "v10": ("10m_v_component_of_wind", 166, {"m s**-1", "m/s"}),
    }),
    "wave": (0.5, {
        "swh": ("significant_height_of_combined_wind_waves_and_swell", 140229, {"m"}),
    }),
}
MONTHS = [
    (year, month)
    for year in range(2012, 2021)
    for month in (10, 11)
    if (year, month) >= (2012, 11)
]
TASKS = [(year, month, kind) for year, month in MONTHS for kind in KINDS]
GROUPS = {"A": TASKS[:8], "B": TASKS[8:16], "C": TASKS[16:25], "D": TASKS[25:]}


class CheckError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckError(message)


def write_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


@contextmanager
def run_lock(folder):
    with (folder / ".lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def request_for(year, month, kind):
    days = calendar.monthrange(year, month)[1]
    return {
        "product_type": ["reanalysis"],
        "year": [str(year)],
        "month": [f"{month:02d}"],
        "day": [f"{day:02d}" for day in range(1, days + 1)],
        "time": [f"{hour:02d}:00" for hour in range(0, 24, 3)],
        "area": [60.0, 100.0, 0.0, 180.0],
        "data_format": "netcdf",
        "download_format": "unarchived",
        "variable": [spec[0] for spec in KINDS[kind][1].values()],
    }


def open_raw(path):
    for engine in ("h5netcdf", "netcdf4"):
        try:
            return xr.open_dataset(path, engine=engine)
        except (OSError, ValueError):
            pass
    raise CheckError(f"无法读取 NetCDF 文件 {path.name}")


def validate(path, year, month, kind):
    count = 8 * calendar.monthrange(year, month)[1]
    first = np.datetime64(f"{year}-{month:02d}-01T00:00")
    expected_times = first + np.arange(count) * np.timedelta64(3, "h")
    spacing, fields = KINDS[kind]
    lat = np.arange(60.0, -0.01, -spacing)
    lon = np.arange(100.0, 180.01, spacing)
    with open_raw(path) as source:
        require(np.array_equal(source.valid_time.values, expected_times), "UTC 时间轴不符")
        require(np.array_equal(source.latitude.values, lat), "纬度坐标不符")
        actual_lon = source.longitude.values % 360
        require(np.array_equal(np.sort(actual_lon), lon), "经度坐标不符")
        for name, (_, param, units) in fields.items():
            field = source[name]
            require(field.dims == ("valid_time", "latitude", "longitude"), f"{name} 维度不符")
            require(field.attrs.get("GRIB_paramId") == param, f"{name} 参数编号不符")
            require(field.attrs.get("units") in units, f"{name} 单位不符")
            data = field.values
            require(np.isfinite(data).any() and not np.isinf(data).any(), f"{name} 数据异常")
            if name == "swh":
                require(not (data < 0).any(), "波高出现负值")
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return {"bytes": path.stat().st_size, "sha256": digest, "utc_time_count": count,
            "native_grid": [len(lat), len(lon)]}


def matching_job(client, jobs, request):
    for job in jobs:
        if job.get("processID") == DATASET:
            remote = client.get_remote(job["jobID"])
            if remote.request == request:
                return remote.request_id
    return None


def receive(client, request, final, state_path, state, task):
    job_id = state.get("job_id")
    look_for_completed = state.get("submitting") or task == (2012, 11, "wind")
    while not job_id:
        active = client.get_jobs(limit=50, status=["accepted", "running"]).json["jobs"]
        job_id = matching_job(client, active, request)
        if not job_id and look_for_completed:
            completed = client.get_jobs(limit=30, sortby="-created", status="successful").json["jobs"]
            job_id = matching_job(client, completed, request)
            look_for_completed = False
        if job_id:
            break
        require(not state.get("submitting"), "此前提交结果待确认，请先查 CDS 请求列表")
        if active:
            print("账号有在途请求，等待 60 秒", flush=True)
            time.sleep(60)
            continue
        state["submitting"] = True
        write_json(state_path, state)
        job_id = client.submit(DATASET, request).request_id
    state.update(job_id=job_id, submitting=False)
    write_json(state_path, state)
    print(f"CDS 请求 {job_id}", flush=True)
    while True:
        remote = client.get_remote(job_id)
        details = remote.json
        require(details["processID"] == DATASET and details["metadata"]["request"]["ids"] == request,
                "原请求参数不符")
        status = details["status"]
        if status not in ACTIVE:
            break
        print(f"CDS {status}，60 秒后复查", flush=True)
        time.sleep(60)
    require(status == "successful", f"CDS 状态 {status}，请检查请求 {job_id}")
    result = remote.get_results()
    stage = final.with_suffix(".part")
    print("CDS 已完成，正在下载并核验", flush=True)
    result.download(str(stage))
    require(stage.stat().st_size == result.content_length, "传输字节数不符")
    checks = validate(stage, *task)
    stage.replace(final)
    return checks


def pack(folder, manifest, records):
    output = folder.with_suffix(".zip")
    stage = output.with_suffix(".zip.tmp")
    with zipfile.ZipFile(stage, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.write(manifest, f"{folder.name}/manifest.json")
        for row in records:
            path = row["file"]
            archive.write(folder / path, f"{folder.name}/{path}")
    with zipfile.ZipFile(stage) as archive:
        require(archive.testzip() is None, "ZIP 完整性校验失败")
        for row in records:
            with archive.open(f"{folder.name}/{row['file']}") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            require(digest == row["sha256"], "ZIP 中的 SHA-256 不符")
    stage.replace(output)
    print(f"交付包 {output.resolve()}", flush=True)


def run(group, plan):
    tasks = GROUPS[group]
    print(f"{group} 组，共 {len(tasks)} 份", flush=True)
    folder = Path(f"ERA5_EXPANDED_20261111_{group}")
    if plan:
        for year, month, kind in tasks:
            print(f"era5_{year}{month:02d}_{kind}.nc")
        return
    files = folder / "files"
    states = folder / "state"
    files.mkdir(parents=True, exist_ok=True)
    states.mkdir(exist_ok=True)
    records = []
    client = None
    with run_lock(folder):
        for index, task in enumerate(tasks, 1):
            year, month, kind = task
            task_id = f"{year}{month:02d}_{kind}"
            final = files / f"era5_{task_id}.nc"
            state_path = states / f"{task_id}.json"
            request = request_for(*task)
            state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
            require(state.get("request", request) == request, "本地请求回执参数不符")
            state["request"] = request
            print(f"[{index}/{len(tasks)}] {final.name}", flush=True)
            if final.exists():
                checks = validate(final, *task)
                require(state.get("sha256", checks["sha256"]) == checks["sha256"], "原始文件哈希不符")
            else:
                if client is None:
                    client = cdsapi.Client(quiet=True, progress=False, delete=False,
                                           timeout=45, retry_max=1).client
                checks = receive(client, request, final, state_path, state, task)
            state.update(checks)
            write_json(state_path, state)
            records.append({"year": year, "month": month, "kind": kind,
                            "file": f"files/{final.name}", "request": request,
                            "cds_job_id": state.get("job_id"), **checks})
            print(f"已通过 {index}/{len(tasks)}", flush=True)
        manifest = folder / "manifest.json"
        write_json(manifest, {"batch": "20261111", "group": group, "dataset": DATASET,
                              "domain_id": "n00_n60_e100_e180", "files": records})
        pack(folder, manifest, records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("group", choices=GROUPS)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    try:
        run(args.group, args.plan)
    except KeyboardInterrupt:
        raise SystemExit("本地已暂停。可用同一命令续跑。") from None
    except CheckError as exc:
        raise SystemExit(f"停止。{exc}") from None
    except Exception as exc:
        # Network errors can contain signed URLs. Only show the type and HTTP status.
        code = getattr(getattr(exc, "response", None), "status_code", None)
        print(f"停止，错误类型 {type(exc).__name__}，HTTP 状态 {code}。请查看 CDS 请求列表。", flush=True)
        raise SystemExit(1) from None
```
