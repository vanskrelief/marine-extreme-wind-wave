"""记录本次授权的静态修改；动态预报结果由独立发布清单核验。"""
from pathlib import Path
import json
import shutil

from src.member_b.stage3_handoff_reader import digest

ROOT = Path(__file__).resolve().parents[1]
SHARE = ROOT/'deliverables/team_share_20261010/wind_wave_project'
path = SHARE/'share_manifest.json'
backup = SHARE/'share_manifest_before_automatic_update_20261012.json'
if not backup.exists():
    shutil.copy2(path, backup)
manifest = json.loads(backup.read_text(encoding='utf-8'))
changed = {
    'README.md', 'src/member_b/publish_recent_forecasts.py',
    'src/member_c/forecast_page.py', 'src/member_c/target_page.py',
    'src/member_c/briefing_page.py', 'scripts/check_share.py',
    'scripts/check_recent_forecasts.py', 'config/forecast_active_source.json',
    'RECENT_FORECASTS_VALIDATION_20261012.json'}
new = {
    'src/member_b/automatic_forecasts.py', 'config/forecast_auto_update_v1.json',
    'scripts/check_automatic_forecasts.py', 'AUTOMATIC_FORECAST_UPDATES_20261012.md',
    'AUTO_UPDATE_VALIDATION_20261012.json'}
for name, checksum in manifest['files'].items():
    if name not in changed and digest(SHARE/name) != checksum:
        raise ValueError('unexpected static change: '+name)
for name in changed | new:
    if name != 'config/forecast_active_source.json':
        manifest['files'][name] = digest(SHARE/name)
manifest['files'].pop('config/forecast_active_source.json', None)
for name in ('config/forecast_active_source.json', 'outputs/member_B_stage3/automatic_forecasts'):
    if name not in manifest['mutable_exclusions']:
        manifest['mutable_exclusions'].append(name)
manifest['revision'] = 'automatic-forecast-updates-20261012'
manifest['previous_manifest'] = backup.name
staged = path.with_name('.share_manifest.automatic.tmp')
staged.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
staged.replace(path)
print('Static manifest recorded:',len(manifest['files']),'files; automatic data verified separately.')
