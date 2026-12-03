"""Check the ZIPs downloaded by the Step 5 browser run against the published values."""
import argparse
import csv
import json
from pathlib import Path
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.member_c.vis_reader import VisData


def read_zip(directory, name, table):
    with ZipFile(directory / name) as archive:
        assert archive.testzip() is None
        rows = list(csv.DictReader(archive.read(table).decode('utf-8-sig').splitlines()))
        return json.loads(archive.read('provenance.json')), rows


def verify_point(directory, sample, reader, cid):
    evidence, rows = read_zip(directory, sample['download'], 'point_series.csv')
    context = reader.context(cid)
    assert evidence['context'] == context
    selection = evidence['selection']
    grid = reader.select_point(cid, selection['click_coordinates']['longitude'], selection['click_coordinates']['latitude'])
    assert selection == grid
    assert sample['picked'].startswith(evidence['selection_time_utc'])
    assert evidence['units']['u10_speed'] == 'm/s' and evidence['units']['hs'] == 'm'
    point = reader.point(cid, selection['grid_latitude_index'], selection['grid_longitude_index'])
    for source, exported in zip(point['series'], rows, strict=True):
        assert exported['dataset_version'] == reader.run_id and exported['manifest_sha256'] == reader.manifest_sha256
        assert exported['valid_time_utc'] == source['valid_time_utc']
        assert int(exported['compound_state']) == source['compound_state']
        for value, valid in [('u10_speed', 'wind_valid'), ('hs', 'wave_valid'),
                             ('wind_threshold_ms', 'wind_threshold_valid'), ('hs_threshold_m', 'wave_threshold_valid')]:
            assert exported[value] == (str(source[value]) if source[valid] == 1 else '')
    peak = sample['peak']
    index = peak['index']
    assert peak['utc'] == rows[index]['valid_time_utc']
    assert index in point['statistics']['wave']['peak_frame_indices']
    assert f"Hs {float(rows[index]['hs']):.2f} m" in peak['reading']
    assert peak['marker'] == [float(rows[index]['longitude']), float(rows[index]['latitude'])]
    if sample.get('pointWindPeak'):
        wind = sample['pointWindPeak']
        source = rows[wind['index']]
        assert wind['index'] in point['statistics']['wind']['peak_frame_indices']
        assert wind['utc'] == source['valid_time_utc']
        assert wind['marker'] == [float(source['longitude']), float(source['latitude'])]
    return {'context': cid, 'frames': len(rows), 'wave_peak': rows[index]['hs'], 'peak_time_utc': peak['utc']}


def verify_process(directory, name, reader, cid, peak=None, wind_peak=None):
    evidence, rows = read_zip(directory, name, 'process_series.csv')
    assert evidence['context'] == reader.context(cid)
    event_id = evidence['event_id']
    if event_id is not None:
        expected = reader.event_process(cid, event_id)
        assert evidence['event_series_source'] == expected['source']
        for actual, source in zip(rows, expected['rows'], strict=True):
            assert actual['event_id'] == event_id
            assert all(actual[key] == ('' if value is None else str(value)) for key, value in source.items())
    for actual, source in zip(rows, reader.regional(cid), strict=True):
        assert actual['valid_time_utc'] == source['valid_time_utc']
        for name, field in [('region_wind_peak_ms', 'wind_peak'), ('region_wave_peak_m', 'wave_peak')]:
            value = source[field]['value']
            assert actual[name] == ('' if value is None else str(value))
    for variable, marker in [('wave', peak), ('wind', wind_peak)]:
        if not marker:
            continue
        scope = 'selected_event' if event_id else 'region'
        candidates = reader.summary(cid)['events' if event_id else 'domain']
        candidates = (candidates[event_id] if event_id else candidates)[variable+'_peak']['occurrences']
        assert any(row['frame_index'] == marker['index'] and row['valid_time_utc'] == marker['utc'] and
                   [row['longitude'], row['latitude']] == marker['marker'] for row in candidates)
    return len(rows)


def verify(receipt):
    report = json.loads(receipt.read_text(encoding='utf-8'))
    assert report['status'] == 'passed'
    folder = receipt.parent
    publications = {'live': 'member_B_expanded_forecasts', 'fixed': 'member_C_expanded_vis_preview_v1',
                    'history': 'member_B_vis_v1'}
    checked = {}
    for name, publication in publications.items():
        sample = report[name]
        evidence, _ = read_zip(folder, sample['download'], 'point_series.csv')
        context = evidence['context']
        version = context['dataset_version']
        assert len(version) == 64 and all(char in '0123456789abcdef' for char in version)
        path = ROOT / 'outputs' / publication / 'releases' / version / 'manifest.json'
        reader = VisData(path, context['manifest_sha256'])
        cid = context['context_id']
        checked[name] = verify_point(folder, sample, reader, cid)
        checked[name]['region_frames'] = verify_process(folder, sample['region'], reader, cid, sample.get('regionPeak'), sample.get('regionWindPeak'))
        if sample.get('event'):
            checked[name]['event_frames'] = verify_process(folder, sample['event'], reader, cid, sample['eventPeak'], sample.get('eventWindPeak'))
            if sample.get('areaPeak'):
                evidence, rows = read_zip(folder, sample['event'], 'process_series.csv')
                peak = sample['areaPeak']
                largest = max(float(row['area_km2']) for row in rows if row['area_km2'])
                row = rows[peak['frame_index']]
                assert largest == float(row['area_km2']) == peak['area_km2']
                assert row['valid_time_utc'] == peak['valid_time_utc'] and evidence['units']['area_km2'] == 'km2'
                checked[name]['event_maximum_area'] = peak
    return {'status': 'passed', 'downloads_checked': checked}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    print(json.dumps(verify(parser.parse_args().receipt), indent=2))
