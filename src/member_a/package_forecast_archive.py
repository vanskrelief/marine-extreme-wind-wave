"""归档验证通过后生成可交接的摘要与ZIP；不包含历史包和凭据。"""
from pathlib import Path
import json
import hashlib
import zipfile
SCRIPT_DIR=Path(__file__).resolve().parent
ROOT=next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p/'data').is_dir()), SCRIPT_DIR)
BASE=ROOT/'data/forecast/ecmwf_ifs'

def main():
    result=json.loads((BASE/'verification.json').read_text())
    assert result['status']=='passed' and result['complete_cycles']>=4
    text=['# 成员A真实预报归档结果','',f"已完整归档并回读验证{result['complete_cycles']}轮ECMWF IFS配套风浪预报。",'','|起报时间UTC|状态|时效数|字段消息数|共同有效格点|','|---|---|---|---|---|']
    for p in sorted(BASE.glob('*/manifest.json')):
        m=json.loads(p.read_text());text.append(f"|{m['init_time']}|{m['status']}|25|{len(m['files'])}|{m.get('joint_valid_min')}—{m.get('joint_valid_max')}|")
    text+=['','每轮0—72小时，每3小时一个时效，变量u10/v10/hs；所有时间为UTC。',
        '来源：https://www.ecmwf.int/en/forecasts/datasets/open-data',
        '当前9月预报仅用于接入与归档验收，不是7月巴威当时的预报。',
        '','## 同一有效时刻对照（27°N、125°E）','|起报UTC|有效时间UTC|时效h|风速m/s|有效波高m|','|---|---|---|---|---|']
    for e in result['same_valid_time_examples']:text.append(f"|{e['init_time']}|{e['valid_time']}|{e['lead_hours']}|{e['wind_ms']:.3f}|{e['hs_m']:.3f}|")
    text+=['','不同起报循环对同一有效时刻的预测各自保存，互不覆盖。这是后续Forecast evolution的数据基础，并未完成跨循环事件匹配。',
        '','## 检查与限制','全部300条消息重新解码、逐数组比较NetCDF、校验SHA256、确认init_time+lead_hours=valid_time。',
        '缺测保留NaN，共同有效掩膜不强制等于ERA5历史掩膜；complete代表约定字段和时效完整，不代表每一格有效或预报准确。',
        '本机验证通过，另一位成员/另一台电脑的独立验收仍待完成。Windows 定时任务状态与最新完整循环以预报归档使用说明.md及latest_complete.json为准。',
        '查看预报归档使用说明.md；离线验收命令：python -m src.member_a.archive_forecast --verify-only。']
    (ROOT/'outputs/预报归档验收说明.md').write_text('\n'.join(text),encoding='utf-8')
    files=[SCRIPT_DIR/'archive_forecast.py',SCRIPT_DIR/'schedule_forecast.py',
           ROOT/'scripts/install_member_a_forecast_task.ps1',ROOT/'requirements/legacy/requirements-forecast.lock.txt',
           ROOT/'docs/预报归档使用说明.md',ROOT/'outputs/预报归档验收说明.md']+sorted(p for p in BASE.rglob('*') if p.is_file() and p.suffix not in ['.part','.tmp'])
    out=ROOT/'deliverables/member_A_forecast_v1.zip'
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        hashes={}
        for p in files:
            name = p.name if p.parent in (SCRIPT_DIR, ROOT/'docs', ROOT/'requirements/legacy') else p.relative_to(ROOT).as_posix()
            z.write(p,'member_A_forecast_v1/'+name);hashes[name]=hashlib.sha256(p.read_bytes()).hexdigest()
        z.writestr('member_A_forecast_v1/package_manifest.json',json.dumps(hashes,indent=2))
    with zipfile.ZipFile(out) as z:
        assert z.testzip() is None
        for name,h in hashes.items():assert hashlib.sha256(z.read('member_A_forecast_v1/'+name)).hexdigest()==h
    print(str(out),out.stat().st_size,'bytes')

if __name__=='__main__':main()
