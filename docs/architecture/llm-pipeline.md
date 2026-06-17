# 题库元数据 LLM 分析流水线方案

日期：2026-06-16

## 1. 背景与目标

当前题库导入流程已经具备知识点建议、难度评分和批量发布能力，但知识点拆分与难度打分仍偏 MVP：一次性让模型判断知识点和难度，容易出现泛化判断、证据不足、重复计分和低置信结果混入批量入库的问题。

本方案目标不是完全替代人工，而是通过强约束 LLM 流水线降低人工复核难度：

- 将复杂判断拆成多个小任务，充分利用强模型的题目理解、步骤拆解、隐含条件识别能力。
- 使用双模型协作：`deepseekv4pro` 做首轮结构化分析，`gpt5.5` 做复核、纠错和证据检查。
- 固定知识点角色和难度维度，减少自由发挥。
- 删除 `exam_position`，难度只评估题目内生属性。
- 让模型输出等级和证据，最终分数由后端 rubric 汇总。

## 2. 总体原则

1. 不让模型直接给最终总分。
2. 不让模型自由创造知识点。
3. 每个知识点必须绑定解题步骤或题干证据。
4. 每个难度维度必须有 evidence。
5. 不确定时允许输出 `uncertain`，禁止硬猜。
6. 同一证据不能在多个维度重复计分。
7. 低置信、模型冲突、证据不足的项进入人工复核。
8. 批量入库只允许 confirmed/skipped 或高置信且无冲突结果。

## 3. 双模型分工

### deepseekv4pro：首轮分析模型

负责结构化拆解：

- 抽取题目事实。
- 拆解解题路径。
- 初步映射知识点角色。
- 初步判断难度维度等级。

要求：输出必须严格 JSON，不给最终总分，不输出 taxonomy 外标签。

### gpt5.5：复核模型

负责二轮检查：

- 检查知识点是否越界。
- 检查核心知识点是否漏选。
- 检查角色是否合理。
- 检查难度维度 evidence 是否充分。
- 检查是否存在重复计分。
- 给出冲突项、低置信项和人工复核建议。

要求：不要重做整套分析，只审查首轮结果。

## 4. LLM 分析流水线

### Stage 1：题目事实抽取

只抽取题面事实，不判断知识点，不评分。

输出示例：

```json
{
  "question_goal": "求参数 a 的取值范围",
  "given_conditions": [
    "函数 f(x)=...",
    "对任意 x 恒成立"
  ],
  "required_result": "参数范围",
  "question_type": "fill_blank",
  "solution_objects": [
    "函数",
    "不等式",
    "参数"
  ],
  "explicit_constraints": [
    "x 的定义域为 ..."
  ],
  "implicit_constraints": [
    "需要关注端点取值"
  ],
  "uncertain_points": []
}
```

### Stage 2：解题路径拆解

只拆“必须经过的数学动作”，不直接贴知识点标签。

输出示例：

```json
{
  "steps": [
    {
      "step_id": 1,
      "action": "将恒成立问题转化为函数最值问题",
      "depends_on": ["恒成立", "最值"],
      "evidence": "题干要求对任意 x 成立"
    },
    {
      "step_id": 2,
      "action": "求导并判断函数单调性",
      "depends_on": ["导数", "单调性"],
      "evidence": "解析需要确定函数最值"
    },
    {
      "step_id": 3,
      "action": "根据临界点和端点比较最值",
      "depends_on": ["分类讨论", "端点"],
      "evidence": "参数影响临界点位置"
    }
  ],
  "minimal_solution_path": true,
  "alternative_methods": []
}
```

### Stage 3：知识点映射

模型只能从后端传入的 taxonomy 中选择知识点。知识点角色固定。

角色定义：

- `core`：本题主要考查点，不掌握无法解决题目。
- `tool`：解题中必须调用的工具性知识点。
- `auxiliary`：辅助知识点，参与解题但不是主要考查。
- `method`：方法型标签，如分类讨论、数形结合、构造法、换元法。
- `pitfall`：易错点，如忽略定义域、端点取等、隐含条件。

输出示例：

```json
{
  "primary_topic": "导数与函数单调性",
  "knowledge_points": [
    {
      "name": "导数与函数单调性",
      "role": "core",
      "confidence": 0.91,
      "evidence_step_ids": [2]
    },
    {
      "name": "恒成立与最值转化",
      "role": "tool",
      "confidence": 0.86,
      "evidence_step_ids": [1]
    },
    {
      "name": "参数分类讨论",
      "role": "auxiliary",
      "confidence": 0.78,
      "evidence_step_ids": [3]
    }
  ],
  "method_tags": [
    {
      "name": "分类讨论",
      "confidence": 0.82,
      "evidence_step_ids": [3]
    }
  ],
  "pitfall_tags": [
    {
      "name": "忽略定义域",
      "confidence": 0.7,
      "evidence": "题干含函数定义域限制"
    }
  ],
  "unmapped_steps": []
}
```

### Stage 4：难度维度判定

删除 `exam_position`。难度只使用题目内生维度。

建议维度：

| 维度 | 权重 | 说明 |
| --- | ---: | --- |
| `knowledge_span` | 15 | 知识点数量、核心知识点是否跨模块 |
| `reasoning_depth` | 20 | 必要推理链长度和层级 |
| `method_entry` | 15 | 解题入口是否直接，是否需要构造/换元/数形结合 |
| `condition_transform` | 15 | 条件转化为数学关系的复杂度 |
| `calculation_load` | 10 | 代数整理、符号复杂度、计算易错程度 |
| `case_analysis` | 10 | 是否需要分类讨论、参数范围、临界点分析 |
| `representation_switch` | 10 | 代数/图像/几何/向量/概率模型之间的切换 |
| `trap_density` | 5 | 定义域、端点、取等、隐含条件等易错陷阱 |

输出示例：

```json
{
  "difficulty_dimensions": {
    "knowledge_span": {
      "level": "main_plus_tool",
      "evidence": "核心为导数单调性，同时需要恒成立与最值转化",
      "confidence": 0.86
    },
    "reasoning_depth": {
      "level": "three_to_four_steps",
      "evidence": "需要转化恒成立、求导、判断单调性、比较端点与临界点",
      "confidence": 0.84
    },
    "method_entry": {
      "level": "constructive",
      "evidence": "需要主动将恒成立转化为最值问题",
      "confidence": 0.82
    },
    "condition_transform": {
      "level": "multi_step",
      "evidence": "文字条件需转化为函数最值约束",
      "confidence": 0.8
    },
    "calculation_load": {
      "level": "medium",
      "evidence": "包含求导和代数整理，但没有长链复杂计算",
      "confidence": 0.75
    },
    "case_analysis": {
      "level": "parameter_interval",
      "evidence": "参数影响临界点位置，需要讨论范围",
      "confidence": 0.83
    },
    "representation_switch": {
      "level": "single_form",
      "evidence": "主要在函数代数表达中处理，无明显图像/几何切换",
      "confidence": 0.78
    },
    "trap_density": {
      "level": "definition_domain",
      "evidence": "存在定义域或端点条件需要关注",
      "confidence": 0.72
    }
  }
}
```

### Stage 5：复核与冲突检测

`gpt5.5` 只审查 `deepseekv4pro` 输出。

复核输出：

```json
{
  "accepted": false,
  "issues": [
    {
      "field": "knowledge_points[2]",
      "severity": "medium",
      "type": "weak_evidence",
      "message": "参数分类讨论证据不足，题干只出现参数但未体现分段讨论",
      "suggested_action": "downgrade_to_auxiliary_or_remove"
    },
    {
      "field": "difficulty_dimensions.case_analysis",
      "severity": "high",
      "type": "duplicate_or_overstated",
      "message": "case_analysis 与 condition_transform 使用同一证据，可能重复加分",
      "suggested_action": "reduce_level"
    }
  ],
  "final_confidence": 0.74,
  "requires_human_review": true
}
```

## 5. 后端汇总规则

后端负责将维度等级映射为分数。

模型输出不包含最终总分，后端执行：

1. 校验 JSON schema。
2. 校验知识点是否存在于 taxonomy。
3. 校验 role 是否在枚举内。
4. 校验每个知识点是否有 evidence。
5. 校验每个难度维度是否有 level 和 evidence。
6. 按 rubric version 汇总分数。
7. 根据双模型复核结果决定 `metadata_status`。

建议状态：

- `confirmed`：人工确认。
- `suggested`：模型建议，证据充分，无严重冲突。
- `needs_review`：模型冲突、低置信、证据不足。
- `skipped`：人工决定跳过元数据。
- `failed`：分类失败。

批量发布策略：

- `confirmed/skipped`：允许。
- `suggested`：仅高置信、无 high severity issue 时允许。
- `needs_review/failed`：不允许批量发布。

## 6. Prompt 约束模板

### 通用硬约束

```text
你必须严格输出 JSON，不要 Markdown，不要解释性段落。
不得输出给定 taxonomy 之外的知识点。
不得直接给最终难度总分。
不确定时输出 uncertain，不要猜测。
每个知识点必须引用 evidence_step_ids 或题干证据。
每个难度维度必须给出 level、evidence、confidence。
同一证据不能用于多个维度的高等级判断，除非说明原因。
如果题目没有参数、范围、恒成立、存在/任意、临界点，不得将 case_analysis 评为高等级。
如果题目没有图形、几何、函数图像、表格或模型切换，不得将 representation_switch 评为高等级。
禁止使用“综合性强”“看起来较难”这类泛泛理由。
```

### 首轮模型提示重点

```text
你是数学题目元数据分析器。
请按 facts -> solution_path -> topic_mapping -> difficulty_dimensions 四段输出。
你只负责结构化分析，不负责最终分数。
```

### 复核模型提示重点

```text
你是题目元数据审查器。
你只审查首轮 JSON 是否合理，不要重做完整分析。
重点检查：
1. 知识点是否越界。
2. 主知识点是否真正是核心考查。
3. tool/auxiliary/method/pitfall 角色是否混淆。
4. 难度维度 evidence 是否充分。
5. 是否存在同一证据重复加分。
6. 是否需要人工复核。
```

## 7. 前端复核界面建议

人工复核不展示完整模型长文，只展示决策点：

- 主知识点与角色。
- 方法点和易错点。
- 每个难度维度的等级、证据和置信度。
- 两个模型的冲突项。
- 低置信项。
- 一键确认、一键降级、一键删除、一键跳过。

复核目标是让老师处理“争议项”，不是从头分析题目。

## 8. 落地步骤

1. 新增 rubric v2，删除 `exam_position`，新增 `trap_density`。
2. 新增 taxonomy 表或配置：教材知识点、方法标签、易错点标签、alias。
3. 新增 LLM pipeline service：
   - `extract_facts`
   - `decompose_solution_path`
   - `map_topics`
   - `judge_difficulty_dimensions`
   - `audit_metadata`
4. 新增 JSON schema 校验。
5. 新增 `metadata_status=needs_review`。
6. 前端增加元数据复核视图。
7. 批量发布接入新状态规则。
8. 逐步保留旧字段兼容：`primary_topic_id`、`knowledge_points`、`difficulty_score`、`difficulty_label`。

## 9. 结论

不做人工评估集也可以，但不能把强模型当成一次性黑盒评分器。更好的方式是用 `deepseekv4pro + gpt5.5` 做双模型流水线：一个负责结构化拆解，一个负责复核纠错。

核心改造点：

- 删除 `exam_position`。
- 固定知识点角色。
- 引入方法点和易错点。
- 难度按题目内生维度逐项判断。
- 模型只给等级和证据，后端统一算分。
- 二轮模型专门检查冲突、越界、证据不足和重复计分。

这样可以显著降低人工复核压力，并提升批量导入后元数据的可信度。
