"""Read-only validation of source dimensions, annotations, and the narration clock."""
import argparse
import json
from pathlib import Path
from PIL import Image
from serve_preview import validate


def load_project(project):
    project = Path(project).resolve(strict=True)
    plan = json.loads((project/'分镜方案.json').read_text(encoding='utf-8-sig'))
    scenes = plan.get('scenes', [])
    if not scenes:
        raise ValueError('分镜方案中没有场景')
    configs = []
    checks = []
    previous_end = 0
    unillustrated = set(plan.get('unillustratedCueIndices', []))
    for scene in scenes:
        duration = scene['sceneDurationMs']
        if scene['startMs'] != previous_end or duration <= 0:
            raise ValueError('场景需要从0开始连续覆盖视频时间轴；不要逐幕取整后相加')
        end = scene['startMs']+duration
        if scene.get('endMs', end) != end:
            raise ValueError('场景结束时间与时长不一致')
        previous_end = end
        scene.setdefault('endMs', end)
        paths = []
        for key in ['imageFile', 'annotationFile']:
            path = (project/scene[key]).resolve(strict=True)
            if not path.is_relative_to(project):
                raise ValueError('场景图片和标注必须位于项目中')
            paths.append(path)
        image, annotation = paths
        if image.parent != project or annotation.parent != project or annotation.name != image.with_suffix('.annotation.json').name:
            raise ValueError('图片与同名annotation.json需要位于项目根目录，便于预览配对')
        cfg = json.loads(annotation.read_text(encoding='utf-8-sig'))
        validate(cfg, cfg.get('canvas'))
        with Image.open(image) as source:
            if tuple(source.size) != (cfg['canvas']['width'], cfg['canvas']['height']):
                raise ValueError('标注画布与源图像素不一致：'+image.name)
        if cfg.get('sceneDurationMs') != duration or cfg.get('sourceStartMs') != scene['startMs']:
            raise ValueError('标注与原口播场景时长不一致：'+annotation.name+'；请先核对，不要改动原标注来掩盖问题')
        if cfg.get('renderMode') != 'polygon_watercolor_groups':
            raise ValueError('本渲染器需要 polygon_watercolor_groups 标注')
        background = (project/cfg['backgroundImage']).resolve(strict=True)
        if not background.is_relative_to(project):
            raise ValueError('装饰底图必须位于项目中')
        with Image.open(background) as bg:
            bg.verify()
        elements = cfg['elements']
        if not elements or elements[0].get('type') != 'background' or elements[0]['reveal']['startMs'] != 0:
            raise ValueError('首个模块需要是从0开始出现的完整装饰背景')
        if sum(e.get('type') == 'background' for e in elements) != 1:
            raise ValueError('每页保留一个完整装饰底图模块')
        bg_end = elements[0]['reveal']['durationMs']
        last_start = bg_end
        ids = set()
        for e in elements:
            if not e.get('id') or e['id'] in ids:
                raise ValueError('模块id需要存在且唯一')
            ids.add(e['id'])
            if e.get('matte') not in {'paint', 'ink'}:
                raise ValueError('matte 只能是 paint 或 ink')
            if e.get('type') != 'background':
                if unillustrated.intersection(e.get('cueIndices', [])):
                    raise ValueError('不制作画面的口播被引用为出场模块：'+e['label'])
                if not e.get('polygons') and not e.get('cutouts'):
                    raise ValueError('内容模块需要真实多边形，不得仅保留矩形region')
                if e['reveal']['startMs'] < last_start:
                    raise ValueError('模块顺序与开始时间不一致：'+e['label'])
                last_start = e['reveal']['startMs']
            if e['reveal']['startMs']+e['reveal']['durationMs'] > duration-cfg.get('endingHoldMs', 500):
                raise ValueError('模块超出场景时间或未留完整画面停留：'+e['label'])
        configs.append(cfg)
        checks.append(dict(scene=scene['sceneId'], elements=len(elements), startMs=scene['startMs'], durationMs=duration))
    if plan.get('totalDurationMs') != previous_end:
        raise ValueError('总时长与场景时间轴不一致')
    audio = None
    if plan.get('sourceAudio'):
        audio = (project/plan['sourceAudio']).resolve(strict=True)
    return project, plan, configs, audio, checks


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    args = parser.parse_args()
    _, plan, _, audio, checks = load_project(args.project)
    print(json.dumps(dict(ok=True, scenes=checks, totalDurationMs=plan['totalDurationMs'], audioAvailable=audio is not None), ensure_ascii=False, indent=2))
