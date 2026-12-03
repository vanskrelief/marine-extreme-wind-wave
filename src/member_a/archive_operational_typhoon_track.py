"""Archive JMA operational typhoon bulletins mirrored by NII, then normalize tracks."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parents[2]
BASE = "https://agora.ex.nii.ac.jp"
CYCLES = ("2026092606", "2026092612", "2026092618", "2026092700")
RAW = ROOT / "data/raw/track/jma_operational/202626"
OUT = ROOT / "outputs/member_A_stage3/operational_track/202626"


def utc(value: str) -> str:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def node(parent: ET.Element, tag: str) -> ET.Element | None:
    return parent.find(f".//{{*}}{tag}")


def value(parent: ET.Element, tag: str) -> str | None:
    found = node(parent, tag)
    return found.text.strip() if found is not None and found.text else None


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_bulletins(session: requests.Session, dates=("20260926", "20260927")) -> dict[str, str]:
    found: dict[str, str] = {}
    for date in dates:
        url = f"{BASE}/cgi-bin/cps/report_day.pl?date={date}"
        response = session.get(url, timeout=45)
        response.raise_for_status()
        page = BeautifulSoup(response.content, "html.parser")
        for row in page.find_all("tr"):
            if "台風解析・予報情報（５日予報）" not in row.get_text(" ", strip=True):
                continue
            link = row.find("a", href=lambda href: href and "report_each.pl?id=" in href)
            if link is not None:
                found[urljoin(BASE, link["href"])] = url
    return found


def parse_position(info: ET.Element, forecast: bool) -> tuple[float, float] | None:
    parent = node(info, "ProbabilityCircle" if forecast else "CenterPart")
    if parent is None:
        return None
    for point in parent.findall(".//{*}BasePoint") + parent.findall(".//{*}Coordinate"):
        if point.get("type") == "中心位置（度）" and point.text:
            raw = point.text.strip().rstrip("/")
            import re
            match = re.fullmatch(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", raw)
            if match:
                return float(match.group(1)), float(match.group(2))
    return None


def archive(storm, cycles, *, raw, out):
    raw.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    registry = out / 'bulletins.json'
    point_index = out / 'track_points.json'
    if registry.is_file() and point_index.is_file():
        records = json.loads(registry.read_text(encoding='utf-8'))
        if ({row['matched_forecast_cycle'] for row in records} == set(cycles)
                and all(row['storm_id'] == storm and digest((ROOT / row['source_path']).read_bytes()) == row['source_sha256']
                        for row in records)):
            print(f'Verified existing operational registry: {out}')
            return
        raise ValueError(f'Operational registry differs from the requested archive: {out}')
    if registry.is_file() or point_index.is_file():
        raise ValueError(f'Operational registry is incomplete: {out}')
    session = requests.Session()
    session.headers["User-Agent"] = "MemberA-stage3-track-provenance/1.0 (research archive)"
    wanted = {datetime.strptime(c, "%Y%m%d%H").replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"): c for c in cycles}
    bulletins = []
    points = []
    for detail_url, list_url in find_bulletins(session, sorted({cycle[:8] for cycle in cycles})).items():
        bulletin_id = detail_url.split("id=", 1)[1]
        xml_url = f"{BASE}/cgi-bin/cps/report_xml.pl?id={bulletin_id}"
        response = session.get(xml_url, timeout=45)
        response.raise_for_status()
        pre = BeautifulSoup(response.content, "html.parser").find("pre")
        if pre is None:
            continue
        xml_bytes = pre.get_text().encode("utf-8")
        root = ET.fromstring(xml_bytes)
        base_time = value(root, "TargetDateTime")
        if not base_time or utc(base_time) not in wanted:
            continue
        cycle = wanted[utc(base_time)]
        name_part = node(root, "TyphoonNamePart")
        if name_part is None or value(name_part, "Number") != storm[2:]:
            continue
        issue = value(root, "ReportDateTime")
        assert issue
        event_id = value(root, "EventID")
        serial = value(root, "Serial")
        path = raw / f"{bulletin_id}.xml"
        if path.exists() and path.read_bytes() != xml_bytes:
            raise RuntimeError(f"Source changed: {path}")
        path.write_bytes(xml_bytes)
        record = {
            "storm_id": storm, "storm_name": value(name_part, "Name"),
            "agency": "JMA", "mirror": "NII JMA XML database",
            "bulletin_id": bulletin_id, "event_id": event_id, "information_serial": serial,
            "issue_time_utc": utc(issue), "base_time_utc": utc(base_time),
            "matched_forecast_cycle": cycle,
            "source_url": xml_url, "detail_url": detail_url, "daily_index_url": list_url,
            "source_path": path.relative_to(ROOT).as_posix(), "source_sha256": digest(xml_bytes),
            "delivery_page_sha256": digest(response.content),
            "archived_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "source_kind": "contemporaneously_issued_operational_bulletin",
        }
        for info in root.findall(".//{*}MeteorologicalInfo"):
            time_el = info.find("{*}DateTime")
            if time_el is None or not time_el.text:
                continue
            time_type = time_el.get("type", "")
            forecast = "予報" in time_type
            position = parse_position(info, forecast)
            if position is None:
                continue
            valid = utc(time_el.text)
            points.append({
                "storm_id": storm, "agency": "JMA", "bulletin_id": bulletin_id,
                "information_serial": serial, "issue_time_utc": utc(issue),
                "base_time_utc": utc(base_time), "valid_time_utc": valid,
                "lead_hours_from_base": round((datetime.fromisoformat(valid.replace("Z", "+00:00")) - datetime.fromisoformat(utc(base_time).replace("Z", "+00:00"))).total_seconds() / 3600),
                "point_kind": "forecast_center" if forecast else ("operational_estimated_fix" if "推定" in time_type else "operational_analysis_fix"),
                "latitude_deg_n": position[0], "longitude_deg_e": position[1],
                "source_path": record["source_path"], "source_sha256": record["source_sha256"],
            })
        bulletins.append(record)
    bulletins.sort(key=lambda x: x["base_time_utc"])
    points.sort(key=lambda x: (x["base_time_utc"], x["valid_time_utc"]))
    assert [b["matched_forecast_cycle"] for b in bulletins] == sorted(cycles), bulletins
    assert all(any(p["bulletin_id"] == b["bulletin_id"] and p["point_kind"] == "operational_analysis_fix" for p in points) for b in bulletins)
    assert all(any(p["bulletin_id"] == b["bulletin_id"] and p["point_kind"] == "forecast_center" for p in points) for b in bulletins)
    (out / "bulletins.json").write_text(json.dumps(bulletins, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "track_points.json").write_text(json.dumps(points, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"bulletins": len(bulletins), "points": len(points), "issue_times": [b["issue_time_utc"] for b in bulletins]}, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--storm', default='202626')
    parser.add_argument('--cycles', nargs='+', default=CYCLES)
    args = parser.parse_args()
    if len(args.storm) != 6 or not args.storm.isascii() or not args.storm.isdigit():
        parser.error('--storm must be a six-digit JMA storm ID')
    raw = RAW.parent / args.storm
    out = OUT.parent / args.storm
    archive(args.storm, args.cycles, raw=raw, out=out)
    if args.storm != '202626':
        return
    # This page is reanalyzed and mutable. It is archived only for later comparison.
    reference_url = f"{BASE}/digital-typhoon/summary/wnp/l/202626.html.en"
    reference = requests.get(reference_url, timeout=30)
    reference.raise_for_status()
    reference_path = RAW / "retrospective_track_page_20260929.html"
    if reference_path.exists() and reference_path.read_bytes() != reference.content:
        raise RuntimeError(f"Retrospective page changed; preserve old snapshot: {reference_path}")
    reference_path.write_bytes(reference.content)
    (OUT / "retrospective_reference.json").write_text(json.dumps({
        "storm_id": "202626", "source_url": reference_url,
        "source_path": reference_path.relative_to(ROOT).as_posix(),
        "source_sha256": digest(reference.content),
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "classification": "retrospective_reanalyzed_track_snapshot",
        "use_for_operational_as_of": False,
        "note": "The page labels its positions Best Track and lists a correction date. It does not supply original bulletin issue times for each fix; current-season values may change.",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
