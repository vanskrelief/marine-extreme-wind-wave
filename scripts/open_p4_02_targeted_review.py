"""Open the frozen targeted review page on localhost, without starting the main app."""
from __future__ import annotations

import argparse
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = '770a201f87d65b9e104f83e851ee1116ba8aa619360e31641b71f86ca944b398'
MANIFEST_SHA256 = '5f469f143f2622f1eb8242563f3f9eb2be678b834d94c87f871aba4f04aa9bb4'
RELEASES = ROOT/'outputs/member_D_p4_02/targeted_review/releases'


def url_for(port):
    return f'http://127.0.0.1:{port}/{RUN_ID}/review.html'


def existing_server_matches(port):
    try:
        with urlopen(f'http://127.0.0.1:{port}/{RUN_ID}/manifest.json', timeout=2) as response:
            return hashlib.sha256(response.read()).hexdigest() == MANIFEST_SHA256
    except (URLError, TimeoutError, OSError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8873)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535: parser.error('port must be between 1 and 65535')
    from src.member_d.targeted_review_v1 import verify_release
    manifest = RELEASES/RUN_ID/'manifest.json'
    if not manifest.is_file() or hashlib.sha256(manifest.read_bytes()).hexdigest() != MANIFEST_SHA256:
        raise ValueError('判读页版本缺失或已改变，请保留错误并联系项目维护者。')
    verify_release(manifest, root=ROOT)
    url = url_for(args.port)
    if existing_server_matches(args.port):
        print('打开已运行的判读页：'+url)
        webbrowser.open(url)
        return
    handler = partial(SimpleHTTPRequestHandler, directory=str(RELEASES))
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), handler)
    except OSError as exc:
        raise RuntimeError(f'端口 {args.port} 被其他程序占用，未停止或修改该程序。可用 --port 8875 另开。') from exc
    with server:
        print('定向判读页：'+url)
        print('请保留此窗口；结束判读后可关闭。意见请在页面明确保存并导出 JSON。')
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print('\n判读页服务已结束，原数据和人工意见未被修改。')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
