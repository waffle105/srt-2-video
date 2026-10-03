"""Synthesize a complete watercolor MP4 from frozen annotations and continuous audio."""
import argparse
from datetime import datetime
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import time

import av
import cv2
import numpy as np
from check_project import load_project
from diffusion import arrival, smooth
from watercolor_renderer import WatercolorRenderer

RATE = 48000


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def read_audio(path, target, max_padding_samples=0, stats=None):
    chunks = []
    count = 0
    resampler = av.AudioResampler(format='fltp', layout='stereo', rate=RATE)
    with av.open(str(path)) as source:
        for decoded in source.decode(audio=0):
            for frame in resampler.resample(decoded):
                take = min(frame.samples, target-count)
                if take > 0:
                    chunks.append(frame.to_ndarray()[:, :take])
                    count += take
            if count >= target:
                break
        if count < target:
            for frame in resampler.resample(None):
                take = min(frame.samples, target-count)
                if take > 0:
                    chunks.append(frame.to_ndarray()[:, :take])
                    count += take
    padding = target-count
    if stats is not None:
        stats.update(decodedDurationMs=count*1000/RATE, tailSilenceMs=padding*1000/RATE)
    if count < target:
        if padding > max_padding_samples or not chunks:
            raise ValueError(f'口播长度不足：需要{target/RATE:.3f}秒，得到{count/RATE:.3f}秒')
        chunks.append(np.zeros((2, padding), dtype=np.float32))
    return np.ascontiguousarray(np.concatenate(chunks, axis=1))


def encode_audio(sound, dest, pcm, lo, hi):
    frame = av.AudioFrame.from_ndarray(pcm[:, lo:hi].copy(), format='fltp', layout='stereo')
    frame.sample_rate = RATE
    frame.pts = lo
    frame.time_base = Fraction(1, RATE)
    for packet in sound.encode(frame):
        dest.mux(packet)


def render(project, output=None, width=1920, fps=24, crf=18, preset='fast', verify_only=False, audio_tail_pad_ms=0):
    clock = time.monotonic()
    root, plan, configs, audio, preflight = load_project(project)
    if verify_only:
        checks = []
        for s, cfg in zip(plan['scenes'], configs):
            r = WatercolorRenderer(root/s['imageFile'], cfg, min(width, 960), arrival, smooth)
            checks.append(dict(scene=s['sceneId'], checks=r.verify()))
        return dict(preflight=preflight, renderChecks=checks)
    if width <= 0 or width % 2 or fps <= 0:
        raise ValueError('宽度需要正偶数，帧率需要正整数')
    total_ms = plan['totalDurationMs']
    audio_digest = digest(audio) if audio else None
    count = math.ceil(total_ms*fps/1000)
    samples = round(total_ms*RATE/1000)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    audit = root/'制作记录'/('合成-'+stamp)
    audit.mkdir(parents=True, exist_ok=False)
    frames_dir = audit/'成片抽帧'
    frames_dir.mkdir()
    output = Path(output).resolve() if output else root/'成片'/(root.name+'-水墨讲解.mp4')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output = output.with_stem(output.stem+'-'+stamp)
    temporary = output.with_stem(output.stem+'-合成中')
    manifest = []
    targets = {}
    for s, cfg in zip(plan['scenes'], configs):
        original = root/s['annotationFile']
        raw = original.read_bytes()
        if json.loads(raw.decode('utf-8-sig')) != cfg:
            raise ValueError('标注在预检查后发生变化，请核对最新保存版本')
        (audit/Path(s['annotationFile']).name).write_bytes(raw)
        manifest.append(dict(scene=s['sceneId'], annotation=s['annotationFile'],
                             annotationSha256=hashlib.sha256(raw).hexdigest(),
                             imageSha256=digest(root/s['imageFile']),
                             backgroundSha256=digest(root/cfg['backgroundImage'])))
        e = cfg['elements'][min(2, len(cfg['elements'])-1)]
        for label, local in [('背景', cfg['elements'][0]['reveal']['durationMs']),
                             ('晕染中', e['reveal']['startMs']+e['reveal']['durationMs']*.5),
                             ('完成', cfg['sceneDurationMs']-min(100, cfg.get('endingHoldMs', 500)/2))]:
            n = min(count-1, math.ceil((s['startMs']+local)*fps/1000))
            targets.setdefault(n, []).append((s, label))
    write_json(audit/'分镜方案.json', plan)
    write_json(audit/'标注及素材校验.json', manifest)
    print('SNAPSHOT='+str(audit), flush=True)
    if not 0 <= audio_tail_pad_ms <= 1000:
        raise ValueError('显式末尾静音补齐上限必须在0至1000毫秒之间')
    audio_read_stats = {}
    pcm = read_audio(audio, samples, round(audio_tail_pad_ms*RATE/1000), audio_read_stats) if audio else None
    first = WatercolorRenderer(root/plan['scenes'][0]['imageFile'], configs[0], width, arrival, smooth)
    height = first.h
    del first
    dest = av.open(str(temporary), 'w', format='mp4', options={'movflags': '+faststart'})
    video = dest.add_stream('libx264', rate=fps)
    video.width, video.height, video.pix_fmt = width, height, 'yuv420p'
    video.codec_context.gop_size = fps*2
    video.options = {'crf': str(crf), 'preset': preset}
    sound = dest.add_stream('aac', rate=RATE) if pcm is not None else None
    if sound:
        sound.layout = 'stereo'
        sound.bit_rate = 192000
    dest.metadata['title'] = plan.get('title', root.name)
    scene_index = -1
    audio_cursor = 0
    last_report = -5
    render_checks = []
    try:
        for n in range(count):
            global_ms = n*1000/fps
            new_index = scene_index
            while new_index+1 < len(plan['scenes']) and global_ms >= plan['scenes'][new_index+1]['startMs']:
                new_index += 1
            is_new = new_index != scene_index
            if is_new:
                scene_index = new_index
                s, cfg = plan['scenes'][scene_index], configs[scene_index]
                renderer = WatercolorRenderer(root/s['imageFile'], cfg, width, arrival, smooth)
                if renderer.h != height:
                    raise ValueError('各页需要保持相同画幅比例')
                render_checks.append(dict(scene=s['sceneId'], checks=renderer.verify()))
                static = {}
                print(f"SCENE={scene_index+1}/{len(plan['scenes'])} {s.get('title', s['sceneId'])}", flush=True)
            local_ms = global_ms-s['startMs']
            active = any(e['reveal']['startMs'] < local_ms < e['reveal']['startMs']+e['reveal']['durationMs'] for e in cfg['elements'])
            if active:
                array = renderer.frame(local_ms)
            else:
                state = tuple(local_ms >= e['reveal']['startMs']+e['reveal']['durationMs'] for e in cfg['elements'])
                if state not in static:
                    static[state] = renderer.frame(local_ms)
                array = static[state]
            frame = av.VideoFrame.from_ndarray(array, format='bgr24')
            frame.pts, frame.time_base = n, Fraction(1, fps)
            if is_new:
                frame.pict_type = av.video.frame.PictureType.I
            for packet in video.encode(frame):
                dest.mux(packet)
            if sound:
                audio_until = min(samples, round((n+1)*RATE/fps))
                while audio_cursor+1024 <= audio_until:
                    encode_audio(sound, dest, pcm, audio_cursor, audio_cursor+1024)
                    audio_cursor += 1024
            progress = int((n+1)*100/count)
            if progress >= last_report+5:
                last_report = progress
                print(f'PROGRESS={progress}% FRAME={n+1}/{count}', flush=True)
        if sound and audio_cursor < samples:
            encode_audio(sound, dest, pcm, audio_cursor, samples)
        for packet in video.encode(None):
            dest.mux(packet)
        if sound:
            for packet in sound.encode(None):
                dest.mux(packet)
    finally:
        dest.close()
    print('VERIFYING_VIDEO', flush=True)
    captured = {}
    with av.open(str(temporary)) as encoded:
        vs = encoded.streams.video[0]
        info = dict(codec=vs.codec_context.name, width=vs.width, height=vs.height,
                    fps=str(vs.average_rate), duration=float(vs.duration*vs.time_base), frames=vs.frames)
        audio_info = None
        if sound:
            a = encoded.streams.audio[0]
            audio_info = dict(codec=a.codec_context.name, sampleRate=a.codec_context.sample_rate,
                              channels=a.codec_context.channels, duration=float(a.duration*a.time_base))
            assert abs(audio_info['duration']-total_ms/1000) < .025
        assert (vs.width, vs.height) == (width, height) and vs.average_rate == fps
        decoded = 0
        for n, frame in enumerate(encoded.decode(video=0)):
            assert abs(frame.time-n/fps) < .001
            if n in targets:
                captured[n] = frame.to_ndarray(format='bgr24')
            decoded += 1
        assert decoded == count and len(captured) == len(targets)
        assert abs(info['duration']-total_ms/1000) < 1/fps
    frame_checks = []
    for s, cfg in zip(plan['scenes'], configs):
        renderer = WatercolorRenderer(root/s['imageFile'], cfg, width, arrival, smooth)
        for n, labels in targets.items():
            for selected, label in labels:
                if selected['sceneId'] != s['sceneId']:
                    continue
                expected = renderer.frame(n*1000/fps-s['startMs'])
                actual = captured[n]
                mae = float(np.abs(actual.astype(np.int16)-expected.astype(np.int16)).mean())
                if crf <= 20:
                    assert mae < 4.0, (s['sceneId'], label, mae)
                file = frames_dir/(s['sceneId']+'-'+label+'.jpg')
                cv2.imencode('.jpg', actual, [cv2.IMWRITE_JPEG_QUALITY, 94])[1].tofile(str(file))
                frame_checks.append(dict(scene=s['sceneId'], moment=label, frame=n, compressionMeanAbsoluteError=mae))
    audio_checks = []
    if sound:
        print('VERIFYING_AUDIO', flush=True)
        encoded_pcm = read_audio(temporary, samples)
        times = {round(total_ms/1000*p, 4) for p in (.01, .2, .5, .8, .98)}
        times.update(max(0, (s['startMs']-200)/1000) for s in plan['scenes'][1:])
        for at in sorted(times):
            lo = round(at*RATE)
            hi = min(samples, lo+RATE)
            a, b = pcm[:, lo:hi].mean(axis=0), encoded_pcm[:, lo:hi].mean(axis=0)
            if float(np.std(a)) > .00001:
                correlation = float(np.corrcoef(a, b)[0, 1])
                assert correlation > .97, ('Audio mismatch', at, correlation)
                audio_checks.append(dict(timeSeconds=at, correlation=correlation))
            else:
                error = float(np.abs(a-b).mean())
                assert error < .0001
                audio_checks.append(dict(timeSeconds=at, silenceMeanError=error))
    changed = []
    if audio:
        assert digest(audio) == audio_digest, '原口播在渲染中发生变化，请核对后重做'
    for m, s, cfg in zip(manifest, plan['scenes'], configs):
        if digest(root/m['annotation']) != m['annotationSha256']:
            changed.append(m['annotation'])
        assert digest(root/s['imageFile']) == m['imageSha256'], '源图在渲染中发生变化'
        assert digest(root/cfg['backgroundImage']) == m['backgroundSha256'], '背景图在渲染中发生变化'
    # If edits arrive mid-render, retain the frozen render but do not label it the latest version.
    if changed:
        output = output.with_stem(output.stem+'-标注快照版-'+stamp)
    temporary.replace(output)
    report = dict(output=str(output), snapshot=str(audit), totalDurationMs=total_ms,
                  video=info, audio=audio_info, decodedFrames=decoded,
                  sourceAudioSha256=audio_digest,
                  sourceAudioDecode=audio_read_stats,
                  unillustratedCueIndices=plan.get('unillustratedCueIndices', []),
                  audioExcludedCueIndices=plan.get('audioExcludedCueIndices', []),
                  frozenAnnotationsPreserved=not changed, changedAnnotations=changed,
                  allScenes=render_checks, encodedFrameChecks=frame_checks,
                  continuousAudioChecks=audio_checks, sizeBytes=output.stat().st_size,
                  renderSeconds=round(time.monotonic()-clock, 1))
    write_json(audit/'成片验收.json', report)
    write_json(root/'制作记录/最新合成记录.json', report)
    print('OUTPUT='+str(output), flush=True)
    print('REPORT='+str(audit/'成片验收.json'), flush=True)
    if changed:
        print('ANNOTATIONS_CHANGED='+json.dumps(changed, ensure_ascii=False), flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--width', type=int, default=1920)
    parser.add_argument('--fps', type=int, default=24)
    parser.add_argument('--crf', type=int, default=18)
    parser.add_argument('--preset', default='fast')
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--audio-tail-pad-ms', type=float, default=0,
                        help='核实口播短于时间轴后，显式允许最多此毫秒的末尾静音，默认不补齐，上限1000')
    args = parser.parse_args()
    result = render(args.project, args.output, args.width, args.fps, args.crf, args.preset, args.verify_only,
                    args.audio_tail_pad_ms)
    if args.verify_only:
        print(json.dumps(result, ensure_ascii=False, indent=2))
