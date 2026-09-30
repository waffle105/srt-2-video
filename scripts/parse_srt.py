#!/usr/bin/env python3
"""Parse SRT, classify visual narration roles, and suggest continuous scene coverage.

Original cue text and absolute times remain available. Pure closing or greeting
cues are excluded from illustration text while their spoken time is retained.
Mixed cues require agent semantic review before image generation.
Use --output to write UTF-8 JSON without shell redirection.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from narration_roles import classify_cues

_TIME = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")


def _to_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms.ljust(3, "0"))


def parse_srt(text: str) -> list[dict]:
    """把 SRT 文本解析成字幕条列表。容忍多余空行、BOM、逗号/点毫秒分隔。"""
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", text.strip())
    cues: list[dict] = []
    for block in blocks:
        lines = [ln for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue
        # 找到含时间轴的行
        time_line_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if time_line_idx is None:
            continue
        times = _TIME.findall(lines[time_line_idx])
        if len(times) < 2:
            continue
        start = _to_ms(*times[0])
        end = _to_ms(*times[1])
        body = " ".join(lines[time_line_idx + 1:]).strip()
        if end <= start:
            raise ValueError('字幕结束需要晚于开始')
        cues.append({
            "index": int(lines[0].strip()) if lines[0].strip().isdigit() else len(cues) + 1,
            "startMs": start,
            "endMs": end,
            "durMs": max(0, end - start),
            "text": body,
        })
    return classify_cues(cues)


def group_scenes(cues: list[dict], target_sec: float, min_sec: float, max_sec: float) -> list[dict]:
    """
    按目标时长把连续字幕聚成场景：累积到 target 附近就断一幕，
    但不小于 min、不大于 max（超过 max 强制断幕）。
    """
    scenes: list[dict] = []
    bucket: list[dict] = []
    target_ms, min_ms, max_ms = target_sec * 1000, min_sec * 1000, max_sec * 1000

    def flush() -> None:
        if not bucket:
            return
        start = bucket[0]["startMs"]
        end = bucket[-1]["endMs"]
        scenes.append({
            "sceneIndex": len(scenes) + 1,
            "startMs": start,
            "endMs": end,
            "sceneDurationMs": max(0, end - start),
            "cueRange": [bucket[0]["index"], bucket[-1]["index"]],
            "text": " ".join(c.get("visualText", c["text"]) for c in bucket).strip(),
            "visualCueIndices": [c["index"] for c in bucket if c.get("makeVisual", True)],
        })
        bucket.clear()

    for cue in cues:
        if not cue.get('makeVisual', True):
            continue
        # 若把这条并进当前幕会超过 max，先断幕（避免出现超长幕）
        if bucket:
            span_with = cue["endMs"] - bucket[0]["startMs"]
            if span_with > max_ms:
                flush()
        bucket.append(cue)
        span = bucket[-1]["endMs"] - bucket[0]["startMs"]
        # 达到目标且不短于 min 即断幕
        if span >= target_ms and span >= min_ms:
            flush()
    flush()
    # Page coverage includes unillustrated greetings, gaps and closing narration.
    # Their words are not inserted into page text or any new scene.
    for i, scene in enumerate(scenes):
        if i == 0:
            scene['startMs'] = 0
        scene['endMs'] = scenes[i+1]['startMs'] if i+1 < len(scenes) else max(c['endMs'] for c in cues)
        scene['sceneDurationMs'] = scene['endMs']-scene['startMs']
    return scenes


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="SRT 解析 + 分镜建议")
    p.add_argument("srt", help="字幕文件路径 (.srt)")
    p.add_argument("--target-sec", type=float, default=30.0, help="每幕目标口播秒数（默认 30）")
    p.add_argument("--min-sec", type=float, default=25.0, help="每幕最短秒数（默认 25）")
    p.add_argument("--max-sec", type=float, default=35.0, help="每幕最长秒数（默认 35）")
    p.add_argument('--output', type=Path, help='Write UTF-8 JSON directly to this path')
    args = p.parse_args(argv)

    try:
        raw = Path(args.srt).read_text(encoding="utf-8-sig")
    except OSError as e:
        print(f"[err] 无法读取字幕: {e}", file=sys.stderr)
        return 1

    try:
        cues = parse_srt(raw)
    except ValueError as exc:
        print('[err] '+str(exc), file=sys.stderr)
        return 1
    if not cues:
        print("[err] 未解析到任何字幕条，请检查 SRT 格式", file=sys.stderr)
        return 1
    scenes = group_scenes(cues, args.target_sec, args.min_sec, args.max_sec)

    total_ms = max(c['endMs'] for c in cues)
    print(f"字幕条: {len(cues)}  总时长: {total_ms/1000:.1f}s  建议场景: {len(scenes)}", file=sys.stderr)
    for s in scenes:
        print(f"  幕{s['sceneIndex']:>2}  {s['startMs']/1000:6.1f}-{s['endMs']/1000:6.1f}s "
              f"({s['sceneDurationMs']/1000:4.1f}s, 字幕{s['cueRange'][0]}-{s['cueRange'][1]}): "
              f"{s['text'][:40]}", file=sys.stderr)

    result = dict(cues=cues, scenes=scenes, totalDurationMs=total_ms,
                  unillustratedCueIndices=[c['index'] for c in cues if not c['makeVisual']],
                  audioExcludedCueIndices=[],
                  semanticReviewCueIndices=[c['index'] for c in cues if c['needsSemanticReview']])
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print('OUTPUT='+str(args.output))
    else:
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
