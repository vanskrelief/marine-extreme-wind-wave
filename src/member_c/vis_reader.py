"""Read one immutable VIS release, loading and verifying only selected contexts.

Scientific arrays and JSON documents are read from the same verified in-memory
snapshots. Query methods select published results; they never run diagnostics.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import io
import json
import math
from pathlib import Path, PurePosixPath
import re

import numpy as np
import xarray as xr

from src.member_b.vis_event_series import ACTIVE, ARTIFACT, METRICS, UNKNOWN, ABSENT, event_rows
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENTRY = "outputs/member_B_vis_v1/latest.json"
RELEASE_SCHEMA = "vis-diagnostics-release-1.0.0"
POINTER_SCHEMA = "vis-diagnostics-pointer-1.0.0"
REQUIRED = {
    "context.json", "frames.nc", "membership.nc", "point_statistics.json",
    "regional_series.json", "summary.json", "events.json", "track.geojson",
    "objects.geojson",
}
FRAME_FIELDS = {
    "u10", "v10", "u10_speed", "hs", "wind_threshold_ms", "hs_threshold_m",
    "wind_valid", "wave_valid", "joint_valid", "analysis_valid", "threshold_valid",
    "wind_threshold_valid", "wave_threshold_valid", "wind_analysis_valid", "wave_analysis_valid",
    "wind_to_deg", "wind_from_deg", "compound_state",
}


class VisReadError(ValueError):
    """A failed identity, integrity or exact-selection check."""


def _safe(root, value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise VisReadError("Invalid published relative path: " + str(value))
    parts = PurePosixPath(value)
    if not parts.parts or parts.is_absolute() or ".." in parts.parts or value != parts.as_posix():
        raise VisReadError("Published path escapes its root: " + value)
    path = root.joinpath(*parts.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise VisReadError("Published path escapes its root: " + value)
    if any(p.is_symlink() for p in (path, *path.parents) if p != root.parent):
        raise VisReadError("Symlinks are not valid published dependencies: " + value)
    return path


def _json(raw):
    def reject(value):
        raise VisReadError("Non-finite JSON value: " + value)
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=reject)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise VisReadError("Invalid published JSON") from exc


def _bytes(path, expected=None):
    """Hash the bytes that will actually be decoded, with a read-stability check."""
    try:
        before = path.stat()
        raw = path.read_bytes()
        after = path.stat()
    except OSError as exc:
        raise VisReadError("Published file unavailable: " + str(path)) from exc
    signature = lambda s: (s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino)
    if signature(before) != signature(after) or len(raw) != after.st_size:
        raise VisReadError("Published file changed while being read: " + str(path))
    actual = hashlib.sha256(raw).hexdigest()
    if expected is not None and actual != expected:
        raise VisReadError("Published SHA-256 mismatch: " + str(path))
    return raw, actual


def _time(value):
    return np.datetime_as_string(np.datetime64(value, "ns"), unit="s") + "Z"


def _scalar(value):
    if isinstance(value, np.ndarray) and value.ndim == 0:
        return _scalar(value[()])
    if isinstance(value, (np.datetime64,)):
        return _time(value)
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _index(value, size, name):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)) or not 0 <= value < size:
        raise VisReadError("Invalid " + name)
    return int(value)


class VisData:
    """A version-locked, copy-isolated view of published VIS diagnostics."""

    def __init__(self, entry=None, expected_manifest_sha256=None, root=ROOT):
        self.root = Path(root).resolve()
        requested = Path(entry) if entry is not None else Path(DEFAULT_ENTRY)
        if requested.is_absolute():
            try:
                requested = requested.relative_to(self.root)
            except ValueError as exc:
                raise VisReadError("Entry outside project root") from exc
        entry_path = _safe(self.root, requested.as_posix())
        initial, initial_hash = _bytes(entry_path)
        record = _json(initial)
        if not isinstance(record, dict):
            raise VisReadError("VIS manifest/pointer must be a JSON object")
        if entry_path.name == "latest.json":
            if record.get("schema_version") != POINTER_SCHEMA or record.get("status") != "verified":
                raise VisReadError("Unverified VIS pointer")
            self._manifest_path = _safe(self.root, record.get("manifest_path"))
            pointer_hash = record.get("manifest_sha256")
            if not isinstance(pointer_hash, str) or not re.fullmatch("[0-9a-f]{64}", pointer_hash):
                raise VisReadError("VIS pointer omits a valid manifest digest")
            if expected_manifest_sha256 is not None and pointer_hash != expected_manifest_sha256:
                raise VisReadError("Expected manifest differs from VIS pointer")
            raw, actual_hash = _bytes(self._manifest_path, pointer_hash)
            manifest = _json(raw)
            if not isinstance(manifest, dict):
                raise VisReadError("VIS manifest must be a JSON object")
            if manifest.get("run_id") != record.get("run_id"):
                raise VisReadError("Pointer and manifest identities differ")
        else:
            self._manifest_path = entry_path
            raw, actual_hash, manifest = initial, initial_hash, record
        if expected_manifest_sha256 is not None and actual_hash != expected_manifest_sha256:
            raise VisReadError("Expected manifest SHA-256 mismatch")
        if manifest.get("schema_version") != RELEASE_SCHEMA or manifest.get("status") != "complete":
            raise VisReadError("Incomplete or unsupported VIS release")
        if not isinstance(manifest.get("run_id"), str) or not manifest["run_id"]:
            raise VisReadError("Missing VIS release identity")
        if "identity" in manifest:
            identity_hash = hashlib.sha256(json.dumps(manifest["identity"], sort_keys=True,
                separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
            if manifest["run_id"] != identity_hash:
                raise VisReadError("VIS release identity hash mismatch")
        self._run_id, self._manifest_sha256 = manifest["run_id"], actual_hash
        self._release_root = self._manifest_path.parent
        self._manifest, self._manifest_bytes = manifest, raw
        self._contexts = manifest.get("contexts")
        self._files = manifest.get("files")
        if not isinstance(self._contexts, dict) or not self._contexts or not isinstance(self._files, dict):
            raise VisReadError("Missing VIS context index or file index")
        for path, digest in self._files.items():
            _safe(self._release_root, path)
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise VisReadError("Invalid published file digest")
        for cid, info in self._contexts.items():
            if (not isinstance(cid, str) or not isinstance(info, dict)
                    or not re.fullmatch(r"[A-Za-z0-9_-]+", cid) or info.get("path") != "contexts/" + cid):
                raise VisReadError("Invalid VIS context identity/path")
            if (type(info.get("frame_count")) is not int or info["frame_count"] < 1
                    or not isinstance(info.get("grid_shape"), list) or len(info["grid_shape"]) != 2
                    or any(type(n) is not int or n < 2 for n in info["grid_shape"])):
                raise VisReadError("Invalid VIS context dimensions")
            if not all(info["path"] + "/" + name in self._files for name in REQUIRED):
                raise VisReadError("Context index omits required artifacts: " + cid)
        self._loaded = {}

    @property
    def run_id(self):
        return self._run_id

    @property
    def manifest_sha256(self):
        return self._manifest_sha256

    @property
    def manifest_path(self):
        return self._manifest_path.relative_to(self.root).as_posix()

    def _guard(self):
        # This tiny manifest is always hashed. Filesystem timestamps alone never
        # establish integrity. A changed latest pointer cannot retarget this object.
        _safe(self.root, self._manifest_path.relative_to(self.root).as_posix())
        _bytes(self._manifest_path, self.manifest_sha256)

    def contexts(self):
        self._guard()
        return [{"context_id": cid, **deepcopy(info)} for cid, info in self._contexts.items()]

    def _validate_context(self, context_id, context):
        info = self._contexts[context_id]
        if (not isinstance(context, dict) or context.get("context_id") != context_id
                or context.get("dataset_version") != self.run_id
                or any(name not in context or context[name] != info.get(name) for name in ("mode", "case_id", "cycle_id"))):
            raise VisReadError("Context and release identity mismatch")

    def context_metadata(self, context_id):
        """Read the small, hash-bound window record without loading its arrays."""
        self._guard()
        if context_id in self._loaded:
            return self.context(context_id)
        if context_id not in self._contexts:
            raise VisReadError("Unknown VIS context: " + str(context_id))
        name = self._contexts[context_id]["path"] + "/context.json"
        raw, _ = _bytes(_safe(self._release_root, name), self._files[name])
        context = _json(raw)
        self._validate_context(context_id, context)
        return {**context, **self._identity(context_id)}

    def context_evidence(self, context_id, filename):
        """Read a manifest-bound JSON sidecar for the same context."""
        self._guard()
        if filename not in ('association.json', 'validation.json', 'events.json',
                            'summary.json', 'objects.geojson', ARTIFACT):
            raise VisReadError('Unsupported VIS evidence artifact')
        info = self._contexts.get(context_id)
        name = info['path'] + '/' + filename if info is not None else None
        if name not in self._files:
            raise VisReadError(f'Published VIS evidence unavailable: {context_id}/{filename}')
        raw, _ = _bytes(_safe(self._release_root, name), self._files[name])
        return _json(raw)

    def _load(self, context_id):
        self._guard()
        if not isinstance(context_id, str) or context_id not in self._contexts:
            raise VisReadError("Unknown VIS context: " + str(context_id))
        if context_id in self._loaded:
            return self._loaded[context_id]
        info = self._contexts[context_id]
        prefix = info["path"] + "/"
        snapshots = {name[len(prefix):]: _bytes(_safe(self._release_root, name), expected)[0]
                     for name, expected in self._files.items() if name.startswith(prefix)}
        values = {name: _json(snapshots[name]) for name in REQUIRED if not name.endswith(".nc")}
        context = values["context.json"]
        if (not isinstance(context, dict) or not isinstance(values["point_statistics.json"], dict)
                or not isinstance(values["summary.json"], dict)
                or not isinstance(values["events.json"], list)
                or not isinstance(values["regional_series.json"], list)):
            raise VisReadError("Invalid VIS context artifact JSON type")
        self._validate_context(context_id, context)
        arrays = {}
        try:
            for name in ("frames.nc", "membership.nc"):
                # Keep membership lazy over the verified byte snapshot: large
                # event/time grids must never materialize all events at once.
                opened = xr.open_dataset(io.BytesIO(snapshots[name]), engine="h5netcdf")
                if name == "membership.nc":
                    arrays[name] = opened
                else:
                    with opened:
                        arrays[name] = opened.load()
        except (OSError, ValueError, KeyError) as exc:
            raise VisReadError("Invalid VIS NetCDF") from exc
        frames, membership = arrays["frames.nc"], arrays["membership.nc"]
        dims = ("valid_time", "latitude", "longitude")
        expected_shape = (info.get("frame_count"), *info.get("grid_shape", []))
        if tuple(frames.sizes.get(d) for d in dims) != expected_shape:
            raise VisReadError("Frame shape differs from context index")
        if any(name not in frames or frames[name].dims != dims for name in FRAME_FIELDS):
            raise VisReadError("Missing or incompatible published frame fields")
        if "cell_area_km2" not in frames or frames.cell_area_km2.dims != ("latitude", "longitude"):
            raise VisReadError("Missing published cell area")
        for axis in dims:
            if axis not in frames.coords or frames[axis].dims != (axis,):
                raise VisReadError("Missing exact frame coordinate: " + axis)
            if axis not in membership.coords or not np.array_equal(frames[axis], membership[axis]):
                raise VisReadError("Membership grid/time differs from frames")
        if not np.issubdtype(frames.valid_time.dtype, np.datetime64):
            raise VisReadError("Frame time coordinate must use UTC datetime64")
        times = frames.valid_time.values.astype("datetime64[ns]")
        if np.isnat(times).any() or not len(times) or np.any(np.diff(times) <= np.timedelta64(0, "ns")):
            raise VisReadError("Frame times must be unique and increasing")
        for axis in ("latitude", "longitude"):
            coords = frames[axis].values
            if len(coords) < 2 or not np.issubdtype(coords.dtype, np.number) or not np.isfinite(coords).all() or not (
                np.all(np.diff(coords) > 0) or np.all(np.diff(coords) < 0)
            ) or not np.allclose(np.abs(np.diff(coords)), .5):
                raise VisReadError("Expected original regular 0.5 degree coordinate")
        if "member" not in membership or membership.member.dims != ("event", *dims):
            raise VisReadError("Invalid event membership dimensions")
        chunk = membership.member.encoding.get('chunksizes') or (1, min(16, len(times)))
        event_step, time_step = max(1, int(chunk[0])), max(1, int(chunk[1]))
        spatial_size = frames.sizes['latitude'] * frames.sizes['longitude']
        if frames.sizes['longitude'] == 720:
            # Global publications store one frame per disk chunk. Coalesce a
            # few frames per validation read, still below the memory cap.
            time_step = max(time_step, min(16, len(times)))
        while event_step * time_step * spatial_size > 32 * 1024**2:
            if event_step >= time_step and event_step > 1:
                event_step = max(1, event_step // 2)
            elif time_step > 1:
                time_step = max(1, time_step // 2)
            else:
                break
        for event_index in range(0, membership.sizes['event'], event_step):
            for time_index in range(0, len(times), time_step):
                block = membership.member.isel(event=slice(event_index, event_index + event_step),
                                               valid_time=slice(time_index, time_index + time_step)).values
                if np.any((block != 0) & (block != 1)):
                    raise VisReadError("Invalid event membership values")
        # Point/event reads continue to use the immutable compressed snapshot.
        # No current disk file is reopened by these lazy selections.
        event_ids = [_scalar(v) for v in membership.event.values]
        events = values["events.json"]
        if any(not isinstance(e, dict) or not isinstance(e.get("event_id"), str) for e in events):
            raise VisReadError("Published events omit event identity")
        if len(event_ids) != len(set(event_ids)) or set(event_ids) != {e["event_id"] for e in events}:
            raise VisReadError("Event membership identity mismatch")
        if ARTIFACT in snapshots:
            series = _json(snapshots[ARTIFACT])
            if not isinstance(series, dict) or set(series) != set(event_ids):
                raise VisReadError("Event-series inventory differs from published membership")
            values[ARTIFACT] = series
        elif "event_series_source" in context:
            raise VisReadError("Published event-series artifact is missing")
        ny, nx = info["grid_shape"]
        if set(values["point_statistics.json"]) != {f"{y}:{x}" for y in range(ny) for x in range(nx)}:
            raise VisReadError("Published point statistics do not cover the original grid")
        if len(values["regional_series.json"]) != info["frame_count"]:
            raise VisReadError("Published regional series differs from frame count")
        for name in ("track.geojson", "objects.geojson"):
            if not isinstance(values[name], dict) or values[name].get("type") != "FeatureCollection" or not isinstance(values[name].get("features"), list):
                raise VisReadError("Invalid published GeoJSON: " + name)
        # Only complete verified snapshots enter the cache. Never reopen science
        # files for an already loaded context, even if a disk copy later changes.
        self._loaded[context_id] = {"json": values, "frames": frames, "membership": membership,
                                    "bytes": snapshots}
        return self._loaded[context_id]

    def _identity(self, context_id):
        return {"context_id": context_id, "dataset_version": self.run_id,
                "manifest_sha256": self.manifest_sha256}

    def context(self, context_id):
        return {**deepcopy(self._load(context_id)["json"]["context.json"]), **self._identity(context_id)}

    def point(self, context_id, y, x):
        bundle = self._load(context_id)
        frames, members = bundle["frames"], bundle["membership"]
        y, x = _index(y, frames.sizes["latitude"], "latitude index"), _index(x, frames.sizes["longitude"], "longitude index")
        point = frames.isel(latitude=y, longitude=x)
        member = members.member.isel(latitude=y, longitude=x).values
        event_ids = [_scalar(v) for v in members.event.values]
        mapping_available = members.attrs.get("status", "available") == "available"
        series, memberships = [], []
        for i, t in enumerate(frames.valid_time.values):
            row = {"frame_index": i, "valid_time_utc": _time(t)}
            for name, var in point.variables.items():
                if name in {"valid_time", "latitude", "longitude"}:
                    continue
                if var.dims == ("valid_time",):
                    row[name] = _scalar(var.values[i])
                elif var.ndim == 0:
                    row[name] = _scalar(var.values)
            ids = [event_ids[e] for e in range(len(event_ids)) if member[e, i]] if mapping_available else None
            row["regional_event_ids"] = ids
            series.append(row)
            memberships.append(ids)
        return {**self._identity(context_id), "grid_latitude_index": y, "grid_longitude_index": x,
                "sample_coordinates": {"longitude": float(frames.longitude.values[x]), "latitude": float(frames.latitude.values[y])},
                "series": series, "statistics": deepcopy(bundle["json"]["point_statistics.json"][f"{y}:{x}"]),
                "regional_event_ids_by_time": memberships}

    def frame(self, context_id, index):
        bundle = self._load(context_id)
        frames = bundle["frames"]
        index = _index(index, frames.sizes["valid_time"], "frame index")
        stamp = _time(frames.valid_time.values[index])
        def at_time(name):
            return {"type": "FeatureCollection", "features": [deepcopy(f) for f in bundle["json"][name]["features"]
                    if f.get("properties", {}).get("valid_time_utc") == stamp]}
        return {**self._identity(context_id), "frame_index": index, "valid_time_utc": stamp,
                "fields": frames.isel(valid_time=index).copy(deep=True),
                "current_track": at_time("track.geojson"), "current_geometry": at_time("objects.geojson")}

    def regional(self, context_id):
        return deepcopy(self._load(context_id)["json"]["regional_series.json"])

    def summary(self, context_id):
        return deepcopy(self._load(context_id)["json"]["summary.json"])

    def events(self, context_id):
        return deepcopy(self._load(context_id)["json"]["events.json"])

    def event_process(self, context_id, event_id):
        bundle = self._load(context_id)
        frames, members = bundle["frames"], bundle["membership"]
        if event_id not in members.event.values:
            raise VisReadError("Event is absent from this published window: " + str(event_id))
        if ARTIFACT not in bundle["json"]:
            legacy = bundle.setdefault("derived_event_series", {})
            if event_id not in legacy:
                legacy[event_id] = event_rows(frames, members.member.sel(event=event_id))
            return {"rows": deepcopy(legacy[event_id]), "source": "recomputed_from_same_release_membership_and_frames"}
        rows = bundle["json"][ARTIFACT][event_id]
        if not isinstance(rows, list) or len(rows) != frames.sizes["valid_time"]:
            raise VisReadError("Event series does not cover the whole time axis")
        for i, (row, time) in enumerate(zip(rows, frames.valid_time.values, strict=True)):
            if row["frame_index"] != i or row["valid_time_utc"] != _time(time):
                raise VisReadError("Event series frame/time differs from published grid")
            status, count = row["event_status"], row["member_cells"]
            values = tuple(row[key] for key in METRICS)
            valid = ((status == ACTIVE and type(count) is int and count > 0
                      and all(type(value) in (int, float) and math.isfinite(value) for value in values)
                      and values[0] > 0)
                     or (status == ABSENT and count == 0 and values == (0, None, None))
                     or (status == UNKNOWN and count is None and values == (None, None, None)))
            if not valid:
                raise VisReadError("Event series status and metric values disagree")
        return {"rows": deepcopy(rows), "source": bundle["json"]["context.json"]["event_series_source"]}

    def select_point(self, context_id, lon, lat):
        bundle = self._load(context_id)
        frames = bundle["frames"]
        if isinstance(lon, (bool, np.bool_)) or isinstance(lat, (bool, np.bool_)):
            raise VisReadError("Click coordinates must be finite numbers")
        try:
            lon, lat = float(lon), float(lat)
        except (TypeError, ValueError) as exc:
            raise VisReadError("Click coordinates must be finite numbers") from exc
        if not math.isfinite(lon) or not math.isfinite(lat):
            raise VisReadError("Click coordinates must be finite numbers")
        ys, xs = frames.latitude.values, frames.longitude.values
        bounds = [float(xs.min()-.25), float(ys.min()-.25), float(xs.max()+.25), float(ys.max()+.25)]
        spatial = bundle["json"]["context.json"].get("spatial_domain", {})
        domain = spatial.get("bounds")
        if domain is not None:
            if len(domain) != 4 or not np.isfinite(domain).all():
                raise VisReadError("Invalid declared spatial bounds")
            bounds = [max(bounds[0], domain[0]), max(bounds[1], domain[1]),
                      min(bounds[2], domain[2]), min(bounds[3], domain[3])]
        result = {**self._identity(context_id), "click_coordinates": {"longitude": lon, "latitude": lat}}
        wrap_center = spatial.get("longitude_wrap_center")
        if wrap_center is not None:
            lon = (lon - wrap_center + 180.0) % 360.0 - 180.0 + wrap_center
        periodic = bool(spatial.get("periodic_longitude"))
        if (not periodic and not bounds[0] <= lon <= bounds[2]) or not bounds[1] <= lat <= bounds[3]:
            return {**result, "status": "out_of_domain", "grid_latitude_index": None,
                    "grid_longitude_index": None, "sample_coordinates": None, "selection_distance_km": None}
        longitude_distance = np.abs((xs-lon+180) % 360-180) if periodic else np.abs(xs-lon)
        y, x = int(np.argmin(np.abs(ys-lat))), int(np.argmin(longitude_distance))
        if 'domain_covered' in frames and not bool(frames.domain_covered.values[y, x]):
            return {**result, 'status': 'out_of_domain', 'grid_latitude_index': None,
                    'grid_longitude_index': None, 'sample_coordinates': None, 'selection_distance_km': None,
                    'reason': 'outside_published_union_coverage'}
        sampled_lat, sampled_lon = float(ys[y]), float(xs[x])
        phi, phi2 = math.radians(lat), math.radians(sampled_lat)
        a = math.sin((phi2-phi)/2)**2 + math.cos(phi)*math.cos(phi2)*math.sin(math.radians(sampled_lon-lon)/2)**2
        distance = 2*6371*math.asin(math.sqrt(min(1., max(0., a))))
        return {**result, "status": "selected", "grid_latitude_index": y, "grid_longitude_index": x,
                "sample_coordinates": {"longitude": sampled_lon, "latitude": sampled_lat},
                "selection_distance_km": distance}

    def map_axes(self, context_id):
        frames = self._load(context_id)["frames"]
        return {"latitude": frames.latitude.values.tolist(), "longitude": frames.longitude.values.tolist(),
                "valid_time": [_time(t) for t in frames.valid_time.values]}

    def replay_fields(self, context_id):
        frames = self._load(context_id)["frames"]
        names = ("u10_speed", "hs", "wind_valid", "wave_valid", "analysis_valid",
                 "wind_to_deg", "wind_from_deg")
        if "domain_covered" in frames:
            names += ("domain_covered",)
        return frames[list(names)].copy(deep=True)

    def viewport_fields(self, context_id, rows, columns):
        """Select original grid cells in request order without copying the full window."""
        frames = self._load(context_id)["frames"]
        names = ["u10_speed", "hs", "wind_valid", "wave_valid", "analysis_valid", "wind_to_deg"]
        if "domain_covered" in frames:
            names.append("domain_covered")
        longitude_indices = np.concatenate([np.arange(start, stop) for start, stop in columns])
        return frames[names].isel(latitude=slice(*rows), longitude=longitude_indices)

    def map_evidence(self, context_id):
        values = self._load(context_id)["json"]
        return {"track": deepcopy(values["track.geojson"]), "objects": deepcopy(values["objects.geojson"])}
