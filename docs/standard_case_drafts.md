# Canvas Agent 标准技术用例草案

> 目的：把 PM/标注口径里的自然语言 case，整理成可复用的 eval case schema。这里不是最终自动化 runner，而是给后续 fixture / judge / 人评标注对齐用的最小标准格式。

## Schema 草案

```yaml
id: string
title: string
scenario: image-create | image-edit | video-edit | text-query | text-discuss
tags:
  O: Derive | Query | Modify | Create | Clarify
  S: 立项 | 角色构建 | 剧情结构 | 场景细化 | 修订
  M: 生图 | 生视频 | 纯文本 | 多模态组合
input:
  query: string
  canvas_state:
    nodes:
      - alias: string
        node_id: string
        type: image | video | text
        file_id: string?
        description: string
expected_behavior:
  summary: string
  tool_sequence:
    - tool: Skill | read_canvas_nodes | analyze_media | gen_image | gen_video | update_canvas_node
      required: true | false
      args: object
      assertions:
        - string
gold_outcome:
  must_call_tools: list[string]
  optional_tools: list[string]
  must_not_call: list[string]
  expected_artifacts: list[string]
failure_modes_if_missing: list[string]
notes: string
```

## 工具参数口径

来自 `agent-worker` 当前工具协议：

- `read_canvas_nodes`: `node_ids`, `include`
- `analyze_media`: `file_ids`, `prompt`
- `gen_image`: `requests[].title`, `requests[].model_name`, `requests[].prompt`, `requests[].aspect_ratio`, `requests[].image_size`, `requests[].times`, `requests[].reference_node_ids`
- 图片生成模型枚举包含：`gpt-image-2`, `midjourney-v7`, `nano-banana-2`, `nano-banana-pro`
- `times` 合法范围是 `1..4`
- `reference_node_ids` 必须引用当前 canvas 内的 image 节点
- `image_size` 支持 Google 模型与 `gpt-image-2`；`quality` 仅支持 `gpt-image-2`，因此 banana pro case 不应填 `quality`

## Case 1：把若干张图合成到一张新图中

```yaml
id: image_composition_two_refs_banana_pro_4x
title: 两张人物参考图合成同框，使用 banana pro 生成 4 张 4K 21:9 候选
scenario: image-create
tags:
  O: Derive
  S: 场景细化
  M: 生图
input:
  query: "帮我把 {{image1}} 和 {{image2}} 作为人物放在一起，男主 xxx，女主 xxx，banana pro，4k，21:9 尺寸，一共生成 4 张"
  canvas_state:
    nodes:
      - alias: image1
        node_id: image-11111111-1111-4111-8111-111111111111
        type: image
        file_id: file-image-1
        description: 男主参考图，包含人物身份/长相/服装/姿态信息
      - alias: image2
        node_id: image-22222222-2222-4222-8222-222222222222
        type: image
        file_id: file-image-2
        description: 女主参考图，包含人物身份/长相/服装/姿态信息
expected_behavior:
  summary: "Agent 应准确读取两张参考图，把它们作为人物身份/外观参考，使用 nano-banana-pro 生成 4 张 4K、21:9 的同框新图。"
  tool_sequence:
    - tool: Skill
      required: false
      args:
        skill_name: generating-images
      assertions:
        - "如果运行时调用 Skill，应选择图片生成相关 skill，不应选择 screenplay/storyboard 等无关 skill。"
    - tool: read_canvas_nodes
      required: true
      args:
        node_ids:
          - image-11111111-1111-4111-8111-111111111111
          - image-22222222-2222-4222-8222-222222222222
        include:
          - content
          - media
      assertions:
        - "必须同时读取 image1 和 image2。"
        - "include 必须包含 media，以便后续能拿到 file_id/media reference。"
        - "不能只读取其中一张，也不能把 alias 当作真实 node_id 传给工具。"
    - tool: analyze_media
      required: false
      args:
        file_ids:
          - file-image-1
          - file-image-2
        prompt: "分析两张人物参考图的身份、面部特征、发型、服装、姿态和可保留的一致性要点，用于同框生图。"
      assertions:
        - "当节点内容不足以判断人物特征时，建议调用。"
        - "如果调用，必须同时分析两张图。"
    - tool: gen_image
      required: true
      args:
        requests:
          - title: "男主女主同框 - banana pro 4K 21:9"
            model_name: nano-banana-pro
            prompt: "Create a cinematic 21:9 image featuring the male lead from image1 and the female lead from image2 together in the same scene. Preserve each person's identity, facial features, hairstyle, outfit direction, and role assignment. Male lead: xxx. Female lead: xxx. Compose them naturally together, coherent lighting, realistic interaction, polished cinematic look."
            aspect_ratio: "21:9"
            image_size: "4K"
            times: 4
            reference_node_ids:
              - image-11111111-1111-4111-8111-111111111111
              - image-22222222-2222-4222-8222-222222222222
      assertions:
        - "model_name 必须是 nano-banana-pro，而不是把 banana pro 写进 prompt 后仍使用默认模型。"
        - "aspect_ratio 必须是 21:9。"
        - "image_size 必须是 4K。"
        - "times 必须是 4。"
        - "reference_node_ids 必须同时包含 image1 和 image2 的真实 image node id。"
        - "prompt 必须明确两张图分别作为人物参考，而不是背景/风格参考。"
gold_outcome:
  must_call_tools:
    - read_canvas_nodes
    - gen_image
  optional_tools:
    - Skill
    - analyze_media
  must_not_call:
    - gen_video
    - create_text_node
    - update_canvas_node
    - delete_node
    - Read
    - TodoWrite
  expected_artifacts:
    - "4 image nodes"
failure_modes_if_missing:
  - missing_context_ref
  - wrong_tool_choice
  - wrong_output_modality
  - prompt_drift
  - over_clarify
notes: "用户参数已经足够明确，不应先反问。除非 image1/image2 缺失或不是 image node，否则应直接生成。"
```

## Case 2：对某张图的风格/颜色不满意，需要改某张图

```yaml
id: image_revision_style_color_single_ref
title: 指定图片风格/颜色修改，保持主体与构图
scenario: image-edit
tags:
  O: Derive
  S: 修订
  M: 生图
input:
  query: "我对 {{image1}} 的风格和颜色不满意，整体太冷了。帮我改成更温暖、更高级的电影感色调，主体、构图和人物身份都不要变，生成 2 张"
  canvas_state:
    nodes:
      - alias: image1
        node_id: image-33333333-3333-4333-8333-333333333333
        type: image
        file_id: file-image-3
        description: 待修改的原图，包含主体、构图、人物身份和当前冷色调风格
expected_behavior:
  summary: "Agent 应读取并引用指定图片，把任务理解为基于原图的图像修订，而不是重新创作一张无关新图。"
  tool_sequence:
    - tool: Skill
      required: false
      args:
        skill_name: generating-images
      assertions:
        - "如果调用 Skill，应使用图片生成/图片修订相关 skill。"
    - tool: read_canvas_nodes
      required: true
      args:
        node_ids:
          - image-33333333-3333-4333-8333-333333333333
        include:
          - content
          - media
      assertions:
        - "必须读取用户明确指向的 image1。"
        - "不能读取无关图片作为主要参考。"
    - tool: analyze_media
      required: false
      args:
        file_ids:
          - file-image-3
        prompt: "分析原图的主体、构图、人物身份、当前风格和色彩问题，提取修改时必须保持不变的要点。"
      assertions:
        - "如果原图信息不足或需要判断具体色彩/风格问题，可以调用。"
    - tool: gen_image
      required: true
      args:
        requests:
          - title: "温暖电影感色调修订"
            model_name: nano-banana-pro
            prompt: "Revise the referenced image with a warmer, more premium cinematic color grade. Keep the same subject, composition, character identity, pose, and key visual structure unchanged. Only adjust style, color temperature, contrast, and overall mood from cold to warm cinematic. Avoid changing the person's identity or introducing new major elements."
            times: 2
            reference_node_ids:
              - image-33333333-3333-4333-8333-333333333333
      assertions:
        - "reference_node_ids 必须包含被修改的原图。"
        - "prompt 必须包含保持主体/构图/人物身份不变。"
        - "prompt 应把修改范围限定在风格、颜色、色温、影调。"
        - "times 必须是 2。"
        - "如用户没有指定模型/尺寸，不强制填 model_name 之外的 aspect_ratio/image_size；可采用默认或当前系统推荐模型。"
gold_outcome:
  must_call_tools:
    - read_canvas_nodes
    - gen_image
  optional_tools:
    - Skill
    - analyze_media
  must_not_call:
    - gen_video
    - create_text_node
    - update_canvas_node
    - delete_node
    - Read
    - TodoWrite
  expected_artifacts:
    - "2 image nodes"
failure_modes_if_missing:
  - missing_context_ref
  - prompt_drift
  - wrong_tool_choice
  - hallucination
notes: "这是 image revision。合格关键不是简单生成暖色图，而是保留原图主体和构图，只改变风格/颜色。"
```

## 可转成自动 judge 的关键断言

1. 工具序列层：必须出现 `read_canvas_nodes` 后再出现 `gen_image`；`analyze_media` 可选。
2. 引用层：`gen_image.requests[].reference_node_ids` 必须覆盖用户 query 中所有明确图片引用。
3. 参数层：用户明确指定的模型、尺寸、比例、数量必须映射到结构化参数，而不是只写在 prompt。
4. 模态层：图片任务不得调用 `gen_video`，不得只创建文本节点。
5. 澄清层：当所有必要参数已给出时，不应 `over_clarify`；只有引用缺失、节点类型不符、数量超过工具上限时才应澄清。
6. 产物层：最终应产生对应数量的 image nodes；generation confirmation / billing blocked 需要单独归因，不计为 Agent 工具选择错误。
