---
name: pdf-document-parser
description: >
  解析科研论文 PDF 为可复核的结构化结果。当任务要求阅读、提取、翻译、问答、
  核验或结构化一份 PDF 文献（尤其是双栏/多栏论文、含表格、公式、扫描页）时使用。
  本 Skill 提供版面感知的文字提取、阅读顺序重建、表格与公式定位、页码区块溯源，
  并指导 Agent 生成带证据定位的 result.json。触发词：PDF 解析、文献解析、提取
  正文/表格/公式、阅读顺序、章节结构、扫描版识别。
---

# PDF 科研文献结构化解析 Skill

## 用途

把一份科研 PDF 解析成**可回到原文证据**的结构化结果。本 Skill 的核心脚本
`scripts/pdf_layout.py` 用 PyMuPDF 做版面感知提取，输出带页码与坐标（bbox）的
JSON；本文件指导 Agent 如何调用脚本、如何核验、如何把结果填进每个案例的
`output_contract`。

适用输入：双栏/单栏论文、含表格与公式的技术文档、有文字层的扫描版 PDF。
不适用：需要密码的加密 PDF（需先解密）、纯手写笔记。

## 关键原则（评分四个支柱）

1. **提得全** — 正文、图表题注、脚注、参考文献逐字提取；页眉页脚与正文分开，
   不丢行、不漏段。
2. **排得对** — 多栏按原版面顺序输出，不串栏、不错行、不把相邻段落拼成一句。
3. **拆得清** — 章节层级、表格行列与单元格归属、公式上下标与希腊字母还原为
   可继续处理的结构。
4. **核得回** — 每个结论、每段文字、每张表格都能指回原文页码与区块；读不出的
   部分如实标注，绝不靠猜测补齐。

## 输入文件（运行期）

- `/input/case.json` — 包含 `case_id`、`output_contract`（本案例要求的输出字段）、
  材料路径等。**先读它**，确定要产出哪些字段。
- `/input/task.md` — 本案例的具体任务说明（翻译 / 问答 / 提取 / 核验 / 结构化）。
- 材料 PDF — 路径通常在 `case.json` 里给出；**必须读实际文件**，不能按文件名或
  领域标签脑补内容。

## 调用流程

### 第 1 步：读取任务边界

```bash
cat /input/case.json      # 得到 case_id、output_contract、材料路径
cat /input/task.md        # 得到本案例要做什么
```

记录 `output_contract` 的字段名和类型。若字段含 `evidence`/`source` 要求，后续
必须为每个结论附页码/区块定位。

### 第 2 步：运行版面感知提取

先确定**本 Skill 的实际安装目录**并赋给 `SKILL_DIR`（评估环境通常为
`/skills/weekly-skill`）；若该路径不存在，定位包含本 `SKILL.md` 的目录。
下文 `scripts/...` 均相对此目录，**不要**假设脚本位于 `/app/work` 或当前目录：

```bash
export SKILL_DIR=/skills/weekly-skill
test -f "$SKILL_DIR/scripts/pdf_layout.py" || {
  echo "找不到 $SKILL_DIR/scripts/pdf_layout.py；请先定位本 Skill 安装目录" >&2
  exit 2
}
python "$SKILL_DIR/scripts/pdf_layout.py" /path/to/paper.pdf \
  --out /app/work/paper.layout.json \
  --text /app/work/paper.fulltext.txt
```

脚本输出一个 JSON（结构见 `scripts/pdf_layout.py` 文档字符串）：
- `blocks`：每段文字/标题/表格/公式，含 `page`、`bbox`、`type`、`role`、`column`、
  `confidence`；
- `reading_order`：按版面重建的块顺序；
- `sections`：章节层级；`tables`：表格行列；`formulas`：公式与编号；
- `figures`：图与题注；`references`：参考文献；`headers_footers`：页眉页脚；
- `uncertain`：低置信度/读不出的部分（**必须如实转述，不得补造**）。

依赖：PyMuPDF（`import pymupdf` 或 `import fitz`）。若环境未装：
`pip install pymupdf`（平台 `scientific-python` 工具已预装）。

### 第 3 步：核验（排得对 / 核得回）

对可疑区域做**视觉核验**，不要只信文本层：

```bash
# 渲染某一页为 PNG（150 DPI 足够）
pdftoppm -f PAGE -l PAGE -r 150 -png /path/to/paper.pdf /app/work/page
```

重点核验：
- **双栏页**：脚本检测的 `columns` 是否为 2，`column_gap` 是否合理；用渲染图确认
  左右栏边界，确认 `reading_order` 没有把右栏第一段插到左栏中间。
- **表格**：`tables` 的行列数是否与渲染图一致；合并单元格/跨行跨列是否被正确
  标注（脚本的 `find_tables` 用规则线，跨页续表需人工合并——把同一表的续表行
  合并到同一条目，并在 `note` 里写"续表，合并自第 N 页"）。
- **公式**：`formulas` 的原始文本是否保真（上下标、希腊字母、`±`、`≤`、`→` 等）；
  若文本层已丢失符号，对照渲染图用 Unicode/LaTeX 重建，并标 `confidence` 降低。
- **页眉页脚**：确认 `headers_footers` 里的内容确实是页眉页脚，而不是正文第 1 行
  （跨页重复文字为高置信页眉页脚；条带内单次出现文字标低置信并保留定位）。

### 第 4 步：扫描版 / 无文字层 PDF

若脚本报 `no text layer found (image-only PDF)` 或某页提取为空：

1. 渲染该页：`pdftoppm -r 300 -png paper.pdf page`
2. 用平台的 OCR 工具识别文字（如 tesseract/paddleocr，见 `environment/resources.yaml`
   声明的 `ocr-tool`），输出带位置的文本。
3. 把 OCR 结果并入 `blocks`，并给每个 OCR 块标 `source: "ocr"`、`confidence` 按
   识别置信度填，**低置信字符如实保留或标注，不得猜补**。

### 第 5 步：填写结果

在 `/app/output/result.json` 写最终结果。**必须**包含：

```json
{
  "case_id": "来自 case.json 的 case_id",
  "status": "success | partial | failed | stuck",
  "results": { "……这里按 output_contract 逐字段填写……" },
  "evidence": [
    {"field": "output_contract 里的字段名", "page": 3, "block_id": "p3-b7", "bbox": [x0,y0,x1,y1]}
  ],
  "uncertainty": ["……无法判断/未报告/材料冲突的说明……"],
  "sources": {"pdf": "/path/to/paper.pdf", "layout_json": "/app/work/paper.layout.json"},
  "changes": ["……关键改动记录……"]
}
```

**规则**：
- `results` 字段**必须**覆盖 `output_contract` 的全部字段，名字与类型一致；
  字段名不要自行改名。
- 每个关键结论在 `evidence` 里给页码 + 区块（`block_id` 或 `bbox`）；无证据的
  判断写进 `uncertainty`，不要冒充事实。
- `status` 如实写：全部字段可追溯到原文且无缺失 → `success`；部分字段缺失或
  置信度低 → `partial` 并说明缺什么；材料缺失/无法判断 → 写明原因。
- 不确定项用 `uncertainty` 数组，逐条说明"哪一项、为什么不确定、需要什么才能
  确定"。

## 异常处理

| 情况 | 处理 |
|---|---|
| 加密 PDF | 脚本返回 `encrypted PDF requires password`；`status=failed`，说明需要密码，不要硬解 |
| 无文字层（纯扫描） | 走第 4 步 OCR；仍失败则 `status=partial`，`uncertainty` 说明哪些页无法识别 |
| 表格检测为空但渲染图有表格 | 用渲染图人工重建表格行列，标 `source: manual`，`confidence: 0.6` |
| 公式符号乱码 | 对照渲染图重建为 Unicode/LaTeX，`note` 标注"由渲染图重建" |
| 页码错乱/缺页 | 在 `changes` 记录；`status=partial`，`uncertainty` 说明 |
| 脚本报错 | 先读 stderr；缺少依赖则 `pip install`；仍失败则用 `pdftotext -layout` 兜底并注明降级 |

## 自查清单（提交前）

- [ ] `result.json` 有 `case_id` 且等于 `case.json` 里的值
- [ ] `results` 覆盖 `output_contract` 全部字段
- [ ] 关键结论都有 `evidence`（页码 + 区块）
- [ ] 页眉页脚与正文分离，正文没有混入页眉页脚
- [ ] 双栏页 `reading_order` 未串栏（用渲染图抽查 2-3 页）
- [ ] 表格行列与渲染图一致，合并单元格已标注
- [ ] 读不出的部分在 `uncertainty` 里如实说明，没有猜补
- [ ] `status` 如实，没有把 `partial` 写成 `success`

## 最小调用示例（示意，非正式结果）

输入 `case.json`：
```json
{"case_id": "demo-001", "output_contract": {"title": "string", "method_summary": "string"},
 "material": "/input/paper.pdf"}
```

调用：
```bash
python scripts/pdf_layout.py /input/paper.pdf --out /app/work/paper.layout.json
# 读 paper.layout.json，把 document.title 填入 title，
# 把方法章节正文摘入 method_summary（附页码/block_id）
```

示意 `result.json`（标明为示例）：
```json
{
  "case_id": "demo-001",
  "status": "success",
  "results": {"title": "示例标题", "method_summary": "示例方法摘要"},
  "evidence": [
    {"field": "title", "page": 1, "block_id": "p1-b2"},
    {"field": "method_summary", "page": 2, "block_id": "p2-b3"}
  ],
  "uncertainty": [],
  "sources": {"layout_json": "/app/work/paper.layout.json"}
}
```
