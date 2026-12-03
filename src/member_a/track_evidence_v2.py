"""P4-01 路径证据 v2：保留源定位、有限球面内插和独立业务 as-of。

只读本地材料；不修改历史 v1 精确时次产品，也不将业务公报与事后路径混合。
所有负结果仅描述本地已归档候选集；缺资料不是没有台风或没有关联。
"""

from __future__ import annotations

from bisect import bisect_left
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]
REGISTRY_VERSION = "member_a_track_evidence_v2.0"
INTERPOLATION_VERSION = "spherical_shortest_arc_slerp_v1"
DEFAULT_MAX_SOURCE_GAP_HOURS = 6.0
DEFAULT_MAX_BULLETIN_AGE_HOURS = 24.0
ALIGNMENT_MODES = ("bounded_interpolation", "source_times_only")
OPERATIONAL_MODES = ("strict_operational", "retrospective_issued_as_of")
OPERATIONAL_POINT_KINDS = {"forecast_center", "operational_analysis_fix", "operational_estimated_fix"}


def _time(value) -> datetime:
    """无偏移的项目时间按 UTC；同时接受 Timestamp / datetime64 的 ISO 字符串。"""
    if isinstance(value, datetime):
        result = value
    else:
        result = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def utc(value) -> str:
    return _time(value).isoformat().replace("+00:00", "Z")


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _ref(path: Path, root: Path, **extra) -> dict:
    return {"source_path": _relative(path, root), "source_sha256": _hash(path), **extra}


def _coordinate(latitude, longitude) -> tuple[float, float]:
    lat, lon = float(latitude), float(longitude)
    if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 360:
        raise ValueError("invalid geographical coordinate")
    return lat, (lon + 180) % 360 - 180


def jma_id_mapping(jma_number: str, year: int) -> dict:
    """仅建立来源中可核实的 JMA YYNN ↔ YYYYNN，不猜测 IBTrACS 标识。"""
    number = str(jma_number).strip().zfill(4)
    if not re.fullmatch(r"\d{4}", number) or int(number[:2]) != year % 100 or not 1 <= int(number[2:]) <= 99:
        raise ValueError(f"JMA number/year disagree: {number}/{year}")
    return {"agency": "JMA", "agency_storm_id": number, "jma_number": number,
            "storm_id": f"{year:04d}{number[2:]}", "mapping_method": "source_year_and_jma_YYNN",
            "ibtracs_sid": None, "ibtracs_status": "not_integrated"}


def _base_track(storm_id: str, kind: str, source: dict, mapping: dict, name: str = "") -> dict:
    return {"track_id": f"JMA:{storm_id}:{kind}:{source['source_sha256'][:12]}",
            "storm_id": storm_id, "agency": "JMA", "storm_name": name,
            "track_type": kind, "id_mapping": mapping, "source_refs": [source], "points": [],
            "issue_time_utc": None, "received_at_utc": None,
            "registry_version": REGISTRY_VERSION}


def _sort_validate(track: dict) -> None:
    track["points"].sort(key=lambda point: point["valid_time_utc"])
    times = [point["valid_time_utc"] for point in track["points"]]
    if len(times) != len(set(times)):
        raise ValueError(f"duplicate source times: {track['track_id']}")


def _annual_tracks(path: Path, root: Path) -> list[dict]:
    year = int(path.stem[-4:])
    source = _ref(path, root, encoding="cp932", product="JMA_final_annual_position_table",
                  source_url=f"https://www.data.jma.go.jp/typhoon/position_table/table{year}.csv")
    tracks: dict[str, dict] = {}
    # JMA 年度表按稳定列位置读取；表头是 CP932，不能依赖本机默认编码。
    with path.open("r", encoding="cp932", newline="") as stream:
        for row_number, row in enumerate(csv.reader(stream), 1):
            if not row or not row[0].strip().isdigit():
                continue
            if len(row) < 11:
                raise ValueError(f"{path.name}:{row_number}: fewer than 11 columns")
            row_year = int(row[0])
            if row_year != year:
                raise ValueError(f"{path.name}:{row_number}: unexpected source year")
            mapping = jma_id_mapping(row[4], row_year)
            storm_id = mapping["storm_id"]
            track = tracks.setdefault(storm_id, _base_track(storm_id, "best_track", source, mapping, row[5].strip()))
            lat, lon = _coordinate(row[7], row[8])
            point_ref = {**source, "source_row": row_number, "source_columns": list(row)}
            point_time = utc(datetime(row_year, int(row[1]), int(row[2]), int(row[3]), tzinfo=timezone.utc))
            track["points"].append({"point_id": f"{track['track_id']}:row:{row_number}",
                                    "valid_time_utc": point_time, "latitude": lat, "longitude": lon,
                                    "point_kind": "best_track_fix", "source_ref": point_ref,
                                    "jma_grade": row[6], "central_pressure_hpa_raw": row[9],
                                    "jma_max_wind_kt_raw": row[10]})
    for track in tracks.values():
        _sort_validate(track)
    return list(tracks.values())


def _provisional_tracks(path: Path, root: Path) -> list[dict]:
    source = _ref(path, root, encoding="utf-8-sig", product="JMA_provisional_PDF_extraction")
    metadata_path = path.parent / "source_metadata.json"
    if metadata_path.is_file():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
        source["source_url"] = metadata.get("source_url")
        source["upstream_source_sha256"] = metadata.get("source_sha256")
        source["metadata_ref"] = _ref(metadata_path, root)
    tracks: dict[str, dict] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for row_number, row in enumerate(csv.DictReader(stream), 2):
            storm_id = row["storm_id"]
            mapping = jma_id_mapping(storm_id[2:], int(storm_id[:4]))
            track = tracks.setdefault(storm_id, _base_track(storm_id, "provisional", source, mapping, row.get("name", "")))
            lat, lon = _coordinate(row["latitude"], row["longitude"])
            point_ref = {**source, "source_row": row_number, "source_page": row.get("source_page"),
                         "source_line": row.get("source_line"), "source_columns": dict(row)}
            track["points"].append({"point_id": f"{track['track_id']}:row:{row_number}",
                                    "valid_time_utc": utc(row.get("time_utc") or row["valid_time_utc"]),
                                    "latitude": lat, "longitude": lon, "point_kind": "provisional_fix",
                                    "source_ref": point_ref})
    for track in tracks.values():
        _sort_validate(track)
    return list(tracks.values())


def load_historical_tracks(root: Path = ROOT, start_utc=None, end_utc=None,
                           max_source_gap_hours: float = DEFAULT_MAX_SOURCE_GAP_HOURS) -> dict:
    """读年度表全部风暴；按窗口筛候选时保留整条源轨迹，不限 case 所属台风。"""
    root = Path(root)
    if max_source_gap_hours <= 0:
        raise ValueError("max_source_gap_hours must be positive")
    start = _time(start_utc) if start_utc is not None else None
    end = _time(end_utc) if end_utc is not None else None
    if start and end and start > end:
        raise ValueError("window start after end")
    annual_paths = sorted((root / "data/raw/track/jma").glob("table[0-9][0-9][0-9][0-9].csv"))
    provisional_path = root / "data/processed/track/bavi_2026/track_jma_provisional.csv"
    tracks, diagnostics, sources = [], [], []
    if not annual_paths:
        diagnostics.append({"status": "unknown", "reason": "no_local_annual_jma_sources"})
    for path, reader in [(p, _annual_tracks) for p in annual_paths] + [(provisional_path, _provisional_tracks)]:
        if not path.is_file():
            diagnostics.append({"status": "unknown", "reason": "source_file_missing", "source_path": _relative(path, root)})
            continue
        try:
            read_tracks = reader(path, root)
            sources.append(read_tracks[0]["source_refs"][0] if read_tracks else _ref(path, root))
            tracks.extend(read_tracks)
        except (ValueError, KeyError, UnicodeError, OSError) as exc:
            sources.append(_ref(path, root))
            diagnostics.append({"status": "unknown", "reason": "source_parse_failed", "source_path": _relative(path, root),
                                "source_sha256": _hash(path), "detail": str(exc)})
    gap = timedelta(hours=max_source_gap_hours)
    tracks = [track for track in tracks if track["points"] and
              (start is None or _time(track["points"][-1]["valid_time_utc"]) >= start - gap) and
              (end is None or _time(track["points"][0]["valid_time_utc"]) <= end + gap)]
    if start is not None:
        requested_years = range(start.year, (end or start).year + 1)
        available_years = {int(path.stem[-4:]) for path in annual_paths}
        for year in requested_years:
            if year not in available_years:
                diagnostics.append({"status": "unknown", "reason": "annual_candidate_universe_unavailable", "year": year,
                                    "note": "A provisional single-storm supplement does not establish all-storm coverage."})
    if not tracks:
        diagnostics.append({"status": "unknown", "reason": "no_local_candidate_tracks_in_window"})
    return {"registry_version": REGISTRY_VERSION, "tracks": sorted(tracks, key=lambda track: track["track_id"]),
            "source_refs": sources, "diagnostics": diagnostics,
            "start_utc": utc(start) if start else None, "end_utc": utc(end) if end else None,
            "coverage_scope": "all_storms_in_available_local_jma_sources", "candidate_universe_complete": False,
            "ibtracs_status": "not_integrated", "missing_track_association_status": "unknown"}


def _load_operational_folder(root: Path, folder: Path) -> dict:
    """业务公报独立读取并核对 XML hash；本地 archive 时间保留其原始含义。"""
    paths = [folder / "bulletins.json", folder / "track_points.json"]
    sources = [_ref(path, root) for path in paths if path.is_file()]
    diagnostics, tracks = [], []
    if not all(path.is_file() for path in paths):
        return {"registry_version": REGISTRY_VERSION, "tracks": [], "source_refs": sources,
                "diagnostics": [{"status": "unknown", "reason": "operational_registry_missing"}],
                "missing_track_association_status": "unknown"}
    bulletins, points = [json.loads(path.read_text(encoding="utf-8-sig")) for path in paths]
    for bulletin_row, bulletin in enumerate(bulletins, 1):
        bulletin_id = bulletin["bulletin_id"]
        source = {"source_path": bulletin["source_path"], "source_sha256": bulletin["source_sha256"],
                  "source_url": bulletin.get("source_url"), "bulletin_registry_ref": {**sources[0], "source_row": bulletin_row}}
        raw = root / source["source_path"]
        if not raw.is_file() or _hash(raw) != source["source_sha256"]:
            diagnostics.append({"status": "unknown", "reason": "operational_source_missing_or_hash_mismatch",
                                "bulletin_id": bulletin_id, "source_ref": source})
            continue
        if bulletin.get("source_kind") != "contemporaneously_issued_operational_bulletin":
            diagnostics.append({"status": "unknown", "reason": "not_operational_bulletin", "bulletin_id": bulletin_id})
            continue
        storm_id = str(bulletin["storm_id"])
        mapping = jma_id_mapping(storm_id[2:], int(storm_id[:4]))
        track = _base_track(storm_id, "operational_bulletin", source, mapping, bulletin.get("storm_name", ""))
        track.update({"track_id": f"JMA:{storm_id}:operational:{bulletin_id}", "bulletin_id": bulletin_id,
                      "issue_time_utc": utc(bulletin["issue_time_utc"]),
                      "received_at_utc": utc(bulletin["received_at_utc"]) if bulletin.get("received_at_utc") else None,
                      "archived_at_utc": utc(bulletin["archived_at_utc"]) if bulletin.get("archived_at_utc") else None,
                      "reception_evidence": "explicit_received_at" if bulletin.get("received_at_utc") else "archive_timestamp_only",
                      "base_time_utc": utc(bulletin["base_time_utc"]), "matched_forecast_cycle": bulletin.get("matched_forecast_cycle"),
                      "source_kind": bulletin["source_kind"], "bulletin_raw": dict(bulletin)})
        invalid = False
        for row_number, point in enumerate(points, 1):
            if point.get("bulletin_id") != bulletin_id:
                continue
            if (point.get("point_kind") not in OPERATIONAL_POINT_KINDS or
                    point.get("source_sha256") != source["source_sha256"] or
                    point.get("source_path") != source["source_path"] or
                    str(point.get("storm_id")) != storm_id or
                    utc(point["issue_time_utc"]) != track["issue_time_utc"]):
                diagnostics.append({"status": "unknown", "reason": "operational_point_provenance_invalid",
                                    "bulletin_id": bulletin_id, "source_row": row_number})
                invalid = True
                continue
            lat, lon = _coordinate(point["latitude_deg_n"], point["longitude_deg_e"])
            point_ref = {**source, "points_registry_ref": {**sources[1], "source_row": row_number}, "source_row": row_number}
            track["points"].append({"point_id": f"{track['track_id']}:row:{row_number}",
                                    "valid_time_utc": utc(point["valid_time_utc"]), "latitude": lat, "longitude": lon,
                                    "point_kind": point["point_kind"], "source_ref": point_ref,
                                    "lead_hours_from_base": point.get("lead_hours_from_base")})
        if not invalid and track["points"]:
            _sort_validate(track)
            tracks.append(track)
    return {"registry_version": REGISTRY_VERSION, "tracks": tracks, "source_refs": sources,
            "diagnostics": diagnostics, "coverage_scope": "locally_archived_operational_bulletins_only",
            "candidate_universe_complete": False, "missing_track_association_status": "unknown"}


def load_operational_tracks(root: Path = ROOT) -> dict:
    """扫描稳定目录全部风暴归档，新增公报不会被旧固定 storm id 隐藏。"""
    root = Path(root)
    base = root / "outputs/member_A_stage3/operational_track"
    folders = sorted({path.parent for filename in ("bulletins.json", "track_points.json")
                      for path in base.glob(f"*/{filename}")})
    result = {"registry_version": REGISTRY_VERSION, "tracks": [], "source_refs": [], "diagnostics": [],
              "coverage_scope": "locally_archived_operational_bulletins_only", "candidate_universe_complete": False,
              "missing_track_association_status": "unknown"}
    for folder in folders:
        try:
            registry = _load_operational_folder(root, folder)
            for key in ("tracks", "source_refs", "diagnostics"):
                result[key].extend(registry[key])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            result["source_refs"].extend(_ref(path, root) for path in (folder / "bulletins.json", folder / "track_points.json")
                                         if path.is_file())
            result["diagnostics"].append({"status": "unknown", "reason": "operational_registry_parse_failed",
                                           "source_path": _relative(folder, root), "detail": str(exc)})
    if not folders:
        result["diagnostics"].append({"status": "unknown", "reason": "operational_registry_missing"})
    return result


def select_operational_tracks(tracks: list[dict], as_of_utc, mode: str = "strict_operational",
                              max_bulletin_age_hours: float = DEFAULT_MAX_BULLETIN_AGE_HOURS) -> dict:
    """每风暴选 cutoff 前最近的合格公报；不以 base time 代替 issue time。"""
    if mode not in OPERATIONAL_MODES:
        raise ValueError(f"unsupported operational mode: {mode}")
    if max_bulletin_age_hours <= 0:
        raise ValueError("max_bulletin_age_hours must be positive")
    cutoff = _time(as_of_utc)
    eligible, excluded = [], []
    for track in tracks:
        reasons = []
        issue = _time(track["issue_time_utc"]) if track.get("issue_time_utc") else None
        if track.get("track_type") != "operational_bulletin":
            reasons.append("best_track_or_non_operational_source_forbidden")
        if issue is None:
            reasons.append("issue_time_unknown")
        elif issue > cutoff:
            reasons.append("issue_after_as_of")
        elif (cutoff - issue).total_seconds() / 3600 > max_bulletin_age_hours:
            reasons.append("bulletin_older_than_max_age")
        # received_at 与 archived_at 各保留含义。归档不晚于 cutoff 才能证明当时已持有。
        received = _time(track["received_at_utc"]) if track.get("received_at_utc") else None
        archived = _time(track["archived_at_utc"]) if track.get("archived_at_utc") else None
        if received and issue and received < issue:
            reasons.append("received_before_issue_invalid")
        if archived and issue and archived < issue:
            reasons.append("archive_before_issue_invalid")
        local_evidence = received or archived
        locally_held = True if local_evidence and local_evidence <= cutoff else (False if received else None)
        if mode == "strict_operational" and locally_held is not True:
            reasons.append("local_reception_after_as_of" if local_evidence else "local_reception_time_unknown")
        if any(point.get("point_kind") not in OPERATIONAL_POINT_KINDS for point in track.get("points", [])):
            reasons.append("best_track_or_unknown_point_kind_forbidden")
        if not track.get("points"):
            reasons.append("no_source_points")
        if reasons:
            excluded.append({"track_id": track.get("track_id"), "storm_id": track.get("storm_id"),
                             "reasons": reasons, "issue_time_utc": track.get("issue_time_utc"),
                             "received_at_utc": track.get("received_at_utc"), "archived_at_utc": track.get("archived_at_utc"),
                             "source_refs": track.get("source_refs", [])})
        else:
            eligible.append({**track, "as_of_utc": utc(cutoff), "evidence_mode": mode,
                             "locally_held_at_as_of": locally_held,
                             "availability_basis": "explicit_received_at" if received else
                             ("archived_at_proves_held_by_archive_time_only" if archived else "local_reception_time_unknown"),
                             "availability_label": "documented_locally_held_by_as_of" if locally_held else
                             "retrospective_issued_as_of_not_locally_held"})
    newest: dict[str, dict] = {}
    for track in sorted(eligible, key=lambda item: (item["issue_time_utc"], item["track_id"])):
        previous = newest.get(track["storm_id"])
        if previous:
            excluded.append({"track_id": previous["track_id"], "storm_id": previous["storm_id"],
                             "reasons": ["superseded_by_newer_eligible_bulletin"], "source_refs": previous["source_refs"]})
        newest[track["storm_id"]] = track
    selected = sorted(newest.values(), key=lambda item: item["track_id"])
    return {"tracks": selected, "excluded": excluded, "as_of_utc": utc(cutoff), "mode": mode,
            "max_bulletin_age_hours": max_bulletin_age_hours, "association_status_if_empty": "unknown",
            "diagnostics": [] if selected else [{"status": "unknown", "reason": "no_eligible_operational_track_as_of"}],
            "registry_version": REGISTRY_VERSION}


def spherical_interpolate(lat1: float, lon1: float, lat2: float, lon2: float, fraction: float) -> tuple[float, float]:
    """单位球面最短弧 slerp，跨日界线正确；对跖点弧不唯一时拒绝。"""
    if not 0 <= fraction <= 1:
        raise ValueError("interpolation fraction outside endpoints")
    lat1, lon1 = _coordinate(lat1, lon1)
    lat2, lon2 = _coordinate(lat2, lon2)

    def vector(lat, lon):
        phi, lam = math.radians(lat), math.radians(lon)
        return math.cos(phi) * math.cos(lam), math.cos(phi) * math.sin(lam), math.sin(phi)

    left, right = vector(lat1, lon1), vector(lat2, lon2)
    dot = max(-1.0, min(1.0, sum(a * b for a, b in zip(left, right))))
    angle = math.acos(dot)
    if math.pi - angle < 1e-8:
        raise ValueError("antipodal_source_points_ambiguous_shortest_arc")
    if angle < 1e-10:
        return lat1, lon1
    a = math.sin((1 - fraction) * angle) / math.sin(angle)
    b = math.sin(fraction * angle) / math.sin(angle)
    x, y, z = [a * u + b * v for u, v in zip(left, right)]
    norm = math.sqrt(x * x + y * y + z * z)
    return math.degrees(math.asin(max(-1.0, min(1.0, z / norm)))), (math.degrees(math.atan2(y, x)) + 180) % 360 - 180


def align_track(track: dict, target_times, mode: str = "bounded_interpolation",
                max_source_gap_hours: float = DEFAULT_MAX_SOURCE_GAP_HOURS) -> dict:
    """每个目标时次显式 exact / interpolated / missing，绝不外推或跨过长缺口。"""
    if mode not in ALIGNMENT_MODES:
        raise ValueError(f"unsupported alignment mode: {mode}")
    if max_source_gap_hours <= 0:
        raise ValueError("max_source_gap_hours must be positive")
    points = sorted(track.get("points", []), key=lambda point: _time(point["valid_time_utc"]))
    times = [_time(point["valid_time_utc"]) for point in points]
    if len(times) != len(set(times)):
        raise ValueError("duplicate source times cannot be aligned")
    alignment = []
    for target in target_times:
        when = _time(target)
        index = bisect_left(times, when)
        row = {"valid_time_utc": utc(when), "status": "missing", "latitude": None, "longitude": None,
               "point": None, "source_point_refs": [], "interpolation_fraction": None, "source_gap_hours": None,
               "method": mode, "method_version": INTERPOLATION_VERSION, "missing_reason": None}
        endpoints = []
        if index < len(times) and times[index] == when:
            endpoints = [points[index]]
            row.update(status="exact", latitude=points[index]["latitude"], longitude=points[index]["longitude"],
                       source_gap_hours=0.0)
        elif not points:
            row["missing_reason"] = "no_source_points"
        elif index == 0 or index == len(points):
            row["missing_reason"] = "outside_source_range_no_extrapolation"
        else:
            endpoints = [points[index - 1], points[index]]
            gap = (times[index] - times[index - 1]).total_seconds() / 3600
            row["source_gap_hours"] = gap
            if mode == "source_times_only":
                row["missing_reason"] = "no_exact_source_time"
            elif gap > max_source_gap_hours:
                row["missing_reason"] = "source_gap_exceeds_maximum"
            else:
                fraction = (when - times[index - 1]).total_seconds() / (times[index] - times[index - 1]).total_seconds()
                try:
                    lat, lon = spherical_interpolate(endpoints[0]["latitude"], endpoints[0]["longitude"],
                                                     endpoints[1]["latitude"], endpoints[1]["longitude"], fraction)
                    row.update(status="interpolated", latitude=lat, longitude=lon, interpolation_fraction=fraction)
                except ValueError as exc:
                    row["missing_reason"] = str(exc)
        row["source_point_refs"] = [{"point_id": point["point_id"], "valid_time_utc": point["valid_time_utc"],
                                      **point.get("source_ref", {})} for point in endpoints]
        if row["status"] != "missing":
            row["point"] = {"latitude_deg_n": row["latitude"], "longitude_deg_e": row["longitude"],
                            "point_kind": endpoints[0].get("point_kind", "source_fix") if row["status"] == "exact" else "interpolated",
                            "source_point_refs": row["source_point_refs"], "interpolation_version": INTERPOLATION_VERSION}
        alignment.append(row)
    return {**track, "alignment": alignment, "alignment_mode": mode,
            "max_source_gap_hours": max_source_gap_hours, "interpolation_version": INTERPOLATION_VERSION,
            "alignment_counts": {status: sum(row["status"] == status for row in alignment)
                                 for status in ("exact", "interpolated", "missing")}}
