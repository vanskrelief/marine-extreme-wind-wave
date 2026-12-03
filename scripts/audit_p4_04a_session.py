"""Measure real forecast reader reuse and core report generation in one session."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
import json

from src.member_c import forecast_session
from src.member_c.association_view import forecast_snapshot
from src.member_c.briefing import build_brief, export_files
from src.member_c.review_store import ReviewStore
from src.member_b.stage3_handoff_reader import digest


def main():
    rows = []
    with patch.object(forecast_session, 'st', SimpleNamespace(session_state={})), \
         patch.object(forecast_session, 'load_forecast', wraps=forecast_session.load_forecast) as factory, \
         TemporaryDirectory() as temporary:
        store = ReviewStore(Path(temporary)/'unused.db')
        for cycle, mode in [('2026110600', 'strict_operational'),
                            ('2026092706', 'retrospective_issued_as_of'),
                            ('2026092706', 'strict_operational')]:
            start = perf_counter()
            data = forecast_session.session_forecast()
            read_seconds = perf_counter()-start
            start = perf_counter()
            event = data.events(cycle)[0]['event_version_id']
            association = forecast_snapshot(data, event, mode)
            assert association['status'] == 'available'
            brief = build_brief(data, cycle, event, store, include_demo_impacts=False,
                                association=association)
            files = export_files(brief)
            rows.append({'cycle_id': cycle, 'mode': mode, 'reader_seconds': read_seconds,
                         'report_and_exports_seconds': perf_counter()-start,
                         'report_id': brief['brief_id'], 'file_count': len(files)})
        assert factory.call_count == 1
    root = forecast_session.ROOT
    code = ['src/member_c/forecast_reader.py', 'src/member_c/forecast_session.py',
            'src/member_c/briefing_page.py', 'src/member_c/forecast_page.py', __file__]
    report = {'status': 'passed', 'scope': 'same_process_session_reuse_not_browser_latency',
              'checked_at_utc': datetime.now(timezone.utc).isoformat(), 'forecast_run_id': data.run_id,
              'reader_initializations': factory.call_count, 'measurements': rows,
              'code_refs': [{'path': Path(p).resolve().relative_to(root).as_posix(),
                             'sha256': digest(Path(p).resolve())} for p in code]}
    out = root/'outputs/p4_04a_audit/session_read_performance.json'
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
