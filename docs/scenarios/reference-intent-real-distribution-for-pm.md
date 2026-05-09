# Reference-Dependent Image Generation 真实分布（给 PM）

> ## ⚠️ 已过时 (2026-05-09 下午)
>
> 这份报告基于 **Gemini embedding** 分类，后续验证发现 embedding 法表现不如 LLM:
>
> - LLM 试跑 100 条，**41% 跟 embedding 不一致**，且具体看几乎都是 LLM 更准
> - Kai 用 LLM 全量标的同期数据 (`agent-eval_from_kai/docs/11-scenario-diagnosis-and-iteration.md`) 发现 **PM taxonomy 漏了 I11 叙事/创作驱动**（占 13%），embedding 没识别出来
> - Embedding 局限：
>   1. PM anchor 每类只有 10 条教科书 query，不足以定义 robust centroid
>   2. 真实 query 长、口语、英中混杂——跟 anchor 的"理想形式"差距大
>   3. 长 prompt 含多意图时 embedding 取平均后语义糊
>   4. 3072 维下绝对距离被压平，80% query 是 borderline
>
> **新报告**：用 Kai 的 LLM 全量标框架（gemini-3.1-flash-lite）跑 14 天数据，跟他 7 天结果对照——产出在 `evals/output/ref_intent_v1/scenario_diagnosis.md`（生成中）。
>
> **以下分布数据保留作为 embedding 法基准对照，但不要当作真实分布的最终结论**。

---

> 数据：最近 14 天 7596 条 conversation 的 first_query
> 方法：Gemini-embedding-001 (3072 维) + PM 11 类 anchor (PM 草案 06-reference-intent-taxonomy.md)
> 模型：multi-label 分类（一条 query 可同时归到多个 intent）

---

## TL;DR

**3 件事 PM 该立刻知道**：

1. ✅ **你的 11 类没漏**——所有 query 都能归到 11 类 + non_reference 之内，**伞类设计完备**
2. ⚠️ **真实流量分布跟你 case 草案设计的差距大**——你 case 1（多图合成 4K）+ case 2（局部改图）覆盖的流量 < 14%；头部需求是**分镜延展**和**主体一致性**
3. ⚠️ **62% query 是 multi-label**——PM 类别之间天然有重叠，单标签强行归类会丢信息

---

## 1. 真实流量分布（vs 你的草案设计）

| Rank | Intent | 真实占比 | PM 草案有 case 吗 | 你 草案两条 fixture（multi_ref + local_edit） 设计针对的吗 |
|---|---|---|---|---|
| 1 | **分镜延展** (I08) | **34.1%** | ✅ I08 有定义 | ❌ |
| 2 | **主体一致性** (I03) | **18.9%** | ✅ I03 有定义 | ❌ |
| 3 | 纯理解 (I10) | 14.1% | ✅ I10 有定义 | ❌ |
| 4 | 多图合成 (I02) | 7.1% | ✅ I02 + 草案 case ✓ | ✅ (`image_composition_two_refs_banana_pro_4x`) |
| 5 | 局部改图 (I01) | 6.4% | ✅ I01 + 草案 case ✓ | ✅ (`image_revision_style_color_single_ref`) |
| 6 | 风格迁移 (I04) | 5.1% | ✅ | ❌ |
| 7 | 修复增强 (I09) | 3.8% | ✅ | ❌ |
| 8 | 背景替换 (I05) | 3.8% | ✅ | ❌ |
| 9 | 构图重排 (I06) | 3.6% | ✅ | ❌ |
| 10 | 变体扩展 (I07) | 3.1% | ✅ | ❌ |

> 数据来自 4470 条被识别为 reference-dependent 的 query；剩 41% 是 non_reference（纯讨论 / 查询 / 无参考新建）。

**直接观察**：

- 你的 standard_case_drafts.md 里 草案两条 fixture（multi_ref + local_edit） 覆盖的真实流量 ≈ 13.5% (6.4% + 7.1%)
- **未被 case 覆盖的 86.5%** 大头是分镜（34%）和主体一致（19%）—— 加起来 53% 流量
- 现有标注口径如果只评 "image-edit"，会**漏过半数真实 image 任务**

**建议优先级**：

1. **P0**：补 I08（分镜延展）+ I03（主体一致）的 case 草案 — 覆盖 53% 流量
2. **P1**：补 I10（纯理解）case — 14% 流量，且评估重点跟生图完全不同（不该过早调 gen_image）
3. **P2**：现有 草案两条 fixture（multi_ref + local_edit） 保留作为局部改图 / 多图合成的 reference

---

## 2. Multi-label 现象（PM 类别有重叠）

**62% reference query 同时贴近多个 intent**。这不是分类器问题，是真实需求复合。

### 高频共现 top-10

| Intent 对 | 共现频次 | 解读 |
|---|---|---|
| 系列图 + 主体一致 | 769 | 天然共现：分镜本来就要保持主体 |
| 多图合成 + 主体一致 | 566 | 天然共现：合成时要保持每个主体 |
| 多图合成 + 系列图 | 394 | "用这几张做一组分镜" |
| 局部改图 + 主体一致 | 180 | "改这张但人不能变" |
| **背景替换 + 局部改图** | 195 | ⚠️ PM 类别边界模糊 |
| 纯理解 + 系列图 | 308 | "先理解这张再扩展" |
| 纯理解 + 主体一致 | 180 | "保持人物的同时分析风格" |
| 纯理解 + 变体扩展 | 153 | "先看图再生成几版" |
| 纯理解 + 风格迁移 | 148 | "分析+换风格" |
| 纯理解 + 多图合成 | 147 | "先看再合成" |

### 边界模糊带（top 共现 inside reference）

```
背景替换 ⟷ 局部改图   "换背景但保持主体" 既算改背景也算局部改
多图合成 ⟷ 主体一致   合成本来就需要主体一致
系列图   ⟷ 主体一致   分镜要求保持主体
```

**给 PM 的建议**：

1. **承认重叠**——评估时**允许 multi-label**（一条 query 可贴 2 个 intent 标签），不要强行单标签
2. **每对边界模糊带**写一段说明：什么情况下应该被同时归到 A+B（不是 A 或 B）
3. **失败模式定义按 multi-label 来**——比如"主体一致 + 多图合成"的失败 = "未保持每个主体"，跟单纯"主体一致"的失败定义不同

---

## 3. non_reference 的 41% 是什么

3126 条 query 被分到 non_reference。包含：

- **纯讨论 / 头脑风暴**："我想做母婴电商，给我建议"
- **画布查询**："你能做什么"、"我画布上有什么"
- **完全从零生图**（无 reference）："生成一张科幻夜景"
- **视频任务**（不在 image taxonomy 范围内）
- **PPT 大纲 / 文案**（用户在创作但不是图任务）

**给 PM 的建议**：

如果 image-edit 评估只关心 reference-dependent 流量，**这 41% 应该提前过滤掉**——不该污染分母。

---

## 4. 11 个 intent 的样本举例

报告完整版含每类 3 条真实 query 样例。你可以直接看：
[`docs/scenarios/reference-intent-classification.md` § 4](./reference-intent-classification.md#4)

---

## 5. PM 下一步

按 ROI 排序：

1. **优先补 I08（分镜延展）+ I03（主体一致）的 case 草案** — 覆盖 53% 流量但没 case
2. **写 multi-label 标注口径** — 现有 SCHEMA.yaml 是单标签，需要扩
3. **更新 standard_case_drafts.md 第二节**——明确"草案两条 fixture（multi_ref + local_edit） 只覆盖 13.5% 流量，分镜 / 主体一致 case 待补"
4. **重新评估 evaluation 优先级**：
   - 当前 OSM 把所有 reference 都当 image-edit 评 → 需要拆 → 每个 intent 单独评

---

## 附录：方法论说明

- **Anchor 自校验 98/100**——PM 在草案里给的 100 条经典 query 中 98 条能被自己的 intent 识别（说明 embedding 法对 PM 类别学习良好）
- **HIGH/LOW 阈值是 data-driven**——不是拍脑袋，用 PM anchor 内部距离分布算出来
- **未来扩 query 量级到 50w+ 也支持**——embedding 缓存 + ADB cache 已就位

数据 / 代码：
- [`reference_intent/taxonomy.py`](../../reference_intent/taxonomy.py) - 11 类 + 100 anchor
- [`reference_intent/method_embedding.py`](../../reference_intent/method_embedding.py) - Gemini embed 流程
- [`reference_intent/pipeline.py`](../../reference_intent/pipeline.py) - 主入口
- [`docs/scenarios/reference-intent-classification.md`](./reference-intent-classification.md) - 完整技术报告
