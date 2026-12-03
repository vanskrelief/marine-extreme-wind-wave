"""只读检查 ERA5 风场，输出 JSON、中文 Markdown 报告和逐时风速图。

默认检查 2026-07-11。其他单日文件可用 --input 和 --date 指定。
返回码：0=请求一致性检查通过；1=检查不通过；2=读取或结构错误。
"""
from pathlib import Path
import argparse
import hashlib
import json
import sys

import numpy as np
import xarray as xr
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p / 'data').is_dir()), SCRIPT_DIR)
sys.path.insert(0, str(ROOT))
from src.member_c.map_style import matplotlib_field_style


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "data/raw/era5/bavi_2026/wind/0711wind.nc")
    parser.add_argument("--date", default="2026-07-11")
    parser.add_argument("--output", type=Path, default=ROOT / "outputs/wind_check")
    args = parser.parse_args()
    source = args.input.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    before = sha256(source)
    # h5netcdf 对 Windows 中文路径友好；使用 Python 文件句柄只读打开。
    with source.open("rb") as f:
        with xr.open_dataset(f, engine="h5netcdf") as opened:
            ds = opened.load()
    time = next((n for n in ("valid_time", "time") if n in ds.coords), None)
    lat = next((n for n in ("latitude", "lat") if n in ds.coords), None)
    lon = next((n for n in ("longitude", "lon") if n in ds.coords), None)
    if not all((time, lat, lon)) or not {"u10", "v10"}.issubset(ds.data_vars):
        raise ValueError(f"缺少预期坐标或 u10/v10，请检查文件：\n{ds}")
    u, v = ds.u10, ds.v10
    if set(u.dims) != {time, lat, lon} or u.dims != v.dims:
        raise ValueError(f"非预期维度，不自动选取额外维度：{u.dims}, {v.dims}")
    u = u.transpose(time, lat, lon)
    v = v.transpose(time, lat, lon)
    t = ds[time].values.astype("datetime64[ns]")
    la, lo = ds[lat].values, ds[lon].values
    start = np.datetime64(args.date, "h")
    expected = np.arange(start, start + np.timedelta64(24, "h"), np.timedelta64(3, "h")).astype("datetime64[ns]")
    checks = []

    def check(name, passed, detail):
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    check("日期及时次", np.array_equal(t, expected), f"预期 {args.date} UTC 00—21 时，每 3 小时一次，共 8 个时次")
    check("时间无重复且递增", len(np.unique(t)) == len(t) and np.all(np.diff(t) > np.timedelta64(0, "h")), "严格递增；不静默排序或去重")
    for name, values, limits in ((lat, la, (20, 34)), (lon, lo, (118, 132))):
        delta = np.diff(values)
        check(f"{name} 范围", np.allclose([values.min(), values.max()], limits), f"实测 {values.min()}—{values.max()}；预期 {limits}")
        check(f"{name} 单调且间隔一致", len(values)>1 and (np.all(delta>0) or np.all(delta<0)) and np.allclose(abs(delta), .25), "预期 0.25°；纬度降序也正常")
    stats = {}
    for name, field in (("u10", u), ("v10", v)):
        a = field.values
        units = field.attrs.get("units", "")
        check(f"{name} 单位", units in ("m s**-1", "m s-1", "m/s", "m s^-1"), units)
        finite = np.isfinite(a)
        check(f"{name} 所有值有限", finite.all(), f"NaN={int(np.isnan(a).sum())}；Inf={int(np.isinf(a).sum())}")
        stats[name] = {"units": units, "missing_count": int((~finite).sum()), "min": float(a[finite].min()) if finite.any() else None, "max": float(a[finite].max()) if finite.any() else None}
    # 有符号风分量允许负值；风速为两个分量的模。
    speed = np.hypot(u.values, v.values)
    finite_speed = np.where(np.isfinite(speed), speed, np.nan)
    peak = None
    if np.isfinite(finite_speed).any():
        it, iy, ix = np.unravel_index(np.nanargmax(finite_speed), speed.shape)
        peak = {"speed_ms": float(speed[it, iy, ix]), "utc": str(t[it]), "latitude": float(la[iy]), "longitude": float(lo[ix])}
        fig, axes = plt.subplots(2, 4, figsize=(16, 8), constrained_layout=True)
        mesh_style, colorbar_style = matplotlib_field_style("风速")
        for k, ax in enumerate(axes.flat):
            if k >= len(t):
                ax.set_visible(False)
                continue
            im = ax.pcolormesh(lo, la, finite_speed[k], shading="auto", **mesh_style)
            ax.set_title(str(t[k])[:16] + " UTC", fontsize=9)
            ax.set_xlabel("Longitude (deg E)")
            ax.set_ylabel("Latitude (deg N)")
        fig.colorbar(im, ax=axes.ravel().tolist(), label="10 m wind speed (m/s)", shrink=.8, **colorbar_style)
        fig.suptitle("ERA5 wind check — first 8 time steps; no coastline or ocean mask")
        fig.savefig(args.output / "wind_speed.png", dpi=160)
        plt.close(fig)
    check("原文件未修改", sha256(source) == before, before)
    result = {"input": str(source), "sha256": before, "sizes": dict(ds.sizes), "times_utc": [str(x) for x in t], "variables": stats, "peak": peak, "expver": np.unique(ds.expver.values).tolist() if "expver" in ds else None, "passed": all(c["passed"] for c in checks), "checks": checks}
    (args.output / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    lines = ["# ERA5 风场轻量检查", "", f"输入：{source}", "", f"结论：{'请求一致性检查通过' if result['passed'] else '存在未通过项，请核对'}", "", "检查范围：文件可读性、请求参数一致性、有限值和只读完整性；不代表已经验证 ERA5 的观测精度或事件算法。", "", "|检查项|结果|说明|", "|---|---|---|"]
    lines += [f"|{c['name']}|{'通过' if c['passed'] else '未通过'}|{c['detail']}|" for c in checks]
    lines += ["", "## 实际数据", "", f"维度：{dict(ds.sizes)}", f"资料版本 expver：{result['expver']}（保留该字段供后续资料版本核查）", "", "时间（UTC）：", *[f"- {x}" for x in result['times_utc']], "", f"变量统计：{stats}"]
    if peak:
        lines += ["", f"样本最大风速：{peak['speed_ms']:.4f} m/s；{peak['utc']} UTC；{peak['latitude']}°N，{peak['longitude']}°E。", "", "![各时次风速](wind_speed.png)"]
    if result["expver"] and any(str(x).lstrip("0") == "5" for x in result["expver"]):
        lines += ["", "版本提示：expver=0005 对应 ERA5T 初步发布资料；可以用于开发，正式分析时应记录版本并核查最终 ERA5 更新。", "官方说明：https://confluence.ecmwf.int/pages/viewpage.action?pageId=414588701"]
    lines += ["", "图中包含陆地格点，未作海洋掩膜；后续与波浪共同有效范围对齐。负风分量正常。样本最大值不是官方台风中心最大持续风速，也不能仅凭本检查判定历史极端。", "", "通过后可用于后续风浪对齐；波浪文件和其他日期仍需各自检查。"]
    (args.output / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"检查未完成：{exc}", file=sys.stderr)
        sys.exit(2)
