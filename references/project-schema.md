# 项目与标注数据

```text
项目目录/
  分镜方案.json
  字幕解析.json
  scene-01-主题.png
  scene-01-主题.annotation.json
  backgrounds/scene-01.png
  成片/
  制作记录/合成-时间戳/
```

SRT和音频可引用绝对路径，相对音频路径按项目目录解析。图片及同名标注位于项目根目录，装饰底图位于项目内，场景实际顺序以方案为准。字幕解析文件保留原文和语义复核结果。

## 分镜方案.json

```json
{
  "title": "项目标题",
  "sourceSrt": "口播稿.srt",
  "sourceAudio": "口播稿.mp3",
  "totalDurationMs": 8000,
  "unillustratedCueIndices": [3],
  "audioExcludedCueIndices": [],
  "scenes": [{
    "sceneId": "scene-01",
    "title": "申请材料",
    "cueRange": [1, 2],
    "visualCueIndices": [1, 2],
    "startMs": 0,
    "endMs": 8000,
    "sceneDurationMs": 8000,
    "imageFile": "scene-01-主题.png",
    "annotationFile": "scene-01-主题.annotation.json"
  }]
}
```

这里的第3条为保留声音的纯收尾，最后一页覆盖它的时间，但图片与内容模块不包含它。编号只是示例，实际按当前项目分类记录。

`unillustratedCueIndices` 是整条不入画的原字幕编号，不执行声音删除。混合句清理后的实质文案写入字幕解析文件的 `visualText`，原句 `text` 不变。`visualCueIndices` 只映射实质内容；`cueRange` 为源字幕检索范围，不表示其中所有文字均需画出来。

`audioExcludedCueIndices` 记录用户授权删除的原字幕声音，不是渲染器剪辑指令。删除后提供已处理的连续音轨与对齐字幕/方案，再合成。无音频设置 `sourceAudio: null`。

场景从0连续覆盖 `totalDurationMs`，包含开头、段间空隙和保留的收尾口播。原音频从0连续覆盖该时长。不要把“不画这句话”变成缩短 `totalDurationMs`。

## annotation.json

以下为结构示例，轮廓点必须根据真实源图创建，不能直接套用：

```json
{
  "sceneId": "scene-01",
  "canvas": {"width": 160, "height": 90},
  "storyBasis": "申请需提交的实质材料",
  "sourceStartMs": 0,
  "sceneDurationMs": 8000,
  "endingHoldMs": 500,
  "renderMode": "polygon_watercolor_groups",
  "backgroundColor": "#F6FBFF",
  "backgroundImage": "backgrounds/scene-01.png",
  "protectFutureForeground": true,
  "bloom": {"model": "polygon_watercolor", "feather": 0.055},
  "cues": [
    {"index": 1, "startMs": 0, "endMs": 3000, "text": "申请需要这些材料", "visualRole": "content", "makeVisual": true, "visualText": "申请需要这些材料"},
    {"index": 2, "startMs": 3000, "endMs": 6000, "text": "携带身份证和相关证明", "visualRole": "content", "makeVisual": true, "visualText": "携带身份证和相关证明"},
    {"index": 3, "startMs": 6000, "endMs": 8000, "text": "感谢大家观看", "visualRole": "closing", "makeVisual": false, "visualText": ""}
  ],
  "elements": [
    {
      "id": "decor", "label": "装饰环境", "sequence": 1,
      "narrativeRole": "铺好环境", "subtitle": "", "cueIndices": [],
      "type": "background", "matte": "paint",
      "region": {"x": 0, "y": 0, "width": 160, "height": 90},
      "polygons": [[[0,0],[159,0],[159,89],[0,89]]],
      "reveal": {"startMs": 0, "durationMs": 650, "seed": 1, "protectedRegions": []}
    },
    {
      "id": "main", "label": "材料图文组合", "sequence": 2,
      "narrativeRole": "解释材料", "subtitle": "携带身份证和相关证明", "cueIndices": [1,2],
      "type": "module", "matte": "paint",
      "region": {"x": 15, "y": 12, "width": 126, "height": 65},
      "polygons": [[[20,12],[135,12],[140,65],[118,76],[22,72],[15,34]]],
      "reveal": {"startMs": 800, "durationMs": 1500, "seed": 2, "protectedRegions": []}
    }
  ]
}
```

`cues` 的原文用于字幕联动和核对，不自动变成配图文字。`subtitle` 是模块对应的实质讲解摘要。每个非背景组合的 `cueIndices` 映射实际讲解台词；不应引用 `unillustratedCueIndices` 或页面中 `makeVisual: false` 的台词。

## 时间、轮廓与合成约束

- 包围盒含整数边界：`x ≤ px < x+width`，顶点在原图内，`canvas` 与实测尺寸一致。
- 唯一背景元素为序号1，从0出现、覆盖全幅，使用独立完整底图。保护未来内容时只限制前景，不裁去环境。
- `id` 唯一，`sequence` 连续；模块按叙事和开始时间排序，同时间允许并发。
- `sourceStartMs` 是页面绝对开始。`cues`、模块的开始/结束时间均为页面内相对时间。
- 场景时长与方案一致。模块结束不得超过 `sceneDurationMs-endingHoldMs`；核对编排，不能修改原时间掩盖问题。
- 每个元素必须明确 `matte: paint` 或 `matte: ink`；改标签名称不改变合成。背景固定为 `paint`。
- `polygons` 是多个闭合直线轮廓的点列表，不渲染边框。`region` 仅供包围盒与编辑，不能代替内容轮廓。
- 相邻内容轮廓允许共边或适度重叠，不能把“互不重叠、四周留缝”作为校验条件。共边宜复用同一组整数顶点；扩大轮廓后同步更新包围盒，并验证下一组文字或主体未提前出现。用户保存的接续边界优先。
- 用户明确选择曲线时可用 `cutouts`：每项包含 `path`（M/L/C/Z闭合命令）、`matte` 与 `edgeFeatherPx`。保持组合整体和边缘清晰。

数据检查只验证结构、几何、来源映射和时间。源图是否便于分割，以及是否出现感谢语、人工分隔线、遮罩断裂造成的额外缝隙或孤立拼块，必须对照实际图片完成语义与视觉检查。源图有意安排的自然空白可以保留，不等于遮罩缺口。
