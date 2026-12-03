"""同步本次前端改动与分享副本；已发布数值、原契约和后台结果不改写。"""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parents[1]
LIVE=ROOT/'deliverables/team_share_20261010/wind_wave_project'
SHARE=ROOT/'deliverables/team_share_20261012/wind_wave_project'
sys.path.insert(0,str(LIVE))
from src.member_c.forecast_reader import load_forecast
from src.member_b.stage3_handoff_reader import Handoff, digest

COPIES=['src/member_c/app.py','src/member_c/briefing_page.py','src/member_c/briefing.py',
        'src/member_c/report_presentation.py','scripts/smoke_share.py']
CHANGES=set(COPIES+['src/member_c/forecast_page.py','scripts/check_report_ui.py','README.md'])


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def facts(bundle, history_cases, history_events):
    summary=bundle.json('delivery_summary.json')
    catalog=bundle.entry('events/cycle_catalog.json')
    label=lambda value:value.replace('T',' ')[:16]+' UTC'
    report_cycle=next(r['cycle_id'] for r in reversed(catalog)
                      if bundle.entry(f'events/cycles/{r["cycle_id"]}/events.json'))
    return {'HISTORY_CASES':history_cases,'HISTORY_EVENTS':history_events,
            'FORECAST_CYCLES':len(catalog),'FIRST_INIT':label(summary['first_init_utc']),
            'LAST_INIT':label(summary['last_init_utc']),'LAST_VALID':label(summary['last_valid_time_utc']),
            'FORECAST_EVENTS':summary['event_version_count'],'FORECAST_FAMILIES':summary['family_count'],
            'REPORT_CYCLE':datetime.strptime(report_cycle,'%Y%m%d%H').strftime('%Y-%m-%d %H:%M UTC')}


def guide(values):
    text=(ROOT/'scripts/templates/current_share_readme.md').read_text(encoding='utf-8')
    for name,value in values.items():text=text.replace('@'+name+'@',str(value))
    return text


def manifest_update(folder,changed,new=()):
    path=folder/'share_manifest.json'
    backup=folder/'share_manifest_before_target_entry_removal_20261014.json'
    if not backup.exists():shutil.copy2(path,backup)
    old=json.loads(backup.read_text(encoding='utf-8'))
    for name,checksum in old['files'].items():
        if name not in changed and digest(folder/name)!=checksum:
            raise ValueError('unexpected change: '+name)
    for name in set(changed)|set(new):old['files'][name]=digest(folder/name)
    old.update({'revision':'target-entry-removed-20261014','previous_manifest':backup.name})
    write(path,old)
    print(str(folder),':',len(old['files']),'tracked files',flush=True)


data=load_forecast()
live_facts=facts(data._bundle,10,36)
text=guide(live_facts)
start=text.index('本压缩包是一份已验证的分享快照')
end=text.index('\n\n## 4.',start)
text=text[:start]+('本机已启用预报自动更新。后台每三小时检查下载，完成分析、校验后原子发布，'
                  '刷新页面可查看已接入的新预报。首次安装指南适用于独立复制的运行目录；'
                  '本机后台另使用开发根目录的 `.venv-wind` 环境。')+text[end:]
text=text.replace('确认顶部显示“项目分享快照”','确认顶部显示“自动更新预报”')
(LIVE/'README.md').write_text(text,encoding='utf-8')
note=LIVE/'TARGET_ENTRY_REMOVAL_20261014.md'
note.write_text('# 目标影响入口移除（2026-10-14）\n\n'
    '普通前端保留历史分析、预报事件、分析报告与导出三个入口。旧目标影响会话恢复到预报事件。\n\n'
    '中文报告预览、HTML 和 Markdown 默认不展示演示点及演示作业区；无事件提示改为前往预报事件。'
    '旧报告快照按模板 1.2.0 重新生成。原点区计算、已发布结果、JSON 及技术附件保留，'
    '内部仍可显式生成演示目标模型。预报页面移除演示目标用途标注。\n\n'
    '源码修改同步到原 20261012 分享副本；该分享的数据快照保持不变。\n',encoding='utf-8')
manifest_update(LIVE,CHANGES,[note.name])

for name in COPIES:shutil.copy2(LIVE/name,SHARE/name)
# 分享版的预报页面还包含可迁移快照说明，保留该适配，只同步用途标注。
page=SHARE/'src/member_c/forecast_page.py'
text=page.read_text(encoding='utf-8').replace("st.info(data.contract['display']['banner'])",
    "st.info(data.contract['display']['banner'].removesuffix(' · 演示目标与规则'))")
page.write_text(text,encoding='utf-8')
info_path=SHARE/'PACKAGE_INFO.json'
info=json.loads(info_path.read_text(encoding='utf-8'))
manifest=SHARE/f'outputs/member_B_stage3/automatic_forecasts/releases/{info["forecast_run_id"]}/manifest.json'
share_bundle=Handoff(manifest)
(SHARE/'README.md').write_text(guide(facts(share_bundle,info['history_case_count'],info['historical_event_count'])),encoding='utf-8')
info.update({'frontend_revision':'target-entry-removed-20261014',
             'ui_updated_utc':datetime.now(timezone.utc).isoformat(),
             'frontend_entries':['历史分析','预报事件','分析报告与导出']})
write(info_path,info)
manifest_update(SHARE,set(COPIES+['src/member_c/forecast_page.py','README.md','PACKAGE_INFO.json']))
