"""Read-only check of zero-event and physical-only published acceptance cases."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.member_c.analysis_catalog import AVAILABLE, PHYSICAL_ONLY, resolve_window
from src.member_c.vis_export import build_point_export
from src.member_c.vis_map import point_diagnostic
from src.member_c.vis_reader import VisData
from io import BytesIO
from zipfile import ZipFile
import csv


def verify(no_p95_manifest):
    cases = [(VisData(), 'forecast-2026110200', AVAILABLE, (125, 27)),
             (VisData(no_p95_manifest), 'expanded-forecast-2026102906', PHYSICAL_ONLY, (152, 16))]
    evidence = {}
    for reader, cid, expected, coordinates in cases:
        window = resolve_window(reader, cid)
        assert window.status == expected and not window.events
        pick = reader.select_point(cid, *coordinates)
        point = point_diagnostic(reader.manifest_path, reader.manifest_sha256, cid,
                                 pick['grid_latitude_index'], pick['grid_longitude_index'])
        data = build_point_export(window.context, point, pick)
        with ZipFile(BytesIO(data)) as archive:
            rows = list(csv.DictReader(archive.read('point_series.csv').decode('utf-8-sig').splitlines()))
            provenance = json.loads(archive.read('provenance.json'))
        assert len(rows) == len(window.times) and provenance['context']['dataset_version'] == reader.run_id
        if expected == PHYSICAL_ONLY:
            assert all(row['compound_state'] == '0' and row['regional_event_ids'] == 'null'
                       and not row['wind_threshold_ms'] and not row['hs_threshold_m'] for row in rows)
            assert provenance['statistics']['compound_count'] is None
            assert any(row['u10_speed'] and row['hs'] for row in rows)
        else:
            assert all(row['regional_event_ids'] in ('[]', 'null') for row in rows)
            assert any(row['analysis_valid'] == '1' and row['regional_event_ids'] == '[]' for row in rows)
        evidence[cid] = {'status': window.status, 'frames': len(rows), 'event_count': 0,
                         'manifest_sha256': reader.manifest_sha256}
    return {'status': 'passed', 'cases': evidence}


if __name__ == '__main__':
    print(json.dumps(verify(sys.argv[1]), ensure_ascii=False, indent=2))
