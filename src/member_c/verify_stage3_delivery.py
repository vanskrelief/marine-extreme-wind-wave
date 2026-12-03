"""最终 C 交付只读复核：校验当前交付文件和冻结 B 包，不创建审核意见。"""
from pathlib import Path
import hashlib
import json
from src.member_c.forecast_reader import load_forecast

ROOT=Path(__file__).resolve().parents[2]
MANIFEST=ROOT/'outputs/member_C_stage3/step10/freeze_manifest.json'

def verify(root=ROOT, manifest=MANIFEST):
    root=Path(root).resolve()
    data=json.loads(Path(manifest).read_text(encoding='utf-8'))
    for name,expected in data['files'].items():
        path=(root/name).resolve()
        if not path.is_relative_to(root):raise ValueError('交付路径超出项目目录')
        if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:raise ValueError('交付文件变化：'+name)
    forecast=load_forecast()
    if forecast.run_id!=data['handoff_run_id']:raise ValueError('上游交付版本变化')
    return {'status':'passed','C_files_verified':len(data['files']),'B_bundle_files_verified':len(forecast._bundle.files),
            'handoff_run_id':forecast.run_id,'human_review_database':'excluded_mutable_user_records'}

if __name__=='__main__':print(json.dumps(verify(),ensure_ascii=False,indent=2))
