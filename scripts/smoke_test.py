#!/usr/bin/env python3
"""Exercise real rendering and preview saves using disposable synthetic assets.

Run with the same Python environment as render_video.py. No customer files,
external services, browser automation, or additional dependencies are used.
"""
from contextlib import redirect_stdout
from copy import deepcopy
from fractions import Fraction
import hashlib
import io
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import traceback
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import wave

import av
import cv2
import numpy as np
from PIL import Image, ImageDraw

from diffusion import arrival, smooth
from check_project import load_project
from narration_roles import classify_cues
from parse_srt import main as parse_main
from render_video import RATE, read_audio, render
from serve_preview import make_server
from watercolor_renderer import WatercolorRenderer


WIDTH, HEIGHT, FPS = 160, 90, 25
DURATIONS = (1541, 1967)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def check_narration(temporary):
    raw = '''1
00:00:00,000 --> 00:00:04,000
情况变化后需要在3个月内主动上报

2
00:00:04,000 --> 00:00:05,500
希望今天的分享

3
00:00:05,500 --> 00:00:08,000
可以帮助更多困难家庭知晓政策、用好政策

4
00:00:08,000 --> 00:00:09,000
感谢大家观看
'''
    srt, output = Path(temporary)/'断句收尾.srt', Path(temporary)/'字幕解析.json'
    srt.write_text(raw, encoding='utf-8')
    with redirect_stdout(io.StringIO()):
        require(parse_main([str(srt), '--output', str(output)]) == 0, 'Parser failed')
    parsed = json.loads(output.read_text(encoding='utf-8'))
    require(parsed['unillustratedCueIndices'] == [2, 3, 4], 'Fragmented closing entered illustration')
    require(parsed['audioExcludedCueIndices'] == [], 'Visual exclusion cut narration')
    require(len(parsed['cues']) == 4 and parsed['cues'][-1]['text'] == '感谢大家观看',
            'Original cue text was deleted')
    require(parsed['totalDurationMs'] == 9000 and len(parsed['scenes']) == 1
            and parsed['scenes'][0]['endMs'] == 9000, 'Closing narration time was lost')
    require(parsed['scenes'][0]['text'] == '情况变化后需要在3个月内主动上报'
            and parsed['scenes'][0]['visualCueIndices'] == [1], 'Closing appeared in scene text')
    examples = ['感谢观看，办理需要携带身份证', '感谢大家观看，每月补助2200元',
                '活动名称叫“知晓政策，用好政策”', '希望尽快申请补助',
                '大家好', '感谢观看，有疑问请咨询社区事务受理服务中心']
    cues = classify_cues([dict(index=i+1, startMs=i*1000, endMs=(i+1)*1000, text=text)
                          for i, text in enumerate(examples)])
    for i in (0, 1, 5):
        require(cues[i]['makeVisual'] and cues[i]['needsSemanticReview'],
                'Mixed closing deleted substantive information: '+examples[i])
    for i in (2, 3):
        require(cues[i]['makeVisual'], 'Keyword filter deleted substantive phrase: '+examples[i])
    require(not cues[4]['makeVisual'], 'Pure greeting generated content')
    return dict(ok=True, originalCueCount=4, unillustratedCueIndices=[2, 3, 4],
                retainedVoiceDurationMs=9000, contentSceneCount=1,
                mixedFactsPreservedForReview=3, substantiveKeywordCasesPreserved=2)


def check_cue_guard(root, plan, configs):
    source = root/plan['scenes'][0]['annotationFile']
    before = source.read_bytes()
    invalid = deepcopy(configs[0])
    invalid['elements'][1]['cueIndices'] = [99]
    guarded_plan = deepcopy(plan)
    guarded_plan['unillustratedCueIndices'] = [99]
    try:
        write_json(root/'分镜方案.json', guarded_plan)
        write_json(source, invalid)
        try:
            load_project(root)
        except ValueError as exc:
            require('不制作画面的口播' in str(exc), 'Wrong validation failure: '+str(exc))
        else:
            raise AssertionError('Nonvisual closing was allowed as a reveal module')
    finally:
        source.write_bytes(before)
        write_json(root/'分镜方案.json', plan)
    return dict(ok=True, rejectedNonvisualCueModule=True)


def element(identity, label, sequence, kind, matte, polygon, start, duration):
    xs, ys = zip(*polygon)
    return dict(id=identity, label=label, sequence=sequence, type=kind, matte=matte,
                narrativeRole='合成素材测试', subtitle='',
                region=dict(x=min(xs), y=min(ys), width=max(xs)-min(xs)+1, height=max(ys)-min(ys)+1),
                polygons=[polygon],
                reveal=dict(startMs=start, durationMs=duration, seed=sequence+11,
                            protectedRegions=[]))


def make_fixture(root):
    root.mkdir()
    (root/'独立装饰').mkdir()
    scenes, configs = [], []
    start = 0
    colors = [('#F0F9FF', '#8BBDB0', '#287FA8'), ('#E5F4FF', '#84BDD9', '#2850A5')]
    paint_polygon = [[16, 29], [28, 22], [68, 25], [73, 43], [64, 67], [26, 65], [15, 48]]
    ink_polygon = [[89, 17], [134, 17], [142, 24], [140, 55], [131, 62], [88, 60], [83, 37]]
    for index, (duration, palette) in enumerate(zip(DURATIONS, colors), 1):
        name = f'scene-{index:02d}-中文彩页'
        background_file = f'独立装饰/scene-{index:02d}-完整底图.png'
        background = Image.new('RGB', (WIDTH, HEIGHT), palette[0])
        draw = ImageDraw.Draw(background)
        draw.ellipse((2, 65, 24, 88), fill=palette[1])
        draw.polygon([(145, 4), (158, 6), (158, 28), (149, 21)], fill=palette[1])
        draw.ellipse((5, 78, 14, 84), fill=palette[1])
        background.save(root/background_file)
        source = background.copy()
        draw = ImageDraw.Draw(source)
        draw.polygon([tuple(p) for p in paint_polygon], fill=palette[2])
        draw.ellipse((29, 32, 55, 57), fill='#67AE8A')
        # Pale patch plus dark lines ensure ink and paint are distinguishable.
        draw.polygon([tuple(p) for p in ink_polygon], fill='#FCFCFC')
        draw.line([(93, 27), (132, 27), (119, 39), (95, 39)], fill='#15283D', width=3)
        draw.line([(95, 49), (131, 49)], fill='#15283D', width=3)
        source.save(root/(name+'.png'))
        cfg = dict(sceneId=f'scene-{index:02d}', canvas=dict(width=WIDTH, height=HEIGHT),
                   sourceStartMs=start, sceneDurationMs=duration, endingHoldMs=300,
                   storyBasis='独立生成的测试图，不使用客户素材',
                   renderMode='polygon_watercolor_groups', backgroundColor=palette[0],
                   backgroundImage=background_file, protectFutureForeground=True,
                   bloom=dict(model='polygon_watercolor', feather=0.055),
                   cues=[dict(index=index, startMs=0, endMs=duration, text=f'第{index}页测试讲解')],
                   elements=[
                       element('decor', '装饰背景', 1, 'background', 'paint',
                               [[0, 0], [159, 0], [159, 89], [0, 89]], 0, 160),
                       element('paint', '标题', 2, 'module', 'paint', paint_polygon, 230, 440),
                       element('ink', '独立文字', 3, 'module', 'ink', ink_polygon, 750, 390)])
        write_json(root/(name+'.annotation.json'), cfg)
        scenes.append(dict(sceneId=cfg['sceneId'], title=f'中文彩页{index}', cueRange=[index, index],
                           startMs=start, endMs=start+duration, sceneDurationMs=duration,
                           imageFile=name+'.png', annotationFile=name+'.annotation.json'))
        configs.append(cfg)
        start += duration
    total_samples = round(start*RATE/1000)
    t = np.arange(total_samples, dtype=np.float64)/RATE
    # A continuous chirp makes a duplicated or skipped audio interval observable.
    phase = 2*np.pi*(231*t + 43*t*t)
    left = .21*np.sin(phase) + .06*np.sin(2*np.pi*617*t)
    right = .18*np.sin(phase+.13) + .05*np.sin(2*np.pi*827*t)
    pcm = np.clip(np.column_stack((left, right))*32767, -32768, 32767).astype('<i2')
    with wave.open(str(root/'连续测试口播.wav'), 'wb') as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(pcm.tobytes())
    plan = dict(title='临时双页彩色测试', sourceSrt=None, sourceAudio='连续测试口播.wav',
                totalDurationMs=start, unillustratedCueIndices=[], audioExcludedCueIndices=[], scenes=scenes)
    write_json(root/'分镜方案.json', plan)
    return plan, configs


def check_explicit_mattes(root, plan, configs):
    comparisons = 0
    for scene, cfg in zip(plan['scenes'], configs):
        renamed = deepcopy(cfg)
        renamed['elements'][1]['label'] = '无名称推断的彩色图形'
        renamed['elements'][2]['label'] = '标题'
        original = WatercolorRenderer(root/scene['imageFile'], cfg, WIDTH, arrival, smooth)
        changed = WatercolorRenderer(root/scene['imageFile'], renamed, WIDTH, arrival, smooth)
        require(original.verify() == changed.verify(), 'Renaming changed renderer invariants')
        for first, second in zip(original.full_mattes, changed.full_mattes):
            require(np.array_equal(first, second), 'Renaming changed explicit paint/ink mattes')
        for at in (0, 160, 450, 750, 945, cfg['sceneDurationMs']-1):
            require(np.array_equal(original.frame(at), changed.frame(at)),
                    f"Renaming changed scene {scene['sceneId']} at {at} ms")
            comparisons += 1
    return dict(ok=True, explicitModes=['paint', 'ink'], comparedFrames=comparisons)


def check_movie(output, root, plan, configs, with_audio):
    total_ms = plan['totalDurationMs']
    expected_frames = math.ceil(total_ms*FPS/1000)
    separately_rounded = sum(math.ceil(ms*FPS/1000) for ms in DURATIONS)
    require(separately_rounded != expected_frames, 'Fixture does not expose cumulative rounding')
    boundary = math.ceil(plan['scenes'][1]['startMs']*FPS/1000)
    targets = {0, boundary-1, boundary, boundary+1, expected_frames-1}
    decoded, captured, timestamps = 0, {}, []
    with av.open(str(output)) as container:
        require(len(container.streams.video) == 1, 'Expected one video stream')
        require(len(container.streams.audio) == int(with_audio), 'Unexpected audio stream count')
        stream = container.streams.video[0]
        require(stream.codec_context.name == 'h264', 'Video is not H.264')
        require((stream.width, stream.height) == (WIDTH, HEIGHT), 'Wrong output dimensions')
        require(stream.average_rate == Fraction(FPS, 1), 'Wrong output frame rate')
        duration = float(stream.duration*stream.time_base)
        require(abs(duration-total_ms/1000) < 1/FPS, 'Video duration differs by more than one frame')
        for n, frame in enumerate(container.decode(video=0)):
            require(abs(frame.time-n/FPS) < .001, f'Incorrect timestamp at frame {n}')
            timestamps.append(frame.time)
            if n in targets:
                captured[n] = frame.to_ndarray(format='bgr24')
            decoded += 1
    require(decoded == expected_frames, f'Expected {expected_frames} frames, decoded {decoded}')
    frame_errors = []
    for n in sorted(targets):
        global_ms = n*1000/FPS
        scene_index = 0 if global_ms < plan['scenes'][1]['startMs'] else 1
        scene, cfg = plan['scenes'][scene_index], configs[scene_index]
        renderer = WatercolorRenderer(root/scene['imageFile'], cfg, WIDTH, arrival, smooth)
        expected = renderer.frame(global_ms-scene['startMs'])
        error = float(np.abs(captured[n].astype(np.int16)-expected.astype(np.int16)).mean())
        require(error < 4, f'Wrong picture at frame {n}, MAE={error:.3f}')
        frame_errors.append(dict(frame=n, scene=scene['sceneId'], meanAbsoluteError=round(error, 4)))
    # The frames immediately either side of the boundary must match different pages.
    wrong = WatercolorRenderer(root/plan['scenes'][0]['imageFile'], configs[0], WIDTH, arrival, smooth)
    wrong_error = float(np.abs(captured[boundary].astype(np.int16)-wrong.final.astype(np.int16)).mean())
    require(wrong_error > 10, 'Boundary fixture cannot detect a late page transition')
    sound_result = None
    if with_audio:
        samples = round(total_ms*RATE/1000)
        source_pcm = read_audio(root/plan['sourceAudio'], samples)
        for allowed in (0, 99):
            try:
                read_audio(root/plan['sourceAudio'], samples+100, allowed)
            except ValueError:
                pass
            else:
                raise AssertionError('Missing narration was silently padded beyond the explicit limit')
        padding_stats = {}
        padded_pcm = read_audio(root/plan['sourceAudio'], samples+100, 100, padding_stats)
        require(np.array_equal(padded_pcm[:, :samples], source_pcm), 'Tail padding changed original narration')
        require(not np.any(padded_pcm[:, samples:]), 'Tail padding is not silence')
        require(abs(padding_stats['tailSilenceMs']-100*1000/RATE) < .001, 'Tail padding audit is incorrect')
        encoded_pcm = read_audio(output, samples)
        correlations = []
        for at in (0.15, plan['scenes'][1]['startMs']/1000-.12, plan['scenes'][1]['startMs']/1000+.12, 3.1):
            lo, hi = round(at*RATE), min(samples, round((at+.2)*RATE))
            coefficient = float(np.corrcoef(source_pcm[:, lo:hi].mean(axis=0),
                                            encoded_pcm[:, lo:hi].mean(axis=0))[0, 1])
            require(coefficient > .97, f'Continuous audio mismatch at {at:.3f}s: {coefficient}')
            correlations.append(dict(timeSeconds=round(at, 4), correlation=round(coefficient, 6)))
        with av.open(str(output)) as container:
            stream = container.streams.audio[0]
            audio_duration = float(stream.duration*stream.time_base)
            require(stream.codec_context.name == 'aac', 'Audio is not AAC')
            require(stream.codec_context.sample_rate == RATE and stream.codec_context.channels == 2,
                    'Audio is not 48 kHz stereo')
            require(abs(audio_duration-total_ms/1000) < .025, 'Audio duration mismatch')
        sound_result = dict(codec='aac', sampleRate=RATE, channels=2,
                            durationSeconds=round(audio_duration, 6), continuousTrackChecks=correlations)
    return dict(ok=True, decodedFrames=decoded, expectedGlobalFrames=expected_frames,
                incorrectPerSceneRoundedFrames=separately_rounded, pageBoundaryFrame=boundary,
                pageBoundaryTimeSeconds=timestamps[boundary], durationSeconds=round(duration, 6),
                expectedDurationSeconds=total_ms/1000, encodedFrameChecks=frame_errors,
                audio=sound_result, sizeBytes=output.stat().st_size, sha256=sha256(output))


def http_request(url, payload=None, origin=None):
    headers = {}
    data = None
    if payload is not None:
        headers = {'Content-Type': 'application/json', 'Origin': origin}
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = Request(url, data=data, headers=headers)
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, response.read()
    except HTTPError as response:
        return response.code, response.read()


def check_preview(root):
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, name='smoke-preview-http', daemon=True)
    thread.start()
    base = server.preview_url
    parsed = urlsplit(base)
    origin = f'{parsed.scheme}://{parsed.netloc}'
    try:
        status, html = http_request(base)
        require(status == 200 and b'SRT2VIDEO_LOCAL' in html, 'Preview HTML did not load')
        status, body = http_request(base+'api/scenes')
        loaded = json.loads(body)
        require(status == 200 and len(loaded['scenes']) == 2 and loaded['audioAvailable'],
                'Preview scene list is incomplete')
        first = loaded['scenes'][0]
        path = root/first['cfgName']
        require(first['revision'] == sha256(path), 'Loaded revision does not match annotation bytes')
        for scene in loaded['scenes']:
            status, data = http_request(base+scene['imgUrl'])
            require(status == 200 and data == (root/scene['imgName']).read_bytes(), 'Image API mismatch')
            status, data = http_request(base+scene['backgroundUrl'])
            require(status == 200 and data == (root/scene['cfg']['backgroundImage']).read_bytes(),
                    'Independent background API mismatch')
        old_revision = first['revision']
        saved = deepcopy(first['cfg'])
        saved['elements'][1]['label'] = '已保存的中文模块'
        saved['elements'][1]['reveal']['startMs'] += 7
        endpoint = base+f"api/scenes/{first['remoteId']}"
        status, body = http_request(endpoint, dict(revision=old_revision, cfg=saved), origin)
        reply = json.loads(body)
        require(status == 200, f'Valid save failed: {status}, {reply}')
        new_revision = sha256(path)
        require(new_revision != old_revision and reply['revision'] == new_revision,
                'Save did not change revision correctly')
        require(json.loads(path.read_text(encoding='utf-8')) == saved, 'Saved disk config mismatch')
        status, body = http_request(base+'api/scenes')
        reloaded = json.loads(body)['scenes'][0]
        require(status == 200 and reloaded['cfg'] == saved and reloaded['revision'] == new_revision,
                'Reload lost saved annotations')
        status, body = http_request(endpoint, dict(revision=old_revision, cfg=first['cfg']), origin)
        conflict = json.loads(body)
        require(status == 409 and sha256(path) == new_revision, 'Stale revision overwrote saved annotations')
        invalid = deepcopy(saved)
        invalid['canvas']['width'] += 1
        status, body = http_request(endpoint, dict(revision=new_revision, cfg=invalid), origin)
        rejection = json.loads(body)
        require(status == 400 and sha256(path) == new_revision, 'Invalid canvas was accepted or changed disk')
        missing_matte = deepcopy(saved)
        del missing_matte['elements'][1]['matte']
        status, body = http_request(endpoint, dict(revision=new_revision, cfg=missing_matte), origin)
        require(status == 400 and sha256(path) == new_revision, 'Implicit matte save was accepted')
        nonvisual = deepcopy(saved)
        nonvisual['cues'].append(dict(index=99, text='感谢大家观看', makeVisual=False))
        nonvisual['elements'][1]['cueIndices'] = [99]
        status, body = http_request(endpoint, dict(revision=new_revision, cfg=nonvisual), origin)
        require(status == 400 and sha256(path) == new_revision, 'Nonvisual cue save was accepted')
        extended = deepcopy(saved)
        extended['sceneDurationMs'] += 500
        status, body = http_request(endpoint, dict(revision=new_revision, cfg=extended), origin)
        require(status == 400 and sha256(path) == new_revision, 'Preview silently extended narration time')
        overflow = deepcopy(saved)
        overflow['elements'][-1]['reveal']['durationMs'] += 1000
        status, body = http_request(endpoint, dict(revision=new_revision, cfg=overflow), origin)
        require(status == 400 and sha256(path) == new_revision, 'Preview saved module past scene end')
        return dict(ok=True, interface='local HTTP API; no browser UI verification', scenesLoaded=2,
                    imageAndBackgroundAssets=True, saveStatus=200, reloadMatchesDisk=True,
                    staleRevisionStatus=409, staleRevisionError=conflict['error'],
                    wrongCanvasStatus=400, wrongCanvasError=rejection['error'],
                    missingMatteStatus=400, nonvisualCueStatus=400,
                    extendedSceneTimeStatus=400, overflowingRevealStatus=400,
                    rejectedRequestsPreservedSavedFile=True)
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        require(not thread.is_alive(), 'Preview server thread did not stop')


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    result = dict(ok=False, fixture='disposable synthetic images and continuous WAV',
                  dimensions=[WIDTH, HEIGHT], fps=FPS, sceneDurationsMs=list(DURATIONS), tests={})
    stage = 'fixture'
    render_log = io.StringIO()
    try:
        with tempfile.TemporaryDirectory(prefix='srt-video-smoke-') as temporary:
            stage = 'narration visual exclusions and original timeline'
            result['tests']['narrationRoles'] = check_narration(temporary)
            root = Path(temporary)/'中文路径双页项目'
            plan, configs = make_fixture(root)
            preview_root = Path(temporary)/'预览接口独立项目'
            shutil.copytree(root, preview_root)
            originals = {s['annotationFile']: sha256(root/s['annotationFile']) for s in plan['scenes']}
            stage = 'nonvisual cue mapping guard'
            result['tests']['cueGuard'] = check_cue_guard(root, plan, configs)
            stage = 'explicit matte name independence'
            result['tests']['explicitMatteNames'] = check_explicit_mattes(root, plan, configs)
            stage = 'render with continuous audio'
            with redirect_stdout(render_log):
                audible = render(root, root/'成片'/'真实有声版.mp4', WIDTH, FPS, 18, 'ultrafast')
            stage = 'independent decode with audio'
            result['tests']['audibleMovie'] = check_movie(Path(audible['output']), root, plan, configs, True)
            stage = 'render sourceAudio null'
            silent_plan = deepcopy(plan)
            silent_plan['sourceAudio'] = None
            write_json(root/'分镜方案.json', silent_plan)
            with redirect_stdout(render_log):
                silent = render(root, root/'成片'/'真实无声版.mp4', WIDTH, FPS, 18, 'ultrafast')
            stage = 'independent decode without audio'
            result['tests']['silentMovie'] = check_movie(Path(silent['output']), root, silent_plan, configs, False)
            stage = 'original annotation preservation'
            require(all(sha256(root/name) == value for name, value in originals.items()),
                    'Rendering or in-memory name checks changed original annotations')
            require(audible['frozenAnnotationsPreserved'] and silent['frozenAnnotationsPreserved'],
                    'Renderer reported changed original annotations')
            result['tests']['originalAnnotations'] = dict(ok=True, filesChecked=len(originals), unchanged=True)
            stage = 'preview HTTP save and revision checks'
            result['tests']['previewHttp'] = check_preview(preview_root)
        result.update(ok=True, temporaryFilesCleaned=True)
        exit_code = 0
    except Exception as exc:
        result.update(failedStage=stage, error=f'{type(exc).__name__}: {exc}',
                      traceback=traceback.format_exc(), renderLogTail=render_log.getvalue().splitlines()[-12:],
                      temporaryFilesCleaned=True)
        exit_code = 1
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
