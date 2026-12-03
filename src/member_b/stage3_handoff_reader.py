"""B→C 只读入口，仅依赖 Python 标准库；不导入数值算法或项目源数据。"""
import hashlib
import json
from pathlib import Path, PurePosixPath

SCHEMA='member-b-stage3-handoff-v1.0.0'


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def canonical_id(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',', ':'),ensure_ascii=True).encode()).hexdigest()


def safe_path(root,name):
    if not isinstance(name,str) or '\\' in name or ':' in name:raise ValueError('invalid bundle path')
    parts=PurePosixPath(name)
    if parts.is_absolute() or '..' in parts.parts or not parts.parts:raise ValueError('path escapes bundle')
    root=Path(root).resolve();path=root.joinpath(*parts.parts)
    if not path.resolve().is_relative_to(root):raise ValueError('path escapes bundle')
    if any(p.is_symlink() for p in [path,*list(path.parents)[:len(parts.parts)-1]]):raise ValueError('symlink not allowed')
    return path


def read_json(path):
    def reject(value):raise ValueError('non-finite JSON: '+value)
    return json.loads(Path(path).read_text(encoding='utf-8'),parse_constant=reject)


class Handoff:
    """接受 latest.json 或 manifest.json。跨机器复制发布目录仍可读取。"""
    def __init__(self,entry):
        entry=Path(entry).resolve();record=read_json(entry)
        if entry.name=='latest.json':
            if record.get('status')!='complete':raise ValueError('incomplete pointer')
            manifest=safe_path(entry.parent,record['manifest_path'])
            if digest(manifest)!=record['manifest_sha256']:raise ValueError('manifest hash mismatch')
        else:manifest=entry
        self.root=manifest.parent;self.manifest=read_json(manifest)
        m=self.manifest
        if m.get('status')!='complete' or m.get('schema_version')!=SCHEMA or m.get('run_id')!=canonical_id(m['identity']):raise ValueError('invalid release identity')
        if entry.name=='latest.json' and record.get('run_id')!=m['run_id']:raise ValueError('mixed pointer identity')
        self.files=m['files']
        required={'index.json','provenance.json','delivery_summary.json','README.md','reader.py'}
        if not required.issubset(self.files):raise ValueError('missing required files')
        for name in self.files:self.path(name)
        actual={p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file()}
        if actual!=set(self.files)|{'manifest.json'}:raise ValueError('unlisted or missing bundle files')
        self.index=self.json('index.json')
        if self.index['run_id']!=m['run_id'] or self.index['schema_version']!=SCHEMA:raise ValueError('mixed index identity')
        for ref in self.index['entries'].values():
            if self.files.get(ref['path'])!=ref['sha256']:raise ValueError('index hash mismatch')
        for original,ref in self.index['source_map'].items():
            if self.files.get(ref['path'])!=ref['sha256']:raise ValueError('source map hash mismatch')
        for section,info in self.index['sections'].items():
            sm=self.json(info['manifest']['path'])
            if digest(self.path(info['manifest']['path']))!=info['manifest']['sha256']:raise ValueError('section manifest mismatch')
            for name,h in sm['files'].items():
                if self.files.get(info['root']+'/'+name)!=h:raise ValueError('mixed source section')

    def path(self,name):
        if name not in self.files:raise ValueError('file not listed in release')
        path=safe_path(self.root,name)
        if not path.is_file() or digest(path)!=self.files[name]:raise ValueError('file hash mismatch: '+name)
        return path

    def json(self,name):return read_json(self.path(name))

    def entry(self,key):return self.json(self.index['entries'][key]['path'])

    def resolve(self,ref,owner):
        """owner 是包内包含该引用的文件路径。原项目路径优先经 source_map 重定位。"""
        self.path(owner)
        name=ref['path'];mapped=self.index['source_map'].get(name)
        if mapped:
            if ref.get('sha256') and ref['sha256']!=mapped['sha256']:raise ValueError('source hash mismatch')
            return {'status':'bundled','path':str(self.path(mapped['path'])),'bundle_path':mapped['path']}
        relative=(PurePosixPath(owner).parent/PurePosixPath(name)).as_posix()
        if relative in self.files:
            if ref.get('sha256') and ref['sha256']!=self.files[relative]:raise ValueError('relative reference hash mismatch')
            return {'status':'bundled','path':str(self.path(relative)),'bundle_path':relative}
        safe_path(self.root,name)
        # 外部档案不静默打开，也不能当成已随包交付。
        return {'status':'external_archive_required','source_path':name,'sha256':ref.get('sha256')}

    def evidence(self,ref,owner):
        result=self.resolve(ref,owner)
        pointer=ref.get('field_or_json_pointer')
        if result['status']=='bundled' and isinstance(pointer,str) and pointer.startswith('/'):
            value=self.json(result['bundle_path'])
            for part in pointer[1:].split('/'):
                part=part.replace('~1','/').replace('~0','~')
                value=value[int(part)] if isinstance(value,list) else value[part]
            if ref.get('evidence_id') and value.get('evidence_id')!=ref['evidence_id']:raise ValueError('evidence identity mismatch')
            result['value']=value
        return result


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('entry');args=p.parse_args()
    bundle=Handoff(args.entry)
    print(json.dumps({'status':'passed','run_id':bundle.manifest['run_id'],'files':len(bundle.files),'entries':list(bundle.index['entries'])}))
