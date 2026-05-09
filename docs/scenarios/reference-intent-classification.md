# Reference-Dependent Image Generation 意图打标 + PM Taxonomy 完备性检验

> 生成时间: 2026-05-09 14:51  ·  扫描范围: 最近 14 天 / **7566** 条 conversation 的 first_query  ·  分类法: PM 11 类 + non_reference + ambiguous (距离阈值)  ·  模型: gemini-embedding-001 (3072 dim)

## TL;DR — PM Taxonomy 完备性

1. **4450/7566 (58.8%) query 落入 reference-dependent 伞类**，剩下 3116 条是 non_reference（纯讨论 / 查询 / 无参考新建）

2. **PM 10 类覆盖**:
   - 🟢 高置信归类（top_score ≥ 0.55）: **4450** (100% of reference queries)
   - 🟡 中置信归类（0.45 ≤ top_score < 0.55）: **0** (0%)
   - 🔴 低置信「找不到家」（top_score < 0.45）: **0** (0%) ← PM 类别可能漏了的方向

3. **6089/7566 (80.5%) borderline**（top1 跟 top2 距离差 < 0.03），建议 LLM 二审

4. **置信度分数分布（is_reference 子集，n=4450）**：
   - p10 = 0.732
   - p50 = 0.784
   - p90 = 0.835
   - max = 0.910

## 各 intent 命中分布

| Intent | 中文标签 | 命中数 | 占比 |
|---|---|---|---|
| `series_storyboard_extension` | 系列图/分镜延展 | 1520 | 34.2% |
| `subject_consistent_generation` | 主体一致性生成 | 840 | 18.9% |
| `image_understanding_prompt_reverse` | 纯理解/提示词反推 | 629 | 14.1% |
| `multi_reference_composition` | 多图合成 | 314 | 7.1% |
| `local_image_edit` | 局部改图 | 283 | 6.4% |
| `style_color_lighting_transfer` | 风格/颜色/光影迁移 | 228 | 5.1% |
| `background_scene_replacement` | 背景/场景替换 | 169 | 3.8% |
| `repair_enhancement` | 修复增强 | 168 | 3.8% |
| `composition_resize_layout` | 构图/尺寸/版式重排 | 163 | 3.7% |
| `variant_expansion` | 变体扩展 | 136 | 3.1% |
| `non_reference` | 不属于 reference 任务 | 3116 | 41.2% |

## ⭐ PM Taxonomy 完备性检验

如果某条 query 的 top_score 很低，意味着它**不像 PM 列出的任何 anchor**——
要么它是真的不属于 reference 任务（应该被分到 non_reference 但 anchor 不够），
要么 PM 的 10 个类别**漏了一个真实存在的意图方向**。

### 🔴 「找不到家」query 列表（top_score < 0.45, n=0）

这是给 PM 看的——逐条评估「这条 query 真的不是 reference 任务，还是说我的 10 类漏了？」


## 🟡 Borderline 候选（top1-top2 距离差小）

共 **6089** 条，建议 LLM 精判。前 20 条:

**1.** [16a77a03, margin=0.000] `series_storyboard_extension` (0.644) vs `non_reference` (0.644)

  Query: # 15-Page PPT: Raymond Loewy – Shell Logo ## Slide 1: Title Page Title: Raymond Loewy & The Iconic Shell Logo Subtitle: A Revolution in Corporate Identity Design Visual: Shell classic logo + Raymond L

**2.** [2a1e3d32, margin=0.000] `subject_consistent_generation` (0.777) vs `multi_reference_composition` (0.777)

  Query: 我今天想生成一张海报，我相依一个苗家头饰的美女作为整个海报的主题，左侧下方为伦勃朗内功，有右侧上方为暗调，有明显的明暗对比，然后右上竖版排列白色书法字体的蛊毒圣女，头饰是苗族风格及其精细华丽的银质苗族头冠。眼生冷冽，含红色唇色，冷白皮，整体冷色调。9：16海报，先给我丰富提示词我们来修改

**3.** [129e6c88, margin=0.000] `background_scene_replacement` (0.782) vs `style_color_lighting_transfer` (0.782)

  Query: 帮我优化这段描述：这是一张手机散热器的产品图，帮我在这张图片的基础上增加六角形的雪花纷飞的形态，并伴随一定的场景虚化，增加散热器制冷的冰冷感，雪花不遮挡散热器主体

**4.** [27d50eda, margin=0.000] `multi_reference_composition` (0.677) vs `series_storyboard_extension` (0.677)

  Query: "A high-budget, cinematic music video for a Nigerian Afropop group. The scene features three distinct performers representing Earth, Fire, and Water. Set in a futuristic Lagos 'Afropunk' cityscape at 

**5.** [0eba5868, margin=0.000] `background_scene_replacement` (0.765) vs `non_reference` (0.765)

  Query: 我想塑造一个背景，用于双手剑武者舞剑时的衬托背景，有什么建议

**6.** [1f268beb, margin=0.000] `multi_reference_composition` (0.728) vs `subject_consistent_generation` (0.728)

  Query: Have the Couple and their childer walking leisurely through their back garden looking at each other lovingly the video should be 10 seconds long with some bird noises and wind russeling through trees 

**7.** [2383131b, margin=0.000] `subject_consistent_generation` (0.733) vs `series_storyboard_extension` (0.733)

  Query: 超清电影质感，丝滑流畅慢镜头，极致柔缓舞蹈动态，舞者身姿窈窕舒展，腰背轻盈挺拔，抬手云袖婉转流转，手臂线条柔美舒展，侧身旋腰轻转体态，脚尖轻点缓步移步，脖颈微扬、眉眼含韵，发丝随舞姿轻轻拂动，裙摆随转身自然层层漾开，衣袂翻飞弧度优雅灵动，肢体舒展柔美且动作连贯细腻，体态松弛有神，舞姿温婉又有风骨，肢体韵律感十足，动作轻柔舒缓不僵硬，光影柔和勾勒身体曲线，氛围感唯美治愈，镜头跟随舞姿轻柔运镜，每一帧

**8.** [2e973fb1, margin=0.000] `multi_reference_composition` (0.756) vs `background_scene_replacement` (0.756)

  Query: 一张写实风格中式幡产品摄影图，纯黑色背景，专业级影棚布光。透视和视角以参考{{file_ref:f9bb3599-169d-4914-84b9-f7b5bb15115c}} 为基准，幡风格和造型参考{{file_ref:f9bb3599-169d-4914-84b9-f7b5bb15115c}} ；幡的立杆结构是：底座雕刻有中式传统花纹和镂空花纹，上面镶嵌有阳绿色的翡翠贴片和一些金丝包边，立杆的中

**9.** [250973ab, margin=0.000] `image_understanding_prompt_reverse` (0.772) vs `non_reference` (0.772)

  Query: 根据{{node_id:image-c7af6d6b-2bec-4ac1-b5b9-45b8533c9837}} 浣熊，{{node_id:image-d5d6c489-b6b9-4935-9321-1971764ac58b}} 小白，{{node_id:image-3835661b-2068-49b0-a812-781962eec13d}} {{node_id:c77168ef-eb41-440

**10.** [0c06a6e7, margin=0.000] `multi_reference_composition` (0.766) vs `non_reference` (0.766)

  Query: 用im2帮我生成一张赛博朋克2077主题的海报，要高级感，符合主题调性，所有使用元素都来自主题相关，周围留白，9比16竖版

**11.** [2c85c49d, margin=0.000] `composition_resize_layout` (0.839) vs `local_image_edit` (0.839)

  Query: 把这张图改成正立面 其它不变

**12.** [2d1e9e97, margin=0.000] `multi_reference_composition` (0.812) vs `subject_consistent_generation` (0.811)

  Query: 我想要生成一张静帧，构图参考{{node_id:image-22d8d08e-1259-4909-bf53-4c1322d266a8}} ，场景参考{{node_id:image-755e9036-3498-405c-9b28-f9a161ff0235}} ，产品参考{{node_id:image-083f713e-b0e6-455c-babf-ef983882c826}} 。产品上的黄色覆盖程度

**13.** [32148dd5, margin=0.000] `subject_consistent_generation` (0.763) vs `series_storyboard_extension` (0.763)

  Query: 这张‘变成花’的生成图片很有意思，我们可以怎么通过进一步编辑，让这个转化过程更有叙事张力？

**14.** [070573c2, margin=0.000] `subject_consistent_generation` (0.835) vs `image_understanding_prompt_reverse` (0.835)

  Query: 参照提供的参考图提供一下角色立绘图的生成提示词模板。

**15.** [2f5fbf09, margin=0.000] `series_storyboard_extension` (0.793) vs `subject_consistent_generation` (0.793)

  Query: 根据这句话，生成一个电商设计图，要求美观高级，精致，简洁温馨我们是情感陪伴机器人。slogan：不能常回家，就找心忆康康。

——为家人提供守护与陪伴的具身智能机器人

性能设定：健康管理、积极陪伴、全屋随行、安全看护。图片中要体现出这句话

**16.** [18af5e68, margin=0.000] `style_color_lighting_transfer` (0.789) vs `non_reference` (0.789)

  Query: 根据参考图设计一张清晨城市公园氛围图

**17.** [28f207c8, margin=0.000] `non_reference` (0.697) vs `series_storyboard_extension` (0.697)

  Query: Create a 2-minute cinematic startup pitch video for an AI healthcare product called “MedKnow” with the slogan “Right Pill, Right Time.”

Style should feel like a premium Apple or Samsung commercial mi

**18.** [3111b407, margin=0.000] `multi_reference_composition` (0.780) vs `composition_resize_layout` (0.780)

  Query: 设计一张4:3海报，文字信息是：一城双序，快慢相宜 。要求高级有设计感，凸显文字，融入城市山水背景

**19.** [19632f14, margin=0.000] `variant_expansion` (0.758) vs `local_image_edit` (0.758)

  Query: 参考{{node_id:image-96368cf9-fbaa-44e6-b222-e259c8b27d21}}中的露营椅的细节，将{{node_id:image-e3fe31db-2b42-49bb-b09d-277e16dcf8fd}} 和{{node_id:image-47b3339e-6139-4fc8-a37d-9e33fc526c10}} 中的露营椅进行同步的调整尤其是左侧的网袋和右面

**20.** [24b35c4b, margin=0.000] `image_understanding_prompt_reverse` (0.795) vs `non_reference` (0.795)

  Query: 根据输入的文章内容，提取核心主题与内容要点，生成一张信息图

要求如下：

信息图的风格为卡通手绘风格。

加入少量简洁的卡通元素、图标或人物画像，增强趣味性和视觉记忆， 加入的元素与文字内容相契合。

所有插入的图像元素都是手绘风格，不插入任何写实风格的图像元素。

信息图中的文字也必须使用手绘风格。

信息精简，突出关键词与核心概念，多留白，有高级的设计感。

信息图中的语种和输入的语种保持一

## 后续动作

1. **PM review 上面 30 条「找不到家」query**：
   - 如果 ≥ 50% 真的是 reference 任务但不属于 10 类 → 加新 intent
   - 如果 ≥ 50% 不是 reference 任务 → 给 non_reference 多加 anchor

2. **跑 LLM 精判 borderline**：
   ```bash
   python reference_intent/method_llm.py --input borderline.jsonl
   ```

3. **校准阈值**：
   现 HIGH=0.55 / LOW=0.45 是初值。看上面分数分布 p10 / p50 决定调整。
