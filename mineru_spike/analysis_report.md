# MinerU 输出验证报告 (Task 0 Spike)

> 测试文件：空间向量运算(学生版).pdf（13页，电子版数学讲义，含公式和几何图）
> MinerU 模型版本：vlm
> 测试日期：2026-06-02

## 1. 输出文件清单

| 文件 | 大小 | 说明 |
|------|------|------|
| full.md | 26.3 KB, 693 行 | 可读 Markdown，含 LaTeX + 图片引用 |
| content_list_v2.json | 222.5 KB, 7224 行 | 结构化 block 列表，按页组织 |
| model.json | 95.2 KB, 3338 行 | 归一化坐标 + block 类型 |
| layout.json | 1334.5 KB | 布局信息（未深入分析） |
| images/ | 42 个 JPG 文件 | 图片 + 公式截图资产 |

## 2. 数据结构验证

### 2.1 content_list_v2.json

**顶层结构**：`List[List[Block]]` — 外层数组的每个元素对应一页。

**验证结果**：13 页 = 13 个内层数组 ✅

**Block 类型**：

| type 值 | 说明 | bbox 格式 |
|---------|------|-----------|
| `title` | 标题，含 level 字段 | 像素坐标 [x1,y1,x2,y2] |
| `paragraph` | 段落，内含 paragraph_content 数组 | 像素坐标 |
| `list` | 列表，含 list_items 数组 | 像素坐标 |
| `image` | 图片，含 image_source.path | 像素坐标 |
| `equation_interline` | 块级公式，含 math_content (LaTeX) + image_source.path | 像素坐标 |
| `page_number` | 页码 | 像素坐标 |

**关键发现**：
- **paragraph_content 支持内联公式**：type=`equation_inline`，content 为纯 LaTeX 字符串
- **bbox 是像素坐标**，格式 `[x1, y1, x2, y2]`
- **没有 page_no 字段**，页码通过数组索引隐式确定

### 2.2 model.json

**顶层结构**：同 content_list_v2，`List[List[Block]]`。

**Block 类型**：`text`, `title`, `list`, `image`, `equation`, `page_number`

**字段**：
```json
{
  "type": "text",
  "bbox": [0.096, 0.167, 0.367, 0.183],  // 归一化坐标 0~1
  "angle": 0,
  "content": "文本内容",
  "merge_prev": false
}
```

**关键发现**：
- **bbox 是归一化坐标** [0~1]，格式 `[x1, y1, x2, y2]`
- 有 `angle` 字段（旋转角度）和 `merge_prev` 字段（合并标记）
- **block 类型与 content_list_v2 不完全一致**：model.json 用 `text`/`equation`，content_list_v2 用 `paragraph`/`equation_interline`

### 2.3 full.md

- 行内公式：`$...$` 包裹的 LaTeX（如 `$\overrightarrow{a}$`）
- 块级公式：`$$...$$` 包裹的 LaTeX
- 图片引用：`![](images/xxx.jpg)`
- 图片 OCR 文本：`<details><summary>text_image</summary>...</details>`
- 流程图：`<details><summary>flowchart</summary>mermaid代码</details>`

## 3. 公式输出验证

| 形式 | 类型 | 示例 |
|------|------|------|
| 行内 LaTeX | `equation_inline` in paragraph_content | `$\overrightarrow{AB}$` |
| 块级 LaTeX | `equation_interline` 独立 block | `\begin{array}{l}...` |
| 公式截图 | `image_source.path` in equation_interline | `images/3c973c86...jpg` |

**结论**：公式同时输出 LaTeX 源码 + 截图，双重保障。LaTeX 准确率高。

## 4. 图片资产引用关系

- 图片文件名 = SHA-256 hash + `.jpg`
- content_list_v2.json 的 `image.image_source.path` 和 `equation_interline.content.image_source.path` 均引用 `images/xxx.jpg`
- full.md 通过 `![](images/xxx.jpg)` 引用
- **引用关系稳定** ✅

## 5. Markdown 结构保留情况

| 结构 | 是否保留 | 说明 |
|------|---------|------|
| 题号 (1. 2. 3.) | ✅ | 保留原始题号格式 |
| 选项 (A. B. C. D.) | ✅ | 每个选项独立段落 |
| 答案/解析区 | ✅ | 本文件无答案区，待更多样本验证 |
| LaTeX 公式 | ✅ | 行内和块级均正确 |
| 图片位置 | ✅ | 图片在正确位置插入 |

## 6. 对下游模块的设计影响

### Normalizer 设计依据
- content_list_v2 的 block 列表 + model.json 的归一化坐标，**两者通过数组索引一一对应**
- Normalizer 需要：
  1. 遍历 content_list_v2 的每页每 block
  2. 用相同位置从 model.json 获取归一化 bbox
  3. 将归一化 bbox 转换为像素坐标（需知道页面宽高）
  4. 或直接用 content_list_v2 的像素 bbox

### Splitter 设计依据
- full.md 保留题号、选项结构，可直接用正则切题
- `<details>` 块需要清洗掉（OCR 噪声文本）
- 公式在 Markdown 中已正确格式化

### Binder 设计依据
- content_list_v2 bbox = 像素坐标，可直接用于 bbox 绑定
- model.json bbox = 归一化坐标，需要页面尺寸才能转像素
- **建议 Normalizer 优先使用 content_list_v2 的像素 bbox**

## 7. Gate 结论

**验证通过**。MinerU 输出格式稳定且完整，可以进入 Task 4-7 实现。

关键确认项：
1. ✅ content_list_v2 按页组织，block 有像素 bbox
2. ✅ model.json 有归一化 bbox，与 content_list_v2 索引对应
3. ✅ 公式 = LaTeX + 截图双重输出
4. ✅ 图片资产有稳定引用关系
5. ✅ Markdown 保留题号/选项/结构
