"""显式白名单打包成员A历史数据；不复制凭据、虚拟环境或无关文档。"""
from pathlib import Path
import shutil
import json
import hashlib
from datetime import datetime,timezone
SCRIPT_DIR=Path(__file__).resolve().parent
ROOT=next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p/'data').is_dir()), SCRIPT_DIR)
DEST=ROOT/'deliverables/member_A_history_v1'
def main():
    DEST.mkdir(parents=True,exist_ok=True)
    shutil.copy2(ROOT/'requirements/legacy/requirements-wind.lock.txt', DEST/'requirements-wind.lock.txt')
    files=[]
    for folder,pattern in [('data/raw/era5/bavi_2026','*.nc'),('data/processed/era5/bavi_2026','*'),('data/processed/track/bavi_2026','*')]:
        files.extend(str(p.relative_to(ROOT)) for p in (ROOT/folder).rglob(pattern) if p.is_file())
    files.extend(['data/raw/track/bavi_2026/JMA_T2609_provisional.pdf','data/raw/track/bavi_2026/JMA_T2609_extracted.txt'])
    for name in files:
        target=DEST/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(ROOT/name,target)
    for name in ['prepare_case.py','merge_era5.py','align_wind_wave.py']:
        shutil.copy2(SCRIPT_DIR/name, DEST/name)
    case=dict(case_id='bavi_2026_0708_0714',storm_id='202609',storm_name='BAVI',
        study_region={'north':32,'south':24,'west':120,'east':128},download_region={'north':34,'south':20,'west':118,'east':132},
        start_utc='2026-07-08T00:00:00Z',end_utc_inclusive='2026-07-14T21:00:00Z',time_step_hours=3,grid_degrees=.5,
        point={'latitude':27,'longitude':125,'purpose':'demonstration only'},
        cube='data/processed/era5/bavi_2026/case_cube.nc',track='data/processed/track/bavi_2026/track_jma_provisional.csv',
        dimensions=['valid_time','latitude','longitude'],latitude_order='descending',longitude_order='ascending',
        era5_status='ERA5T expver 0005',track_status='JMA provisional',wind_method='exact coordinate subset; no interpolation',
        cds_source='https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels',
        track_source='https://www.data.jma.go.jp/typhoon/data/T2609.pdf',forecast_included=False)
    (DEST/'case.json').write_text(json.dumps(case,ensure_ascii=False,indent=2),encoding='utf-8')
    requests=dict(provenance='Reconstructed from existing files and confirmed workflow; not an original CDS request receipt',
        download_time_utc=None,download_duration_seconds=None,product_type='reanalysis',year='2026',month='07',
        separate_day_groups=[['11'],['08','09','10','12','13','14']],times_utc=['00:00','03:00','06:00','09:00','12:00','15:00','18:00','21:00'],
        area_north_west_south_east=[34,118,20,132],wind_variables=['10m_u_component_of_wind','10m_v_component_of_wind'],wave_variables=['significant_height_of_combined_wind_waves_and_swell'],format='NetCDF')
    (DEST/'download_parameters.json').write_text(json.dumps(requests,ensure_ascii=False,indent=2),encoding='utf-8')
    docs={
    'README.md':'''# 成员A历史数据交付包 v1

本包包含巴威202609的七天历史风浪、官方速報路径、质量依据和离线复现入口。将整个目录交给B/D，保持内部相对路径。
当前范围仅为历史数据交付；预报四轮归档尚未完成，不代表A全部任务验收通过。

## 快速使用
B读取case.json指定的cube和track；NetCDF维度实际为valid_time/latitude/longitude，不是time/lat/lon。经纬度以坐标匹配，不能盲目按数组下标拼接。
所有日期为2026年，时间统一UTC；case.json的结束时间为最后一个样本时刻，非排他终点。

## 新电脑环境（PowerShell）
安装Python 3.12后，进入本目录：
```powershell
py -3.12 -m venv .venv
.\\.venv\\Scripts\\python.exe -m pip install -r requirements-wind.lock.txt
.\\.venv\\Scripts\\python.exe prepare_case.py
.\\.venv\\Scripts\\python.exe prepare_case.py --rebuild
```
默认检查冻结文件哈希和数据口径；--rebuild从原始四个nc文件在系统临时目录重新合并、对齐，逐数组比较标准包，不覆盖冻结文件。verification_result.json是本机验收记录，允许重新生成。
首次安装依赖需要联网；已有依赖后处理全程离线，无需CDS账号或密钥。锁定版本来自当前成功环境；尚未验证另一台电脑安装可用性。
路径直接使用已冻结的官方PDF提取表；本入口不重新提取PDF。表中保留source_page/source_line，可人工回查原表。原路径时间为JST，已减9小时转换UTC。

## 交接验收
D运行上述两条命令，核对verification_result.json中的9个点位，并人工抽查PDF路径行；记录电脑、Python版本、执行日期和结论。作者已完成自动验证，但不能代替独立成员签认。
主包manifest.json涵盖输入、标准数据、脚本和说明的SHA256；代码版本按内容哈希标识。修改冻结文件应发布新版本，不能直接更新哈希掩盖差异。
不包含虚拟环境、账号凭据、事件算法及页面。依赖安装耗时与原数据下载耗时未追溯，不补造。
''',
    'data_quality.md':'''# 数据质量与限制

历史风场：原0.25°，57×57；波浪：0.5°，29×29。两者56时次，7月8日00 UTC到14日21 UTC，间隔3小时，无重复和缺时次。
标准包：56×29×29；u10/v10/u10_speed为m/s，hs为m。风分量在波浪坐标精确抽点后计算风速，未插值、未空间平均；可能遗漏原细网格峰值。
共同有效格点每时次701个；波浪每时次140个无效格点，共7840个NaN。缺测保留，未填0。wave_valid不是独立海陆掩膜，不能把所有无效点都断言为陆地。
wind_valid/wave_valid/joint_valid均为0/1。分析联合风浪必须使用joint_valid。单变量值在另一变量缺测处可保留。
检查包括原始变量和单位、严格坐标匹配、合并前后数值相等、时间完整性、缺测、输出回读与原始哈希保持。具体证据见merge_report.json及alignment_report.json。
prepare_case.py新增从原始文件独立抽查3时次×3格点、风速公式、负波高、无穷值、路径覆盖、冻结文件完整性；--rebuild验证标准包可由原始缓存重建。实际耗时记于verification_result.json，不代表下载耗时。
路径129点，JMA速報值；56个数据时次均有原始对应记录，无需插值或外推。完整来源见source_metadata.json；不是最终最佳路径。
ERA5T（expver=0005）和速報路径后续均可能修订。原文件不变，新资料需新版本。
下载域包含研究区与缓冲区，未覆盖台风完整生命周期。事件触及域边界时不能把范围和跨度视作完整事件；本包不提供历史百分位、因果归因或作业风险。
原始下载时间/耗时未记录；download_parameters.json是根据实际文件和流程重建的参数说明，不冒充CDS原始请求回执。
''',
    'interface.md':'''# 数据接口

case_cube.nc：坐标valid_time（UTC无时区编码，读取时解释为UTC）、latitude（度北，递减）、longitude（度东，递增）。
u10/v10：东向/北向10米风分量；u10_speed：两分量模长；hs：风浪和涌浪合成有效波高；三种valid标志：0无效，1有效。NaN不代表0。
track_jma_provisional.csv：storm_id/name/time_jst/time_utc/latitude/longitude/central_pressure_hpa/jma_max_wind_ms/status/source_page/source_line；storm_id建议按字符串读。
track_at_era5_times.csv：56个精确对应时刻；valid_time_utc无Z但定义为UTC，time_utc包含明确偏移；请优先使用time_utc。路径强度单位m/s、气压hPa，不与ERA5格点风速直接等同。
标准读取示例：
```python
from pathlib import Path
import xarray as xr
import pandas as pd
p=Path('data/processed/era5/bavi_2026/case_cube.nc')
with p.open('rb') as f, xr.open_dataset(f,engine='h5netcdf') as source:
    cube=source.load()
track=pd.read_csv('data/processed/track/bavi_2026/track_jma_provisional.csv',dtype={'storm_id':str})
track['time_utc']=pd.to_datetime(track['time_utc'],utc=True)
```
事件规则不属于本包接口。新事件规则与旧分工书的AND/OR、≥/>和持续时间口径有调整，B/D应按已确认的新规则另行冻结测试，不修改历史数据去适配算法。
'''}
    for name,body in docs.items():(DEST/name).write_text(body,encoding='utf-8')
    entries=[]
    for p in sorted(DEST.rglob('*')):
        if p.is_file() and p.name not in ['manifest.json','verification_result.json']:
            entries.append(dict(path=p.relative_to(DEST).as_posix(),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()))
    manifest=dict(package_id='member_A_history_v1',built_utc=datetime.now(timezone.utc).isoformat(),
        integrity='SHA256, relative paths; manifest does not hash itself or mutable verification_result.json',
        code_version='script SHA256 entries',independent_acceptance='pending',
        lineage=[{'source_id':'CDS_ERA5T','raw_pattern':'data/raw/era5/bavi_2026/*/*.nc','output':case['cube'],'steps':['merge_era5.py','align_wind_wave.py'],'source_url':case['cds_source'],'acquired_utc':None},
                 {'source_id':'JMA_2609_PROVISIONAL','raw':'data/raw/track/bavi_2026/JMA_T2609_provisional.pdf','output':case['track'],'method':'PDF text rows; JST minus 9h; preserved source_page and source_line','source_url':case['track_source'],'acquisition_metadata':'data/processed/track/bavi_2026/source_metadata.json'}],files=entries)
    (DEST/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    print(DEST)
if __name__=='__main__':main()
