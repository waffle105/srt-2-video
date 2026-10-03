#!/usr/bin/env python3
"""Build a portable skill ZIP without the local runtime or generated projects."""
import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parent.parent


def package(output):
    output = Path(output).resolve()
    if output == ROOT or ROOT in output.parents:
        raise ValueError('分享包请保存到技能目录之外，避免重复打包')
    required = ['SKILL.md', 'scripts/prepare_env.py', 'scripts/render_video.py',
                'scripts/serve_preview.py', 'assets/preview.html']
    for name in required:
        if not (ROOT/name).is_file():
            raise FileNotFoundError(name)
    files = [ROOT/'SKILL.md']
    # Only distribution resources belong in the archive. Never traverse .venv.
    for folder, suffixes in [('agents', {'.yaml', '.yml'}), ('references', {'.md'}),
                             ('scripts', {'.py'}), ('assets', None)]:
        for path in (ROOT/folder).rglob('*'):
            relative = path.relative_to(ROOT)
            if any(part.startswith('.') or part == '__pycache__' for part in relative.parts):
                continue
            if path.is_symlink():
                raise ValueError(f'分享资源不能使用外部符号链接：{relative}')
            if path.is_file() and (suffixes is None or path.suffix in suffixes):
                files.append(path)
    files.sort(key=lambda path: path.relative_to(ROOT).as_posix())
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, 'x', compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for path in files:
            archive.write(path, (Path(ROOT.name)/path.relative_to(ROOT)).as_posix())
    with ZipFile(output) as archive:
        if archive.testzip() is not None:
            raise ValueError('分享包完整性校验失败')
    return dict(output=str(output), files=len(files),
                sourceBytes=sum(path.stat().st_size for path in files),
                archiveBytes=output.stat().st_size)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='技能目录外的 ZIP 保存路径；不覆盖已有文件')
    args = parser.parse_args()
    print(json.dumps(package(args.output), ensure_ascii=False, indent=2))
