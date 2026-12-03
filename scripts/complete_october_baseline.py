"""单次补齐流程：等待下载结束，构建、核查并同步到当前分享项目。"""
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import shutil
import subprocess
from src.member_a.trial_download_climatology import sha256, save_json

OUTPUT = ROOT/'outputs/member_A_october_baseline_20261011'
STATUS = OUTPUT/'completion_status.json'
BASELINE_ID = 'era5clim-2001_2020-3h-0p5-calendar_month-m10-v1-r02'
RELATIVE_BASE = Path('data/processed/era5/climatology_2001_2020/baselines')/BASELINE_ID
SHARE = ROOT/'deliverables/team_share_20261010/wind_wave_project'


def status(stage, **extra):
    save_json(STATUS, {'stage': stage, 'updated_at_utc': datetime.now(timezone.utc).isoformat(), **extra})
    print(stage, flush=True)


def run(args, log_name):
    with (OUTPUT/log_name).open('a', encoding='utf-8') as stream:
        subprocess.run([sys.executable, '-u', *args], cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, check=True)


def wait_for_process(pid):
    # 等待已核实的本次下载进程，不终止或修改其他进程。
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(handle, 0xFFFFFFFF)
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def all_years_verified():
    for year in range(2001, 2021):
        report = ROOT/f'data/raw/era5/climatology_2001_2020/{year}/10/trial_verification.json'
        if not report.exists():
            return False
        value = json.loads(report.read_text(encoding='utf-8'))
        if value.get('status') != 'passed' or value.get('year') != year or value.get('month') != 10:
            return False
    return True


def copy_new(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if sha256(source) != sha256(destination):
            raise ValueError(f'目标文件已存在且内容不同，不覆盖：{destination}')
        return
    shutil.copy2(source, destination)
    assert sha256(source) == sha256(destination)


def sync_share(report):
    if not SHARE.is_dir():
        raise FileNotFoundError('当前分享项目不存在')
    manifest_path = SHARE/'share_manifest.json'
    previous = json.loads(manifest_path.read_text(encoding='utf-8'))
    for name, digest in previous['files'].items():
        assert sha256(SHARE/name) == digest, name
    backup = SHARE/'share_manifest_before_october_baseline_20261012.json'
    if not backup.exists():
        shutil.copy2(manifest_path, backup)
    copied = []
    for name in ('thresholds.nc', 'manifest.json'):
        relative = RELATIVE_BASE/name
        copy_new(ROOT/relative, SHARE/relative)
        copied.append(relative.as_posix())
    for relative in (Path('src/member_a/build_october_climatology_v2.py'),):
        copy_new(ROOT/relative, SHARE/relative)
        copied.append(relative.as_posix())
    doc = SHARE/'OCTOBER_BASELINE_20261011.md'
    doc.write_text(
        '# 10 月极端事件判定基准\n\n'
        '已补齐 2001—2020 年 ERA5 同日历月风浪基准。10 月每年 248 个三小时时次，'
        '每格点预期 4960 个样本；共同网格为 20—34°N、118—132°E、0.5°、29×29。\n\n'
        '风速在精确抽取风场分量后取模，风速与有效波高分别按有效历史样本计算 P95，'
        '同时保留 P99、样本数、缺测比例及有效年数；NaN 不补零，不借用其他月份。\n\n'
        f'发布目录为 `{RELATIVE_BASE.as_posix()}`，文件为 `thresholds.nc` 和 `manifest.json`。'
        '完整原始数据与逐年标准化样本留在原项目过程目录，未重复复制到分享项目；'
        '清单中原始文件路径用于溯源，不表示这些文件已随分享目录提供。\n\n'
        '独立核查覆盖原始与标准化数据、全部格点排序分位数、样本数与缺测信息，以及真实预报的有效时间月份选择。'
        '验证见 `OCTOBER_BASELINE_VALIDATION_20261011.json`。\n\n'
        '本阶段仅发布新基准。旧月度基准、旧四轮结果和前端分析契约保持不变；'
        '新预报事件、滚动目标影响和页面接入属于后续阶段，未因新增文件而自动完成。未重新打包 ZIP。\n', encoding='utf-8')
    validation = SHARE/'OCTOBER_BASELINE_VALIDATION_20261011.json'
    validation.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    copied += [doc.name, validation.name, backup.name]
    latest = previous.copy()
    latest['revision'] = 'october-baseline-20261011'
    latest['previous_manifest'] = backup.name
    latest['files'] = {name: sha256(SHARE/name) for name in sorted(set(previous['files'])|set(copied))}
    save_json(manifest_path, latest)
    with (OUTPUT/'share_integrity.log').open('a', encoding='utf-8') as stream:
        subprocess.run([sys.executable, 'scripts/check_share.py', '--runtime'], cwd=SHARE,
                       stdout=stream, stderr=subprocess.STDOUT, check=True)
    return len(latest['files'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wait-for-download-pid', type=int)
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    try:
        if args.wait_for_download_pid:
            status('waiting_for_download', download_pid=args.wait_for_download_pid)
            wait_for_process(args.wait_for_download_pid)
        if not all_years_verified():
            status('serial_download_recovery', progress_path=str(OUTPUT/'download_recovery_status.json'))
            run(['scripts/resume_october_download.py'], 'download_recovery.log')
        assert all_years_verified(), '20 年资料尚未全部核查通过'
        if not (ROOT/RELATIVE_BASE/'manifest.json').exists():
            status('building_baseline')
            run(['-m', 'src.member_a.build_october_climatology_v2'], 'build.log')
        status('verifying_baseline')
        run(['scripts/verify_october_baseline.py'], 'verification.log')
        report = json.loads((OUTPUT/'baseline_verification.json').read_text(encoding='utf-8'))
        assert report['status'] == 'passed'
        status('syncing_share')
        file_count = sync_share(report)
        status('complete', baseline_id=BASELINE_ID, thresholds_sha256=report['thresholds_sha256'],
               verification_path=str(OUTPUT/'baseline_verification.json'), share_files=file_count)
    except Exception as exc:
        status('failed', error_type=type(exc).__name__, error=str(exc)[:1500])
        raise


if __name__ == '__main__':
    main()
