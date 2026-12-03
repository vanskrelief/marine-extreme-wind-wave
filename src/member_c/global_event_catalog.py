"""Select event markers from globally complete catalog forecast publications."""

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path

from src.member_b.vis_event_series import ACTIVE, ARTIFACT
from src.member_c.analysis_catalog import published_times
from src.member_c.vis_reader import ROOT, VisData


FIRST_CYCLE_ID = "2026111012"
LAST_CYCLE_ID = "2026112606"
DOMAIN_ID = "s90_n90_global_lon"
INDEX = Path("outputs/member_B_expanded_forecasts/cycles.json")


@dataclass(frozen=True)
class CatalogCycle:
    cycle_id: str
    run_id: str
    valid_times: tuple[datetime, ...]
    event_count: int
    manifest_path: str
    manifest_sha256: str


@dataclass(frozen=True)
class CatalogMarker:
    cycle_id: str
    run_id: str
    event_id: str
    event_number: int
    local_event_id: str
    valid_time: str
    longitude: float
    latitude: float
    wind_peak_ms: float
    wave_peak_m: float
    area_km2: float


EventFrames = tuple[tuple[datetime, CatalogMarker], ...]


@dataclass(frozen=True)
class GlobalEventCatalog:
    cycles: tuple[CatalogCycle, ...]
    valid_times: tuple[datetime, ...]
    _root: Path

    def overlapping_cycles(self, start: datetime, end: datetime) -> tuple[CatalogCycle, ...]:
        """Return versions that have a published forecast frame inside the window."""
        if start.utcoffset() is None or end.utcoffset() is None or start > end:
            raise ValueError("请选择有效的起止时间（UTC）。")
        return tuple(cycle for cycle in self.cycles if any(start <= time <= end for time in cycle.valid_times))

    def select(self, start: datetime, end: datetime) -> tuple[CatalogMarker, ...]:
        """Return one marker per event with an active frame in the inclusive window."""
        markers = []
        for cycle in self.overlapping_cycles(start, end):
            try:
                event_frames = _load_event_frames(self._root, cycle)
            except (OSError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"无法读取全球事件目录中的预报版本 {cycle.cycle_id}：{exc}") from exc
            for frames in event_frames:
                # Frames are chronological, so max retains the earliest exact tie.
                peak = max(
                    (marker for time, marker in frames if start <= time <= end),
                    key=lambda marker: (marker.wave_peak_m, marker.wind_peak_ms),
                    default=None,
                )
                if peak is not None:
                    markers.append(peak)
        return tuple(markers)


def load_global_event_catalog(root: Path = ROOT, *, index_bytes: bytes | None = None) -> GlobalEventCatalog:
    """Bind each cycle to the exact manifest and hash declared by the live index."""
    root = root.resolve()
    try:
        snapshot = (root / INDEX).read_bytes() if index_bytes is None else index_bytes
        index = json.loads(snapshot)["cycles"]
        if not isinstance(index, dict):
            raise ValueError("无效的轮次索引")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("无法读取全球事件目录使用的预报版本索引。") from exc

    cycles = []
    for cycle_id, entry in sorted(index.items()):
        if not (FIRST_CYCLE_ID <= cycle_id <= LAST_CYCLE_ID and isinstance(entry, dict)
                and entry.get("domain_id") == DOMAIN_ID):
            continue
        try:
            cycle = _load_cycle(
                root, cycle_id, entry["run_id"], entry["manifest_path"], entry["manifest_sha256"],
            )
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"无法读取全球事件目录中的预报版本 {cycle_id}：{exc}") from exc
        cycles.append(cycle)
    all_times = tuple(sorted({time for cycle in cycles for time in cycle.valid_times}))
    return GlobalEventCatalog(tuple(cycles), all_times, root)


@lru_cache(maxsize=128)
def _load_cycle(root, cycle_id, run_id, manifest_path, manifest_sha256):
    if not manifest_sha256:
        raise ValueError("索引缺少发布校验值。")
    reader = VisData(manifest_path, manifest_sha256, root=root)
    if reader.run_id != run_id:
        raise ValueError("索引与发布标识不一致。")
    context_id = "expanded-forecast-" + cycle_id
    context = reader.context_metadata(context_id)
    coverage = context["spatial_domain"]["coverage"]
    if (context["mode"] != "forecast" or context["cycle_id"] != cycle_id
            or context["spatial_domain"]["center_bounds"] != [0.0, -90.0, 359.5, 90.0]
            or coverage["shape"] != "global_0p5_complete"
            or coverage["uncovered_grid_cells"] != 0):
        raise ValueError("预报资料窗缺少完整的全球格点覆盖。")

    times = published_times(context)
    utc_times = tuple(datetime.fromisoformat(time).astimezone(timezone.utc) for time in times)
    release_context = next(row for row in reader.contexts() if row["context_id"] == context_id)
    return CatalogCycle(cycle_id, run_id, utc_times, release_context["event_family_count"],
                        manifest_path, manifest_sha256)


@lru_cache(maxsize=64)
def _load_event_frames(root: Path, cycle: CatalogCycle) -> tuple[EventFrames, ...]:
    reader = VisData(cycle.manifest_path, cycle.manifest_sha256, root=root)
    context_id = "expanded-forecast-" + cycle.cycle_id
    times = tuple(time.isoformat().replace("+00:00", "Z") for time in cycle.valid_times)
    series = reader.context_evidence(context_id, ARTIFACT)
    event_rows = reader.context_evidence(context_id, "events.json")
    summary = reader.context_evidence(context_id, "summary.json")["events"]
    events = {row["event_id"]: row for row in event_rows}
    if (len(events) != cycle.event_count or len(events) != len(event_rows)
            or events.keys() != summary.keys() or events.keys() != series.keys()):
        raise ValueError("事件编号与已发布的过程数据不一致。")

    representatives = _representative_nodes(reader.context_evidence(context_id, "objects.geojson"))
    all_frames = []
    for event_number, event_id in enumerate(summary, 1):
        (source,) = events[event_id]["source_events"]
        rows = series[event_id]
        if tuple(row["valid_time_utc"] for row in rows) != times:
            raise ValueError("事件过程与预报有效时间轴不一致。")
        active = []
        for time, row in zip(cycle.valid_times, rows, strict=True):
            if row["event_status"] != ACTIVE:
                continue
            valid_time = row["valid_time_utc"]
            node = representatives.pop((event_id, valid_time))
            marker = CatalogMarker(
                cycle_id=cycle.cycle_id, run_id=cycle.run_id, event_id=event_id,
                event_number=event_number, local_event_id=source["local_event_id"],
                valid_time=valid_time, longitude=(node["longitude"] + 180) % 360 - 180,
                latitude=node["latitude"], wind_peak_ms=row["wind_peak_ms"],
                wave_peak_m=row["wave_peak_m"], area_km2=row["area_km2"],
            )
            active.append((time, marker))
        if not active:
            raise ValueError("已发布事件缺少有效时次。")
        all_frames.append(tuple(active))
    if representatives:
        raise ValueError("事件位置与已发布的有效时次不一致。")
    return tuple(all_frames)


def _representative_nodes(collection):
    """Use the published centroid of the largest connected patch at each frame."""
    representatives = {}
    for feature in collection["features"]:
        node = feature["properties"]
        key = node["event_id"], node["valid_time_utc"]
        current = representatives.get(key)
        if current is None or (node["area_km2"], -node["node_id"]) > (current["area_km2"], -current["node_id"]):
            representatives[key] = node
    return representatives
