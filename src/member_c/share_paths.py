from hashlib import sha256
from pathlib import Path
import json
ROOT=Path(__file__).resolve().parents[2]

def mapped_source_path(value):
    mapping_file=ROOT/'share_path_map.json'
    mappings=json.loads(mapping_file.read_text(encoding='utf-8')) if mapping_file.exists() else {}
    # 旧绝对路径经映射迁移；新开发成果可直接引用本项目内的文件。
    mapped = mappings.get(value)
    if mapped is None:
        key = 'sha256:' + sha256(str(value).encode('utf-8')).hexdigest()
        mapped = mappings.get(key, value)
    return (ROOT / mapped).resolve()


def resolve_source_path(value):
    path = mapped_source_path(value)
    if not path.is_relative_to(ROOT) or not path.is_file():
        raise ValueError('来源文件缺失或越界：'+str(value))
    return path
