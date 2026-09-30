#!/usr/bin/env python3
"""Serve one watercolor project and its paired annotations to a local preview editor."""
import argparse
import hashlib
import json
import math
import mimetypes
import os
from pathlib import Path
import secrets
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def revision(data):
    return hashlib.sha256(data).hexdigest()


def validate(cfg, canvas):
    if not isinstance(cfg, dict) or cfg.get('canvas') != canvas:
        raise ValueError('画布尺寸不可通过预览台改变')
    elements = cfg.get('elements')
    if not isinstance(elements, list) or not elements:
        raise ValueError('elements 必须是列表')
    def number(value, minimum):
        return type(value) in (int, float) and math.isfinite(value) and value >= minimum
    if not number(cfg.get('sceneDurationMs'), 1):
        raise ValueError('场景时长无效')
    hold = cfg.get('endingHoldMs', 500)
    if not number(hold, 0):
        raise ValueError('完整画面停留时长无效')
    if sum(e.get('type') == 'background' for e in elements if isinstance(e, dict)) != 1:
        raise ValueError('每页需要一个完整装饰背景')
    nonvisual = {c['index'] for c in cfg.get('cues', []) if c.get('makeVisual') is False}
    previous_start = 0
    for index, elem in enumerate(elements, 1):
        if not isinstance(elem, dict) or elem.get('sequence') != index:
            raise ValueError('sequence 必须从 1 开始连续排列')
        r, reveal = elem.get('region', {}), elem.get('reveal', {})
        if elem.get('matte') not in {'paint', 'ink'}:
            raise ValueError('matte 必须是 paint 或 ink')
        if not isinstance(r, dict) or not isinstance(reveal, dict):
            raise ValueError('区域或时序格式无效')
        if any(type(r.get(k)) is not int or r[k] < minimum for k, minimum in [('x', 0), ('y', 0), ('width', 1), ('height', 1)]):
            raise ValueError('区域必须使用有效的整数像素')
        if r['x'] + r['width'] > canvas['width'] or r['y'] + r['height'] > canvas['height']:
            raise ValueError('区域超出画布')
        if elem.get('type') == 'background':
            full = dict(x=0, y=0, width=canvas['width'], height=canvas['height'])
            if index != 1 or r != full or elem['matte'] != 'paint' or reveal.get('startMs') != 0:
                raise ValueError('背景必须全幅、序号1、paint 合成且从0开始')
        else:
            if not elem.get('polygons') and not elem.get('cutouts'):
                raise ValueError('内容组合需要实际多边形或闭合曲线')
            if nonvisual.intersection(elem.get('cueIndices', [])):
                raise ValueError('非入画台词不能引用为内容组合')
        for polygon in elem.get('polygons', []):
            if not isinstance(polygon, list) or len(polygon) < 3:
                raise ValueError('多边形至少需要3个顶点')
            for point in polygon:
                if not isinstance(point, list) or len(point) != 2 or any(type(v) is not int for v in point):
                    raise ValueError('多边形顶点必须使用整数像素')
                x, y = point
                if not (0 <= x < canvas['width'] and 0 <= y < canvas['height']):
                    raise ValueError('多边形顶点超出画布')
                if not (r['x'] <= x < r['x']+r['width'] and r['y'] <= y < r['y']+r['height']):
                    raise ValueError('多边形顶点超出区域范围')
        for cut in elem.get('cutouts', []):
            if cut.get('matte') not in {'ink','paint'} or not number(cut.get('edgeFeatherPx'), 1):
                raise ValueError('曲线透明边缘参数无效')
            commands=cut.get('path',[])
            if not commands or commands[0][0]!='M' or commands[-1][0]!='Z':
                raise ValueError('曲线必须闭合')
            for command in commands:
                if command[0] not in {'M','C','L','Z'} or len(command)!={'M':3,'C':7,'L':3,'Z':1}[command[0]]:
                    raise ValueError('曲线命令无效')
                for j in range(1,len(command),2):
                    x,y=command[j:j+2]
                    if type(x) is not int or type(y) is not int or not (0<=x<canvas['width'] and 0<=y<canvas['height']):
                        raise ValueError('曲线控制点超出画布')
                    if not (r['x']<=x<r['x']+r['width'] and r['y']<=y<r['y']+r['height']):
                        raise ValueError('曲线控制点超出区域')
        if not number(reveal.get('startMs'), 0) or not number(reveal.get('durationMs'), 1):
            raise ValueError('区域时序无效')
        if reveal['startMs']+reveal['durationMs'] > cfg['sceneDurationMs']-hold:
            raise ValueError('模块超出原场景时间或未留完整画面停留')
        if elem.get('type') == 'background':
            previous_start = reveal['durationMs']
        else:
            if reveal['startMs'] < previous_start:
                raise ValueError('内容需要在背景完成后按出场时间排序')
            previous_start = reveal['startMs']


def make_server(project, port=0, session_path=None):
    project = Path(project).resolve(strict=True)
    assets = Path(__file__).resolve().parent.parent / 'assets'
    html = (assets / 'preview.html').read_text(encoding='utf-8')
    token = session_path or secrets.token_urlsafe(24)
    if not all(c.isalnum() or c in '_-' for c in token):
        raise ValueError('预览会话路径无效')
    prefix = '/' + token + '/'
    html = html.replace('<script>', '<script>window.SRT2VIDEO_LOCAL = true;</script>\n<script>', 1).encode('utf-8')
    plan = json.loads((project / '分镜方案.json').read_text(encoding='utf-8-sig'))
    audio = (project/plan['sourceAudio']).resolve(strict=True) if plan.get('sourceAudio') else None
    order = {s['imageFile']: i for i, s in enumerate(plan['scenes'])}
    scenes = []
    for img in sorted(project.iterdir()):
        if not img.is_file() or img.suffix.lower() not in {'.png', '.jpg', '.jpeg'}:
            continue
        if img.name not in order:
            continue
        cfg = img.with_suffix('.annotation.json')
        if not cfg.is_file() or img.resolve().parent != project or cfg.resolve().parent != project:
            continue
        initial = json.loads(cfg.read_text(encoding='utf-8-sig'))
        validate(initial, initial.get('canvas'))
        background=None
        if initial.get('backgroundImage'):
            background=(project/initial['backgroundImage']).resolve(strict=True)
            if not background.is_relative_to(project) or background.suffix.lower()!='.png':
                raise ValueError('装饰背景必须是项目中的PNG文件')
        scenes.append({'img': img, 'cfg': cfg, 'canvas': initial['canvas'], 'background':background})
    if not scenes:
        raise ValueError('目录中没有有效的图片与同名 annotation.json')
    scenes.sort(key=lambda s: order.get(s['img'].name, len(order)))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass  # Keep the private session URL out of routine access logs.

        def respond(self, status, data, mime='application/json; charset=utf-8'):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' blob:; media-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def respond_audio(self):
            if audio is None:
                return self.respond(404, {'error': '此项目未提供口播，预览和成片为无声画面'})
            data = audio.read_bytes()
            size = len(data)
            start, end, status = 0, size - 1, 200
            request_range = self.headers.get('Range')
            if request_range:
                try:
                    unit, span = request_range.split('=', 1)
                    left, right = span.split('-', 1)
                    if unit != 'bytes' or ',' in span:
                        raise ValueError('range')
                    if left:
                        start = int(left)
                        end = min(size - 1, int(right)) if right else size - 1
                    else:
                        start = max(0, size - int(right))
                    if not 0 <= start <= end < size:
                        raise ValueError('range')
                    status = 206
                except ValueError:
                    return self.respond(416, {'error': '音频范围无效'})
            self.send_response(status)
            self.send_header('Content-Type', mimetypes.guess_type(audio.name)[0] or 'application/octet-stream')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(end-start+1))
            self.send_header('Cache-Control', 'no-store')
            if status == 206:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            self.wfile.write(data[start:end+1])

        def route(self):
            expected_host = f'127.0.0.1:{self.server.server_port}'
            path = urlsplit(self.path).path
            if self.headers.get('Host') != expected_host or not path.startswith(prefix):
                return None
            return path[len(prefix):]

        def do_GET(self):
            route = self.route()
            if route == '':
                return self.respond(200, html, 'text/html; charset=utf-8')
            if route == 'source-audio':
                return self.respond_audio()
            if route == 'api/scenes':
                result = []
                for i, sc in enumerate(scenes):
                    raw = sc['cfg'].read_bytes()
                    result.append({'name': sc['img'].stem, 'imgName': sc['img'].name,
                                   'cfgName': sc['cfg'].name, 'imgUrl': f'images/{i}',
                                   'cfg': json.loads(raw.decode('utf-8-sig')), 'hasConfig': True,
                                   'remoteId': i, 'revision': revision(raw),
                                   'backgroundUrl':f'backgrounds/{i}' if sc['background'] else None})
                return self.respond(200, {'project': project.name, 'scenes': result, 'audioAvailable': audio is not None})
            for i, sc in enumerate(scenes):
                if route == f'images/{i}':
                    return self.respond(200, sc['img'].read_bytes(), mimetypes.guess_type(sc['img'].name)[0] or 'application/octet-stream')
                if route == f'backgrounds/{i}' and sc['background']:
                    return self.respond(200,sc['background'].read_bytes(),'image/png')
            self.respond(404, {'error': '资源不存在'})

        def do_POST(self):
            route = self.route()
            origin = f'http://127.0.0.1:{self.server.server_port}'
            if route is None or self.headers.get('Origin') != origin or self.headers.get_content_type() != 'application/json':
                return self.respond(403, {'error': '仅允许本预览页面保存'})
            selected = next((s for i, s in enumerate(scenes) if route == f'api/scenes/{i}'), None)
            if selected is None:
                return self.respond(404, {'error': '场景不存在'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2_000_000:
                    raise ValueError('请求大小无效')
                body = json.loads(self.rfile.read(length))
                path = selected['cfg']
                if path.resolve().parent != project:
                    raise ValueError('保存目标不在项目目录中')
                current = path.read_bytes()
                if body.get('revision') != revision(current):
                    return self.respond(409, {'error': '标注已被其他程序修改，请保留当前修改并重新载入核对'})
                validate(body.get('cfg'), selected['canvas'])
                initial=json.loads(current.decode('utf-8-sig'))
                if any(body['cfg'].get(k) != initial.get(k) for k in ('sourceStartMs', 'sceneDurationMs')):
                    raise ValueError('原口播场景时间不可通过预览台改变')
                if body['cfg'].get('backgroundImage')!=initial.get('backgroundImage'):
                    raise ValueError('装饰背景资源不可通过预览台改变')
                data = (json.dumps(body['cfg'], ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
                tmp = None
                try:
                    with tempfile.NamedTemporaryFile(dir=project, suffix='.tmp', delete=False) as f:
                        tmp = Path(f.name)
                        f.write(data)
                    os.replace(tmp, path)
                finally:
                    if tmp and tmp.exists():
                        tmp.unlink()
                self.respond(200, {'revision': revision(data)})
            except (ValueError, TypeError, KeyError, OSError) as exc:
                self.respond(400, {'error': str(exc)})

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.preview_url = f'http://127.0.0.1:{server.server_port}{prefix}'
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', help='Only this directory of paired images and annotations is exposed')
    parser.add_argument('--port', type=int, default=0, help='0 chooses a free local port')
    parser.add_argument('--url-file', type=Path, help='Write the live preview URL to this file')
    parser.add_argument('--session-path', help='Reuse the existing local preview URL')
    args = parser.parse_args()
    server = make_server(args.project, args.port, args.session_path)
    if args.url_file:
        args.url_file.write_text(server.preview_url, encoding='utf-8')
    print('PREVIEW_URL=' + server.preview_url, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
