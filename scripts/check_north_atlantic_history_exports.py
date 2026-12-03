"""Validate the published Sandy replay and locally generated point exports."""
from pathlib import Path
import sys
import csv
import json
from io import BytesIO, StringIO
from zipfile import ZipFile
import gc
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import north_atlantic_domain as d
from src.member_b.vis_publish import read, write
from src.member_c.vis_reader import VisData
from src.member_c.vis_map import point_diagnostic
from src.member_c.vis_export import build_point_export


def check():
    audit = ROOT / 'outputs/north_atlantic'
    history = read(audit / 'history.json')
    forecast = read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json')['cycles']['2026102906']
    report = {'status':'passed', 'export_verification_mode':'direct local application function; browser export outcome recorded separately', 'windows':[]}
    with xr.open_dataset(d.BASELINE / 'thresholds.nc', engine='h5netcdf') as opened:
        base = opened.load()
    for label, ref, cid, latitude, longitude, count in (
        ('forecast', forecast, 'expanded-forecast-2026102906', 33.5,339.5,25),
        ('history', history, history['context_id'],25.,285.,112),
    ):
        path = ROOT / ref['manifest_path']
        reader = VisData(path, expected_manifest_sha256=ref['manifest_sha256'])
        ctx = reader.context(cid)
        assert ctx['grid']['covered_grid_cells'] == 149640
        assert ctx['spatial_domain']['coverage']['shape'] == 'northern_global_southern_partial'
        selection = reader.select_point(cid, longitude, latitude)
        assert selection['status'] == 'selected'
        y,x = (selection[k] for k in ('grid_latitude_index','grid_longitude_index'))
        point = point_diagnostic(ref['manifest_path'],ref['manifest_sha256'],cid,y,x)
        package = build_point_export(ctx,point,selection)
        (audit/f'{label}_point_export_local.zip').write_bytes(package)
        with ZipFile(BytesIO(package)) as archive:
            rows = list(csv.DictReader(StringIO(archive.read('point_series.csv').decode('utf-8-sig'))))
            provenance = json.loads(archive.read('provenance.json'))
        assert len(rows) == count
        assert provenance['context']['dataset_version'] == ref['run_id']
        for row in rows:
            assert float(row['latitude']) == latitude and float(row['longitude']) == longitude
            month = int(row['valid_time_utc'][5:7])
            for field in ('wind_threshold_ms','hs_threshold_m'):
                expected = float(base[field].sel(month=month,latitude=latitude,longitude=longitude))
                assert float(row[field]) == expected
        evidence = {'mode':label,'manifest_path':ref['manifest_path'],'manifest_sha256':ref['manifest_sha256'],
                    'frame_count':len(rows),'point':[latitude,longitude], 'all_row_coordinates_and_UTC_month_thresholds_exact':True}
        if label == 'history':
            manifest = read(path)
            folder = path.parent / manifest['contexts'][cid]['path']
            validation = read(folder/'validation.json')
            assert validation['status'] == 'passed'
            evidence.update(event_count=len(reader.events(cid)),track_supported_event_count=len(validation['supported_events']),
                            scope='2012 in reference period; retrospective functional replay; Sandy/Rafael/Tony source candidates')
            assert reader.select_point(cid,-75,25)['sample_coordinates']['longitude'] == 285
            assert reader.select_point(cid,-30,-.5)['status'] == 'out_of_domain'
            assert reader.select_point(cid,359.9,15)['sample_coordinates']['longitude'] == 0
        report['windows'].append(evidence)
        del reader, point
        gc.collect()
        print(label + ' local point export and source-bound reader passed',flush=True)
    write(audit/'history_export_validation.json',report)
    return report


if __name__ == '__main__':
    check()
