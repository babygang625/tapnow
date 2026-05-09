# Reference-Dependent Image Generation 真实分布报告

> ## ⚠️ 已过时 (2026-05-09 下午)
>
> Embedding 法表现不如 LLM（41% disagree，绝大多数 LLM 更准）。
> Kai 用 LLM 全量标发现 PM taxonomy 漏了 I11 叙事/创作驱动（占 13%）。
> **新报告**：`evals/output/ref_intent_v1/scenario_diagnosis.md`（用 Kai 的 LLM 框架，生成中）
>
> 本报告保留作为 embedding 路径的方法论基准。

> 生成: 2026-05-09 15:19  ·  扫: 最近 14 天 / **7596** 条 conversation 的 first_query
> 模型: gemini-embedding-001 (3072 dim)  ·  分类法: PM 11 类 + non_reference (multi-label)

> **校准阈值**（基于 PM 100 条 anchor 距离分布）:
> - HIGH (稳定归类): top_score ≥ 0.857
> - LOW  (找不到家): top_score < 0.818
> - Multi-label: top2/top1 ≥ 0.97

---

## TL;DR

**1. PM 10 类没漏意图**
   - 4470/7596 (59%) query 落入 reference-dependent 伞类
   - 其中 🟢 高置信 134 (3%) / 🟡 中置信 736 (16%) / 🔴 找不到家 3600 (81%)

**2. 2763/4470 (62%) query 是 multi-label**
   一条 query 同时贴近 2-3 个 intent (典型: '主体一致' + '多图合成' 共现)

**3. 真实分布跟 PM 草案 image-edit 设计差距大** (见 §1)

---

## 1. 各 intent 命中分布（含 multi-label）

### 1.1 Primary intent 分布

| Intent | 中文标签 | Primary 命中 | 占比 |
|---|---|---|---|
| `series_storyboard_extension` | 系列图/分镜延展 | 1524 | 34.1% |
| `subject_consistent_generation` | 主体一致性生成 | 847 | 18.9% |
| `image_understanding_prompt_reverse` | 纯理解/提示词反推 | 629 | 14.1% |
| `multi_reference_composition` | 多图合成 | 318 | 7.1% |
| `local_image_edit` | 局部改图 | 284 | 6.4% |
| `style_color_lighting_transfer` | 风格/颜色/光影迁移 | 228 | 5.1% |
| `repair_enhancement` | 修复增强 | 170 | 3.8% |
| `background_scene_replacement` | 背景/场景替换 | 169 | 3.8% |
| `composition_resize_layout` | 构图/尺寸/版式重排 | 163 | 3.6% |
| `variant_expansion` | 变体扩展 | 138 | 3.1% |
| `non_reference` | 非 reference 任务 | 3126 | 41.2% (of total) |

### 1.2 Multi-label：每个 intent 至少作为 primary 或 secondary 命中

| Intent | 中文标签 | 至少命中数 | 占 reference 流量 |
|---|---|---|---|
| `series_storyboard_extension` | 系列图/分镜延展 | 2292 | 51.3% |
| `subject_consistent_generation` | 主体一致性生成 | 1795 | 40.2% |
| `multi_reference_composition` | 多图合成 | 1205 | 27.0% |
| `image_understanding_prompt_reverse` | 纯理解/提示词反推 | 1113 | 24.9% |
| `local_image_edit` | 局部改图 | 633 | 14.2% |
| `style_color_lighting_transfer` | 风格/颜色/光影迁移 | 626 | 14.0% |
| `background_scene_replacement` | 背景/场景替换 | 581 | 13.0% |
| `variant_expansion` | 变体扩展 | 479 | 10.7% |
| `composition_resize_layout` | 构图/尺寸/版式重排 | 440 | 9.8% |
| `repair_enhancement` | 修复增强 | 370 | 8.3% |

### 1.3 Multi-label 共现 (top-1 + top-2 组合频次)

| 共现 intent 对 | 频次 |
|---|---|
| non_reference + 系列图/分镜延展 | 1097 |
| 系列图/分镜延展 + 主体一致性生成 | 769 |
| 纯理解/提示词反推 + non_reference | 724 |
| 多图合成 + 主体一致性生成 | 566 |
| non_reference + 变体扩展 | 520 |
| non_reference + 主体一致性生成 | 465 |
| 多图合成 + 系列图/分镜延展 | 394 |
| 纯理解/提示词反推 + 系列图/分镜延展 | 308 |
| 多图合成 + non_reference | 208 |
| 背景/场景替换 + 局部改图 | 195 |
| 局部改图 + 主体一致性生成 | 180 |
| 纯理解/提示词反推 + 主体一致性生成 | 180 |
| 纯理解/提示词反推 + 变体扩展 | 153 |
| 纯理解/提示词反推 + 风格/颜色/光影迁移 | 148 |
| 纯理解/提示词反推 + 多图合成 | 147 |

## 2. 「找不到家」query 列表（n=3600)

top_score < 0.818（比跨类距离都低）→ PM 类别可能漏的方向

**1.** [`30f90e65`, primary=`series_storyboard_extension` score=0.639]
  Query: Generate a story based on this premise:  

   

"Set in the universe of The Boys; specifically, the Amazon TV adaptation. Setting: Billy Butcher's basement, hideout of The Boys. During the events of Season 1-- or an alternate retelling of it. Annie January, AKA Starlight, defects from The Seven much

**2.** [`0b7b0d64`, primary=`variant_expansion` score=0.641]
  Query: help me with smiliar story line with different actors

**3.** [`16a77a03`, primary=`series_storyboard_extension` score=0.644]
  Query: # 15-Page PPT: Raymond Loewy – Shell Logo ## Slide 1: Title Page Title: Raymond Loewy & The Iconic Shell Logo Subtitle: A Revolution in Corporate Identity Design Visual: Shell classic logo + Raymond Loewy portrait Design: Clean, minimalist, high contrast  ---  ## Slide 2: Table of Contents 1. Introd

**4.** [`34e00b19`, primary=`subject_consistent_generation` score=0.646]
  Query: Jaise hi wo lalten ko ragarta hai, ek funny sa jin (genie) nikalta hai.

👉 Dialogue (Genie):
“Main hoon tumhara dost jin! 3 wishes milengi 😎”

**5.** [`175e00c5`, primary=`series_storyboard_extension` score=0.650]
  Query: VIDEO: Customer Journey met PersonaFlow (±1 minuut)

🎥 Scene 1 – Ontdekking (0–8 sec)

Beeld: Persoon zoekt hotel op laptop/telefoon
Voice-over:

Een gast zoekt online naar een hotelervaring die perfect bij hem past.

Wat gebeurt met CRM:

PersonaFlow verzamelt zoekgedrag en voorkeuren

AI analyseer

**6.** [`36d3ee62`, primary=`multi_reference_composition` score=0.652]
  Query: A colorful 3D cartoon-style animated kitchen scene. A muscular anthropomorphic grilled steak with angry facial expression stands on a kitchen floor, facing a single arrogant sausage character with a smug face and crossed arms.

The sausage looks confident and slightly cocky. The steak is visibly fru

**7.** [`233dc9f0`, primary=`subject_consistent_generation` score=0.653]
  Query: beautiful girl at the beach with a bikini lying on the sand and comes a wave which wets her hair

**8.** [`228d0af0`, primary=`subject_consistent_generation` score=0.653]
  Query: Anime girl in an "A" costume

**9.** [`28fa7f51`, primary=`series_storyboard_extension` score=0.657]
  Query: Here’s a cinematic anime-style war scene script—fast, dramatic, and visual like something you’d see in a high-budget anime:

Title: IRON SKY: LAST STAND

EXT. BURNING CITY – NIGHT

A shattered skyline. Buildings crumble. Flames roar. The sky glows red from explosions.

SFX: Distant artillery. Jets s

**10.** [`0817dd47`, primary=`series_storyboard_extension` score=0.657]
  Query: I like your eyes: Eu gosto dos seus olhos.

Capitulo 1: A fuga...

Ele então corre e a professora pega o telefone e fala:

-Ele saiu... Fique de olho nele...

Então a cena corta para o protagonista. Ele está correndo e mostra ele pensando:

-Finalmente... Não aguentava mais aquela professora hahaha.

**11.** [`0964e9c8`, primary=`multi_reference_composition` score=0.659]
  Query: I want to look at images where the person feels pulled apart by the space around them. Help me find film frames with that kind of loneliness.

**12.** [`2b66b8e6`, primary=`multi_reference_composition` score=0.659]
  Query: I want to look at images where the person feels pulled apart by the space around them. Help me find film frames with that kind of loneliness.

**13.** [`315f0d40`, primary=`multi_reference_composition` score=0.659]
  Query: I want to look at images where the person feels pulled apart by the space around them. Help me find film frames with that kind of loneliness.

**14.** [`277038ea`, primary=`subject_consistent_generation` score=0.660]
  Query: A cinematic sci-fi book cover titled “Echoes of What He Breaks”. A tall young man named Jesus Sanchez stands on a glass balcony high above a futuristic megacity. He has pale skin, sharp facial features, and dark messy hair styled in a modern starboy aesthetic. He wears minimalist black luxury clothi

**15.** [`3442c0d8`, primary=`series_storyboard_extension` score=0.661]
  Query: Develop a cinematic advertising campaign for a futuristic luxury energy drink brand called PYNK inspired by Formula 1 and high-performance racing culture. Create a full creative campaign brief including the campaign concept, visual direction, storyboard scenes, ad concepts, product shots, social med

**16.** [`162ed92d`, primary=`series_storyboard_extension` score=0.662]
  Query: {{node_id:image-32323091-4752-4353-8d40-cd4a3997f49f}} The plane begins to fly down and land on the icy runway. As the engines stop, Dmitri looks out the window as snow whirls in front of the base {{node_id:image-82c291b8-16b5-4e8c-8d58-1114a0858717}}. The men leave the plane {{node_id:image-c2f7f5c

**17.** [`2a7c606c`, primary=`series_storyboard_extension` score=0.662]
  Query: Here’s a scene-by-scene breakdown for a “Did You Know?” viral YouTube Short (30–60 seconds) designed for fast hooks, changing visuals, and looping replay value.
Let’s use one concrete example ("Did you know bananas are berries but strawberries aren’t?"), but you can apply this exact format to any sh

**18.** [`2394cc64`, primary=`series_storyboard_extension` score=0.662]
  Query: But then..... The mechanical arms retract... Freedom at last? Never... Her nightgown? Ripped off, Boddy stretched out taught in a tight "I" pose and suddenly, 4 massive pink fluffy car wash rollers emerge. 1 from the ceiling, 1 at the end of the bed near the feet, and 2 either side of the bed for th

**19.** [`32e168e2`, primary=`series_storyboard_extension` score=0.663]
  Query: 그가 리볼버를 꺼내서 쏘는 장면

**20.** [`0a8951f9`, primary=`subject_consistent_generation` score=0.664]
  Query: woman removes her dress, stays in her sexy black thong (she wears no top under her clothes) and keeps walking towards the water slowly (doesn't show face)

**21.** [`35c4773a`, primary=`image_understanding_prompt_reverse` score=0.668]
  Query: 当时的男性知识分子，着装既保持着传统，也吸收了西式风格。考虑到张连需要掩护其地下党领导者和学生运动领袖的身份，他的日常穿着大概率会融入当时的主流社会，以低调、普通为主要原则。因此，他当年的日常穿着很可能是一套典型的“民国知识分子风格”：

上衣：春秋季节很可能是阴丹士林布（一种色泽光靛蓝的棉布）的长衫、当时最流行的中山装或是三个口袋的学生装。其中中山装在当时的泉州、厦门一带已从城镇流行至农村，是最常见且不突兀的衣着。从事秘密工作时，不排除会换上便于行动的黑色对襟衫或深色“夜行衣”。有回忆提到他晚年衣着随便“夏天汗衫短裤”，可见他在日常生活中不拘小节的风格。

裤子：可以搭配长衫，也可与中山装或

**22.** [`2865c74b`, primary=`series_storyboard_extension` score=0.668]
  Query: We have the woman, the vending machine, and the ocean setting established. What should be the climactic moment where these elements converge?

**23.** [`239d5077`, primary=`series_storyboard_extension` score=0.669]
  Query: 🎬 "The Tiny Cloud Who Couldn't Rain"

Style: Pixar 3D animation — soft volumetric lighting, subsurface scattering on characters, lush saturated colors, expressive oversized eyes

📋 SCENE-BY-SCENE BREAKDOWN (60 seconds)

[0:00–0:08] — ESTABLISHING SHOT Wide aerial view of a bright blue sky filled wit

**24.** [`34c5cf58`, primary=`series_storyboard_extension` score=0.669]
  Query: A 2D hand-drawn animated scene in a simple cartoon style, inspired by historical illustration. French soldiers from the Franco-Prussian War are marching slowly along a rural dirt road toward a small village. They wear historically accurate 1870 French uniforms: dark blue coats, red trousers, red-and

**25.** [`1c397ab3`, primary=`image_understanding_prompt_reverse` score=0.669]
  Query: Here is the visual design for the cool and modern opening video. I've combined the Asiatur logo with an elegant background featuring subtle Islamic geometric patterns and a blurred architectural silhouette to reflect the Hajj and Umrah travel industry. This composition serves as the key frame for th

**26.** [`09817c8b`, primary=`multi_reference_composition` score=0.670]
  Query: A side-profile photograph of two young blonde women running hand-in-hand from right to left, captured in mid-stride. The woman on the left, leading the way, wears a blue denim jacket over a charcoal grey tank top and dark blue jeans, her hair swept back by motion. The second woman on the right, bein

**27.** [`1f433fad`, primary=`series_storyboard_extension` score=0.671]
  Query: Cold rain. Not romantic—relentless.

A black car idles outside Eidolon University.

Inside, LEON HALE scrolls through messages:

Board meeting confirmed.

Dean expects your speech.

Don’t embarrass the family.

He locks his phone. Expression unreadable.

Outside, a girl bikes through the storm—chain

**28.** [`0b2484be`, primary=`series_storyboard_extension` score=0.671]
  Query: these  are my personas. I want to make a comicbook  Their mission is to observe humans on earth. but they get tricket by us bcause they dont understand small things stupid things we human do. they are very cleaver knows what the creatror is. have met all the profets . They are very inteligent beens 

**29.** [`13e43362`, primary=`series_storyboard_extension` score=0.671]
  Query: Haute qualité, clair, cinématographique she have high heels she beats a businessman  with several highkicks  in the face delivered in very quick succession causing him to fall to the floor the businessman 's finishing literally ko ed .The businessman face is dark red blood  is dripping from his nois

**30.** [`3741495f`, primary=`style_color_lighting_transfer` score=0.671]
  Query: ⏱️ [0:00 – 0:04 | HOOK – Relatable Problem] Visual: Close-up of Malaysian Chinese girl (Jojo) squinting under harsh bright light while using phone Voiceover (Manglish): “Wah, why your light so bright until sakit mata?” On-Screen Text: “Too Bright ≠ Better 👀” ⏱️ [0:04 – 0:08 | INTRO – Authority] Visu

…还有 3570 条

## 3. Borderline 候选（multi-label 但 primary score 不高，建议 LLM 精判）

共 **2737** 条。前 15 条:

**1.** [`0b7b0d64`] `variant_expansion` (0.641)
  + `series_storyboard_extension`(0.633)
  Query: help me with smiliar story line with different actors

**2.** [`16a77a03`] `series_storyboard_extension` (0.644)
  + `variant_expansion`(0.632), `subject_consistent_generation`(0.628)
  Query: # 15-Page PPT: Raymond Loewy – Shell Logo ## Slide 1: Title Page Title: Raymond Loewy & The Iconic Shell Logo Subtitle: A Revolution in Corporate Identity Design Visual: Shell classic logo + Raymond L

**3.** [`34e00b19`] `subject_consistent_generation` (0.646)
  + `series_storyboard_extension`(0.642)
  Query: Jaise hi wo lalten ko ragarta hai, ek funny sa jin (genie) nikalta hai.

👉 Dialogue (Genie):
“Main hoon tumhara dost jin! 3 wishes milengi 😎”

**4.** [`36d3ee62`] `multi_reference_composition` (0.652)
  + `series_storyboard_extension`(0.650), `subject_consistent_generation`(0.649)
  Query: A colorful 3D cartoon-style animated kitchen scene. A muscular anthropomorphic grilled steak with angry facial expression stands on a kitchen floor, facing a single arrogant sausage character with a s

**5.** [`233dc9f0`] `subject_consistent_generation` (0.653)
  + `multi_reference_composition`(0.646), `background_scene_replacement`(0.640)
  Query: beautiful girl at the beach with a bikini lying on the sand and comes a wave which wets her hair

**6.** [`228d0af0`] `subject_consistent_generation` (0.653)
  + `image_understanding_prompt_reverse`(0.639)
  Query: Anime girl in an "A" costume

**7.** [`0964e9c8`] `multi_reference_composition` (0.659)
  + `image_understanding_prompt_reverse`(0.657), `series_storyboard_extension`(0.652)
  Query: I want to look at images where the person feels pulled apart by the space around them. Help me find film frames with that kind of loneliness.

**8.** [`2b66b8e6`] `multi_reference_composition` (0.659)
  + `image_understanding_prompt_reverse`(0.657), `series_storyboard_extension`(0.652)
  Query: I want to look at images where the person feels pulled apart by the space around them. Help me find film frames with that kind of loneliness.

**9.** [`315f0d40`] `multi_reference_composition` (0.659)
  + `image_understanding_prompt_reverse`(0.657), `series_storyboard_extension`(0.652)
  Query: I want to look at images where the person feels pulled apart by the space around them. Help me find film frames with that kind of loneliness.

**10.** [`277038ea`] `subject_consistent_generation` (0.660)
  + `multi_reference_composition`(0.657), `background_scene_replacement`(0.640)
  Query: A cinematic sci-fi book cover titled “Echoes of What He Breaks”. A tall young man named Jesus Sanchez stands on a glass balcony high above a futuristic megacity. He has pale skin, sharp facial feature

**11.** [`162ed92d`] `series_storyboard_extension` (0.662)
  + `background_scene_replacement`(0.654), `multi_reference_composition`(0.647)
  Query: {{node_id:image-32323091-4752-4353-8d40-cd4a3997f49f}} The plane begins to fly down and land on the icy runway. As the engines stop, Dmitri looks out the window as snow whirls in front of the base {{n

**12.** [`0a8951f9`] `subject_consistent_generation` (0.664)
  + `local_image_edit`(0.653), `background_scene_replacement`(0.650)
  Query: woman removes her dress, stays in her sexy black thong (she wears no top under her clothes) and keeps walking towards the water slowly (doesn't show face)

**13.** [`239d5077`] `series_storyboard_extension` (0.669)
  + `style_color_lighting_transfer`(0.649)
  Query: 🎬 "The Tiny Cloud Who Couldn't Rain"

Style: Pixar 3D animation — soft volumetric lighting, subsurface scattering on characters, lush saturated colors, expressive oversized eyes

📋 SCENE-BY-SCENE BREA

**14.** [`34c5cf58`] `series_storyboard_extension` (0.669)
  + `subject_consistent_generation`(0.656)
  Query: A 2D hand-drawn animated scene in a simple cartoon style, inspired by historical illustration. French soldiers from the Franco-Prussian War are marching slowly along a rural dirt road toward a small v

**15.** [`1c397ab3`] `image_understanding_prompt_reverse` (0.669)
  + `variant_expansion`(0.663), `background_scene_replacement`(0.663)
  Query: Here is the visual design for the cool and modern opening video. I've combined the Asiatur logo with an elegant background featuring subtle Islamic geometric patterns and a blurred architectural silho

## 4. 各 intent 真实 query 样例（每类 3 条高置信）

### 主体一致性生成 (subject_consistent_generation)

- [0.878] 参考这个画风生成人物主角，这个主角可以改变一些发型或者衣服
- [0.859] 参考图片样式，生成新角色。超写实质感。
三视图，背景是涂鸦感的斑驳背景 让角色的双手打开。从头到脚都得出现在图中。

### 构图/尺寸/版式重排 (composition_resize_layout)

- [0.869] 把这个图片换成16：9的尺寸
- [0.859] 我要把这个图片阔成9：16的

### 系列图/分镜延展 (series_storyboard_extension)

- [0.889] 基于这张图帮我生成5格不同组镜头，要有空间延展性，故事有延展性趣味性
- [0.887] 根据四张图片生成分镜
- [0.887] 基于这张图帮我生成20格不同组镜头，要有空间延展性，故事延展性

### 局部改图 (local_image_edit)

- [0.887] 将图一的鞋子替换成图二的，注意不要改变鞋子款式和细节
- [0.873] 帮我把右边两个大头人物换成左边男性人物，其他不变
- [0.872] 把图一人物的服装换成图二的服装人脸保持不变

### 纯理解/提示词反推 (image_understanding_prompt_reverse)

- [0.910] 分析这张图，拆分不同元素，分析风格、结构等等
- [0.903] 帮我分析一下这个图是什么风格
- [0.900] 帮我分析一下这张图片的风格

### 多图合成 (multi_reference_composition)

- [0.880] 把第一张里的人物和第二张里的人物按照第三张图片生成合照，拒绝塑料感假脸。

画质：真实单反自拍，自然色彩，柔和光影，轻微颗粒感，真实照片质感，无AI瑕疵。
- [0.878] 把图1的人物放到图二的场景中，比例2比3，色调自然干净通透

### 修复增强 (repair_enhancement)

- [0.894] 把照片变清晰，人物变清晰，文字不做变化
- [0.891] 把这张图片变清晰
- [0.889] 请把这张图片变得清晰，现在看起来太糊了！版型细节颜色完全不变，只需要把图片变得高清。

### 背景/场景替换 (background_scene_replacement)

- [0.890] 给这张图换一个合适的背景
- [0.881] 将画面中心的蓝色产品的背景换为白色纯净背景图
- [0.876] 还有人物以及动作都保持不变，不可以有任何的变化，只换背景

### 风格/颜色/光影迁移 (style_color_lighting_transfer)

- [0.894] 将第一张图改成地二张图的风格，并配上合适的颜色
- [0.893] 帮我优化一下这张图的光影质感，不要改变图中的造型风格。
- [0.885] 增强画面质感，增强光影，调整色调，整体要偏冷色调，干净些
