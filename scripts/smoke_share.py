"""解压迁移验证；界面测试只读，不创建人工审核库。"""
from pathlib import Path
import sys
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from streamlit.testing.v1 import AppTest
from src.member_c.forecast_reader import load_forecast
from src.member_c.review_store import ReviewStore

app=AppTest.from_file(str(ROOT/'src/member_c/app.py'),default_timeout=180)
app.session_state['analysis_section'] = '历史分析'
app.run()
assert not app.exception and not app.error
assert app.radio(key='analysis_section').options == ['风浪事件地图','全球事件目录','预报版本对比','历史案例列表']
# 已打开下线入口的会话在刷新后回到地图。
with patch('src.member_c.map_home.render') as map_view:
    for section in ('分析报告与导出', '目标影响', '预报事件'):
        stale = AppTest.from_file(str(ROOT/'src/member_c/app.py'), default_timeout=180)
        stale.session_state['analysis_section'] = section
        stale.run()
        assert not stale.exception and not stale.error
        assert stale.radio(key='analysis_section').value == '风浪事件地图'
    assert map_view.call_count == 3

# 直接运行原研究区页面，核对随包保存的预报与报告资料。
data = load_forecast()
event_cycle = next(row['cycle_id'] for row in reversed(data.cycles()) if data.events(row['cycle_id']))
event_id = data.events(event_cycle)[0]['event_version_id']
app = AppTest.from_string('from src.member_c.forecast_page import render\nrender()', default_timeout=180)
with patch('src.member_c.forecast_page.load_forecast', return_value=data):
    app.session_state['forecast_area'] = '原研究区'
    app.session_state['forecast_view'] = '预报更新对比'
    app.run()
    assert not app.exception and not app.error
    app.session_state['forecast_cycle'] = event_cycle
    app.session_state['forecast_selected_time'] = data.valid_times(event_cycle)[0]
    app.radio(key='forecast_view').set_value('单轮预报').run()
    app.button(key='forecast_report_' + event_id).click().run()
assert not app.exception and not app.error
assert {button.label for button in app.get('download_button')} >= {
    '下载中文报告（HTML）', '下载中文报告（Markdown）', '下载原始技术依据（JSON）', '下载报告与完整资料包（ZIP）'}
brief = app.session_state['brief_snapshot']
assert brief['cycle_id'] == event_cycle and brief['event_version_id'] == event_id
assert all(row['status'] == '未审核' for row in brief['human_review_snapshot'])
assert not app.code and not app.json

from src.member_c.briefing import CORE_TEMPLATE_VERSION, export_files, markdown

files = export_files(brief)
assert b'human_review_snapshot' in files['brief.json']
assert '审核' not in files['brief.html'].decode('utf-8')
for name in ('brief.html', 'brief.md'):
    text = files[name].decode('utf-8')
    assert all(label not in text for label in ('目标影响', '演示点', '演示作业区', '限制条件'))
assert '演示点影响' not in files['technical_appendix.md'].decode('utf-8')
assert brief['template_version'] == CORE_TEMPLATE_VERSION
assert '人工审核快照' in markdown(brief, include_review=True)
assert not ReviewStore().path.exists()
print('Navigation, stale session recovery, forecast comparison and selected event report exports passed.')
