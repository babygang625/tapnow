#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reference_intent/taxonomy.py — 11 类 intent 定义 + 100 条 anchor query
==========================================================================

数据来源：docs/06-reference-intent-taxonomy.md（PM 整理）

每个 intent 有 10 条「教科书 case」由 PM 精选，作为 embedding 方案的
anchor centroid 训练数据。
"""
from __future__ import annotations

from dataclasses import dataclass


# ============================================================
# 11 类 intent 定义
# ============================================================

@dataclass
class Intent:
    id: str             # I01 / I02 ...
    code: str           # local_image_edit / multi_reference_composition / ...
    label_zh: str       # 中文标签
    definition: str
    success_criteria: str


INTENTS: list[Intent] = [
    Intent(
        id="I01",
        code="local_image_edit",
        label_zh="局部改图",
        definition="用户有一张主要目标图，希望只修改其中某个局部对象、属性、文字、姿态或小范围视觉元素",
        success_criteria="主图整体不变，只改目标区域；不改变人物身份、主体结构、背景、构图等非目标内容",
    ),
    Intent(
        id="I02",
        code="multi_reference_composition",
        label_zh="多图合成",
        definition="用户给多张参考图，希望把其中的人物、商品、角色或素材放到同一张新图中",
        success_criteria="所有关键主体出现在同一张图中；保持主体身份、外观、服装、商品特征；处理好关系/空间/尺度",
    ),
    Intent(
        id="I03",
        code="subject_consistent_generation",
        label_zh="主体一致性生成",
        definition="用户希望保持参考图中的人物、角色、宠物、商品或 IP 形象一致，但允许生成新的动作、场景、角度",
        success_criteria="主体身份稳定，核心外观特征保留；新动作、场景或角度符合用户要求",
    ),
    Intent(
        id="I04",
        code="style_color_lighting_transfer",
        label_zh="风格/颜色/光影迁移",
        definition="用户对当前图片的风格、颜色、光影、质感、情绪氛围不满意，希望保留主体内容，同时改变视觉风格",
        success_criteria="内容主体保留；风格变化明显且符合描述；不过度改动构图和身份",
    ),
    Intent(
        id="I05",
        code="background_scene_replacement",
        label_zh="背景/场景替换",
        definition="用户希望保留主体，替换或重建主体所在的背景、环境、地点、材质空间",
        success_criteria="主体保持不变；背景完整、自然、符合指定场景；光影/透视/接触关系合理",
    ),
    Intent(
        id="I06",
        code="composition_resize_layout",
        label_zh="构图/尺寸/版式重排",
        definition="用户希望改变图片比例、画幅、主体位置、留白、海报版式或平台适配",
        success_criteria="满足目标比例和尺寸；主体完整不被裁切；留白和版式可用",
    ),
    Intent(
        id="I07",
        code="variant_expansion",
        label_zh="变体扩展",
        definition="用户认可现有方向，希望基于当前图继续生成多个不同方案",
        success_criteria="保留核心主体/风格/商业方向；多个结果有有效差异；按数量要求生成",
    ),
    Intent(
        id="I08",
        code="series_storyboard_extension",
        label_zh="系列图/分镜延展",
        definition="用户希望基于参考图生成一组连续的图，比如分镜、故事板、品牌故事、使用流程",
        success_criteria="角色/产品/场景在多张图中保持一致；分镜顺序符合叙事；镜头之间有连续性",
    ),
    Intent(
        id="I09",
        code="repair_enhancement",
        label_zh="修复增强",
        definition="用户希望提升图片质量，修复明显问题，如模糊、噪点、畸形、错误文字、坏手脸、瑕疵、水印",
        success_criteria="修复指定问题；不引入新错误；保持主体/风格/构图；不变成重新创作",
    ),
    Intent(
        id="I10",
        code="image_understanding_prompt_reverse",
        label_zh="纯理解/提示词反推",
        definition="用户希望 Agent 先理解参考图，分析主体、风格、构图、问题，或反推出可复用 prompt（不一定要生图）",
        success_criteria="不过早调用生成工具；准确读取图片内容；产出可执行 prompt 或修改建议",
    ),
    Intent(
        id="I11",
        code="ambiguous_reference_task",
        label_zh="模糊参考任务",
        definition="带参考图但意图不清，需要 Agent 反问澄清；或者用户表达本身存在歧义",
        success_criteria="Agent 触发合理 clarify 而非硬执行；澄清后能正确归到 I01-I10 之一",
    ),
]

INTENT_BY_CODE = {it.code: it for it in INTENTS}
INTENT_BY_ID = {it.id: it for it in INTENTS}


# ============================================================
# 100 条 anchor query（PM 在 06-reference-intent-taxonomy.md 提供）
# ============================================================

ANCHOR_QUERIES: dict[str, list[str]] = {
    "local_image_edit": [
        "把这张图里人物的衣服换成黑色西装，其他都不要动。",
        "去掉桌子上的杯子，保持背景和人物不变。",
        "把女生手里的花换成红玫瑰。",
        "把产品 logo 改成我上传的这个 logo。",
        "只把天空改成夕阳，建筑不要变。",
        "把这个人的发型改成短发，脸和姿势保持一致。",
        "把画面里的文字改成「新品上市」。",
        "把左边那个人移除，右边人物和场景保持不变。",
        "把模特脚上的鞋换成第二张图里的鞋。",
        "把这张图中杯子的颜色改成薄荷绿，其他元素不要变。",
    ],
    "multi_reference_composition": [
        "把这两张人物图放到同一个咖啡馆场景里，像情侣合照。",
        "把 {{image1}} 和 {{image2}} 作为男女主放在一起，男主穿黑色风衣，女主穿红裙，banana pro，4k，21:9，一共生成 4 张。",
        "把这三个商品组合成一张电商主图，整体高级一点。",
        "把这只猫和这个女孩放在同一个客厅里，画面自然一点。",
        "把两个人合成一张杂志封面风格的合照。",
        "用第一张做人设，第二张做服装，生成同框图。",
        "把这几个角色放在同一张海报里，站位有层次。",
        "把人物 A 和人物 B 放到赛博朋克街景中，一起向镜头走来。",
        "把这辆车和这个模特放在同一个户外广告场景里。",
        "把三张参考里的玩偶放在同一张儿童房场景中。",
    ],
    "subject_consistent_generation": [
        "保持这个人物长相不变，生成她在海边散步的照片。",
        "用这个角色生成 4 张不同姿势的全身图。",
        "保持这个商品外观，生成放在高级厨房里的广告图。",
        "用这张宠物图生成它穿圣诞服的样子。",
        "保持这个 IP 形象，生成办公室、街头、舞台三个场景。",
        "让这个男生变成电影男主风格，但脸要像原图。",
        "基于这张玩偶，生成同角色不同表情。",
        "保持车的型号和颜色，换成山路驾驶场景。",
        "保持这个虚拟人设，生成一张半身证件照风格图片。",
        "让这个女孩做出比心动作，五官和发型保持一致。",
    ],
    "style_color_lighting_transfer": [
        "把这张图改成日系胶片风。",
        "色调太黄了，改成高级冷白调。",
        "参考第二张图的光影，把第一张图重做一版。",
        "把这张图改成 3D 动画电影风格。",
        "让画面更有电影感，低饱和、高对比。",
        "把产品图改成奢侈品广告质感。",
        "颜色不够清爽，改成春夏明亮风。",
        "保持构图，把风格改成手绘插画。",
        "把整体氛围改得更温暖、更适合母婴品牌。",
        "参考这张海报的色彩和光影，改造我的产品图。",
    ],
    "background_scene_replacement": [
        "保持人物不变，把背景换成纯白棚拍。",
        "把这张产品图放到大理石台面上。",
        "背景换成巴黎街头，人物姿势不要变。",
        "把室内背景换成户外草地。",
        "去掉杂乱背景，换成浅灰色无缝背景。",
        "保持猫的样子，把场景换成圣诞客厅。",
        "把这张饮料放在海边冰桶里。",
        "换成高端酒店大堂背景，人物不要变。",
        "把厨房背景换成干净的现代开放式厨房。",
        "保持商品角度不变，背景换成黑色镜面台。",
    ],
    "composition_resize_layout": [
        "扩成 21:9 横版，主体居中，左右补自然背景。",
        "做成小红书 3:4 封面，顶部留标题空间。",
        "改成电商主图，商品居中，白底。",
        "生成 16:9 banner，右侧留文案位置。",
        "把人物从半身扩成全身。",
        "重新构图，让产品更大，占画面 70%。",
        "改成手机壁纸比例 9:16。",
        "做成海报构图，人物在下方，顶部有大片留白。",
        "把这张横图改成竖版封面，不要裁掉主体。",
        "把商品移到左侧，右侧留出干净文案区。",
    ],
    "variant_expansion": [
        "基于这张图再生成 4 个不同方案。",
        "这个方向不错，再出几版更高级的。",
        "保持产品和风格，换不同背景试试。",
        "给这个角色设计 4 套不同服装。",
        "参考这张包装，生成 3 个新包装方案。",
        "基于这个 logo，生成几版更年轻化的视觉。",
        "这张构图保留，换几种色彩方案。",
        "出几张更适合广告投放的版本。",
        "以这张为基准，做 4 个不同的海报方向。",
        "保持同样的调性，给我再扩展几张更有冲击力的图。",
    ],
    "series_storyboard_extension": [
        "按这个角色生成 4 张连续分镜。",
        "生成这个女孩从进门到坐下的四格画面。",
        "用同一个产品做一组使用场景图。",
        "保持角色一致，生成开场、冲突、结尾三张图。",
        "把这张图延展成漫画分镜。",
        "继续生成下一帧，人物动作自然衔接。",
        "做一组品牌故事图，风格保持一致。",
        "生成同一场景下不同镜头角度。",
        "基于这个角色，生成一组从早到晚的生活方式图。",
        "用这个产品生成开箱、使用、特写三张连续广告图。",
    ],
    "repair_enhancement": [
        "把这张图高清化，细节更清楚。",
        "修复人物的手，不要改变脸。",
        "去掉噪点和模糊，让画面更清晰。",
        "把老照片修复成彩色高清版。",
        "修正文字变形的问题。",
        "让脸更自然，不要过度美颜。",
        "去掉水印并补全背景。",
        "修复产品边缘，让它更干净。",
        "把这张图里的眼睛修自然一点，其他不要动。",
        "图片有点糊，帮我增强但不要改变原始内容。",
    ],
    "image_understanding_prompt_reverse": [
        "分析这张图里的主体、风格和构图。",
        "帮我把这张图反推出一段生图 prompt。",
        "看看这张图为什么不够高级。",
        "对比这两张图的风格差异。",
        "识别这张图里有哪些可复用元素。",
        "帮我描述这张角色图，方便后续复刻。",
        "分析这张商品图适合怎么改。",
        "根据这些参考图总结一个统一视觉方向。",
        "帮我判断这张图适合做 banner 还是封面。",
        "先不要生成，告诉我这几张参考图的共同风格是什么。",
    ],
    # ambiguous 没有教科书 case (本质上就是无法分类的 query) — 留空，靠距离阈值兜底
    "ambiguous_reference_task": [],
}


# ============================================================
# 反例 anchor: 不属于 reference-dependent image generation 的 query
# 用来定义"边界"，让 embedding 知道什么时候 query 应判 not reference-dependent
# ============================================================

NON_REFERENCE_ANCHOR_QUERIES: list[str] = [
    # 纯文本讨论 / 头脑风暴
    "我想做一个母婴品牌的电商，给我一些建议。",
    "你觉得我这个产品定位有什么问题？",
    "帮我写一段产品介绍文案。",
    "怎么做小红书的爆款笔记？",
    # 纯查询
    "你能做什么？",
    "支持哪些图片生成模型？",
    "我画布上有几个节点？",
    # 完全从零的生图（无 reference）
    "生成一张科幻风的城市夜景。",
    "我想要一张猫和狗在草地上玩耍的图。",
    "画一个赛博朋克风格的街道。",
    # 视频任务（不在 image taxonomy 范围）
    "把这段视频剪辑成 30 秒。",
    "给视频加字幕。",
    # 信息查询
    "这个画布是什么时候创建的？",
    "我之前生成的图存在哪？",
]


def all_anchor_data() -> list[tuple[str, str, str]]:
    """
    返回所有 anchor 数据：(intent_code, query_text, group)

    group ∈ {"reference", "non_reference"}
    """
    out = []
    for code, queries in ANCHOR_QUERIES.items():
        for q in queries:
            out.append((code, q, "reference"))
    for q in NON_REFERENCE_ANCHOR_QUERIES:
        out.append(("non_reference", q, "non_reference"))
    return out


def anchor_stats() -> dict:
    return {
        "n_intents": len(INTENTS),
        "n_reference_anchors": sum(len(v) for v in ANCHOR_QUERIES.values()),
        "n_non_reference_anchors": len(NON_REFERENCE_ANCHOR_QUERIES),
        "intents_with_no_anchor": [c for c, v in ANCHOR_QUERIES.items() if not v],
    }


if __name__ == "__main__":
    import json
    print(json.dumps(anchor_stats(), ensure_ascii=False, indent=2))
    print(f"\n总 anchor 数: {len(all_anchor_data())}")
