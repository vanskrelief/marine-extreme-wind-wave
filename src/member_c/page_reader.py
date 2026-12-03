"""成员C只读数据层：校验并读取成员B的版本化结果，不重新计算事件。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
from typing import Any

import pandas as pd
from src.member_c.share_paths import resolve_source_path


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_ROOT = ROOT / "outputs" / "member_B_runs"
CONTEXT_KEYS = ("run_id", "schema_version", "algorithm_version", "rule_version", "threshold_mode", "is_demo")


class BundleError(ValueError):
    """结果目录不完整、被改写或跨版本混用。"""


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_latest(output_root: Path = DEFAULT_OUTPUT_ROOT) -> Path:
    output_root = Path(output_root).resolve()
    pointer = _json(output_root / "latest.json")
    if pointer.get("status") != "complete" or not pointer.get("directory"):
        raise BundleError("latest.json没有指向完整运行")
    run = (output_root / pointer["directory"]).resolve()
    if not run.is_relative_to(output_root) or run.name != pointer["run_id"]:
        raise BundleError("latest.json运行目录不安全或与run_id不一致")
    return run


def verify_bundle(run_dir: Path) -> dict[str, Any]:
    """按manifest核验全部产物和核心跨文件版本字段。"""
    run_dir = Path(run_dir).resolve()
    manifest = _json(run_dir / "manifest.json")
    if manifest.get("status") != "complete" or manifest.get("run_id") != run_dir.name:
        raise BundleError("运行目录与manifest身份不一致")
    expected = set(manifest.get("artifacts", {}))
    actual = {p.relative_to(run_dir).as_posix() for p in run_dir.rglob("*") if p.is_file() and p.name != "manifest.json"}
    if expected != actual:
        raise BundleError("运行文件清单不一致")
    for relative, expected_hash in manifest["artifacts"].items():
        path = (run_dir / relative).resolve()
        if not path.is_relative_to(run_dir) or _sha256(path) != expected_hash:
            raise BundleError(f"结果文件哈希不一致：{relative}")
    return manifest


def _check_context(obj: dict[str, Any], manifest: dict[str, Any], source: str) -> None:
    for key in CONTEXT_KEYS:
        if obj.get(key) != manifest.get(key):
            raise BundleError(f"跨文件版本不一致：{source}/{key}")


def _read_csv(path: Path, time_columns: tuple[str, ...] = ()) -> pd.DataFrame:
    frame = pd.read_csv(path)
    for column in time_columns:
        if column in frame:
            frame[column] = pd.to_datetime(frame[column], utc=True, errors="coerce")
    return frame


@dataclass
class DashboardData:
    run_dir: Path
    manifest: dict[str, Any]
    thresholds: dict[str, Any]
    validation: dict[str, Any]
    region_validation: dict[str, Any]
    point_validation: dict[str, Any]
    events: list[dict[str, Any]]
    point_events: list[dict[str, Any]]
    nodes: pd.DataFrame
    edges: pd.DataFrame
    review_queue: pd.DataFrame
    event_timeseries: pd.DataFrame
    point_series: pd.DataFrame
    geojson: dict[str, Any]
    track: pd.DataFrame
    track_warning: str | None

    @property
    def run_id(self) -> str:
        return str(self.manifest["run_id"])


def load_bundle(run_dir: Path, verify: bool = True) -> DashboardData:
    run_dir = Path(run_dir).resolve()
    manifest = verify_bundle(run_dir) if verify else _json(run_dir / "manifest.json")
    thresholds = _json(run_dir / "thresholds.json")
    validation = _json(run_dir / "validation.json")
    region_validation = _json(run_dir / "region" / "validation.json")
    point_validation = _json(run_dir / "point" / "validation.json")
    events = _json(run_dir / "region" / "events.json")
    point_events = _json(run_dir / "point" / "point_events.json")
    geojson = _json(run_dir / "region" / "objects.geojson")
    for source, obj in (("thresholds.json", thresholds), ("validation.json", validation),
                        ("region/validation.json", region_validation), ("point/validation.json", point_validation),
                        ("objects.geojson", geojson)):
        _check_context(obj, manifest, source)
    for source, rows in (("events.json", events), ("point_events.json", point_events)):
        for row in rows:
            _check_context(row, manifest, source)

    nodes = _read_csv(run_dir / "region" / "nodes.csv", ("time_utc",))
    edges = _read_csv(run_dir / "region" / "edges.csv")
    review = _read_csv(run_dir / "region" / "review_queue.csv", ("source_time_utc", "target_time_utc"))
    series = _read_csv(run_dir / "region" / "event_timeseries.csv", ("time_utc",))
    point_series = _read_csv(run_dir / "point" / "point_series_with_events.csv", ("time_utc", "time_beijing"))
    for source, frame in (("nodes.csv", nodes), ("edges.csv", edges), ("review_queue.csv", review),
                          ("event_timeseries.csv", series), ("point_series_with_events.csv", point_series)):
        for key in CONTEXT_KEYS:
            if key not in frame.columns:
                raise BundleError(f"跨文件版本字段不一致：{source}/{key}")
            if frame.empty:
                continue
            if key == "is_demo":
                actual = frame[key].map(lambda value: str(value).strip().lower() in {"true", "1"})
                matches = actual.eq(bool(manifest[key])).all()
            else:
                # pandas会把schema_version=0.3推断为浮点数；版本比较统一转字符串。
                matches = frame[key].astype(str).eq(str(manifest[key])).all()
            if not matches:
                raise BundleError(f"跨文件版本字段不一致：{source}/{key}")

    track = pd.DataFrame()
    track_warning = None
    track_source = manifest.get("sources", {}).get("track_input", {})
    track_path = resolve_source_path(track_source["path"]) if track_source.get("path") else None
    if not track_path or not track_path.exists():
        track_warning = "台风路径源文件不可用，地图不叠加路径。"
    elif _sha256(track_path) != track_source.get("sha256"):
        track_warning = "台风路径源文件已变化，已阻止跨版本叠加。"
    else:
        track = pd.read_csv(track_path, dtype={"storm_id": str})
        track["valid_time_utc"] = pd.to_datetime(track["valid_time_utc"], utc=True, errors="coerce")
        track = track.dropna(subset=["valid_time_utc", "latitude", "longitude"])

    return DashboardData(run_dir, manifest, thresholds, validation, region_validation, point_validation,
                         events, point_events, nodes, edges, review, series, point_series, geojson, track, track_warning)


def load_latest(output_root: Path = DEFAULT_OUTPUT_ROOT, verify: bool = True) -> DashboardData:
    return load_bundle(resolve_latest(output_root), verify=verify)


def event_features(data: DashboardData, event_id: str, time_utc: Any | None = None) -> dict[str, Any]:
    wanted_time = pd.Timestamp(time_utc).tz_convert("UTC") if time_utc is not None else None
    features = []
    for feature in data.geojson.get("features", []):
        props = feature.get("properties", {})
        if props.get("event_id") != event_id:
            continue
        feature_time = pd.to_datetime(props.get("time_utc"), utc=True, errors="coerce")
        if wanted_time is None or feature_time == wanted_time:
            features.append(feature)
    return {key: value for key, value in data.geojson.items() if key != "features"} | {"features": features}


def event_nodes(data: DashboardData, event_id: str) -> pd.DataFrame:
    return data.nodes.loc[data.nodes["event_id"].eq(event_id)].sort_values(["time_utc", "node_id"]).copy()


def event_edges(data: DashboardData, event_id: str) -> pd.DataFrame:
    ids = set(event_nodes(data, event_id)["node_id"].astype(int))
    return data.edges.loc[data.edges["source"].isin(ids) & data.edges["target"].isin(ids)].copy()
