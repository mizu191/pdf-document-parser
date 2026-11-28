# 阅读01｜文献文档解析 — PDF 结构化解析 Skill

一个可被 Agent 调用的科研 PDF 解析 Skill，围绕"提得全、排得对、拆得清、核得回"
四个目标，把 PDF 解析成**带页码与坐标溯源**的结构化 JSON。

## 目录

- `SKILL.md` — Skill 本体（YAML frontmatter + Agent 工作流）
- `scripts/pdf_layout.py` — 版面感知提取主脚本（PyMuPDF）
- `scripts/pdf_validate.py` — 与 `pdftotext -layout` 做字符级覆盖校验
- `scripts/pdf_tables.py` — 把提取的表格导出为 Markdown / HTML / CSV
- `config/layout_rules.json` — 版面判定参数（可调）
- `examples/example_call.md` — 最小调用示例（示意输出）

## 依赖与安装

| 依赖 | 版本 | 用途 | 来源 |
|---|---|---|---|
| Python | >=3.9 | 脚本运行环境 | 平台 `scientific-python` 工具预装 |
| PyMuPDF | >=1.23 | 版面感知文本/表格提取 | `pip install pymupdf` |
| poppler-utils | 任意 | `pdftotext` / `pdftoppm` 兜底与渲染核验 | 平台 `pdf-text-tool` / `pdf-render-tool` |

安装：

```bash
pip install pymupdf          # 若平台镜像未预装
```

## 快速开始

在 Skill 根目录执行下列命令；若从其他工作目录调用，请把 `scripts/...` 替换为
Skill 安装目录下的对应绝对路径。

```bash
# 1. 提取版面结构
python scripts/pdf_layout.py paper.pdf \
  --out paper.layout.json \
  --text paper.fulltext.txt

# 2. 字符覆盖校验（提得全）
python scripts/pdf_validate.py paper.pdf paper.layout.json

# 3. 导出表格（拆得清）
python scripts/pdf_tables.py paper.layout.json --format markdown --out tables/

# 4. 渲染页面做视觉核验（排得对 / 核得回）
pdftoppm -f 1 -l 3 -r 150 -png paper.pdf page
```

## 主输出结构（`paper.layout.json`）

```json
{
  "document": {"title": "...", "authors": "...", "affiliations": "...", "abstract": "..."},
  "layout":   {"per_page": [{"page":1, "columns":2, "column_gap":[x0,x1]}],
               "headers": [...], "footers": [...]},
  "blocks":   [{"id":"p1-b2","page":1,"bbox":[x0,y0,x1,y1],
                "text":"...","type":"heading","role":"section","column":0,
                "font_size":12.0,"confidence":1.0}],
  "sections": [{"title":"1. Introduction","level":1,"page":1,"block_id":"p1-b2"}],
  "tables":   [{"id":"table-1","page":3,"header":[...],"rows":[[...]],"n_cols":3}],
  "formulas": [{"id":"p2-b9","page":2,"text":"E = mc²","role":"formula"}],
  "figures":  [{"id":"fig-1","page":4,"caption":"Figure 1. ...","bbox":[...]}],
  "references":[{"index":1,"text":"[1] ...","page":8}],
  "reading_order": ["p1-b0","p1-b1",...],
  "full_text": "...重建后的连续正文...",
  "uncertain": [{"id":"...","page":...,"note":"..."}]
}
```

每个块（`blocks[]`）都带 `page` + `bbox`，满足"每个解析结果能指回原文页码与区块"。

## 关键方法

1. **版面列检测**：只取窄块（宽 < 50% 页宽）做 x 轴投影直方图，在中部找低覆盖
   "谷"确定栏间空隙，避免全宽标题/摘要/表格掩盖栏缝。
2. **阅读顺序**：全宽块作为竖向分隔带；每个分隔带内先读左栏、再读右栏，
   **不逐行交错左右栏**。全宽表/图的短题注依附其对象区域定位，不只看文字宽度。
3. **页眉页脚分离**：顶部/底部条带内文字需**跨页重复出现**才判为高置信页眉页脚；
   单次出现者保留定位并标低置信，第 1 页大字号标题不会被误判。
4. **章节识别**：编号（1. / 1.1 / I. / A.）+ 章节词表 + 字号粗体启发式，保留层级；
   合并块中的 `[n]`/`(n)` 参考文献拆为独立条目并保留来源块坐标。
5. **表格**：`page.find_tables()` 规则线检测；跨页续表需在 `note` 里人工合并说明。
6. **公式**：按结构元素识别（数学符号 / LaTeX 标记），保留原始符号，不做科学解释。
7. **校验**：`pdf_validate.py` 与 `pdftotext -layout` 做字符多重集比对，扣除有意
   分离的页眉页脚后报告覆盖率与缺失/多余字符，定位真正"提不齐"的区域。

## 适用场景与限制

**适用**：有文字层的双栏/单栏论文、技术报告；含表格、公式、图题注；扫描版经 OCR
兜底（见 `SKILL.md` 第 4 步）。

**限制**：
- 加密 PDF 需先解密，脚本不硬解。
- 三栏及以上版式未专门建模，会退化为单栏或双栏近似，需人工核验。
- 跨页续表、图片型表格、复杂合并单元格需人工核对，脚本给出 `confidence` 与 `note`。
- 公式只做结构提取与符号保真，不还原 LaTeX 语义。
- 页码从 1 计（PDF 物理页），与论文印刷页码的映射需人工记录在 `changes` 里。

## 失败处理与自查

- 脚本非零退出时先看 stderr：`2`=输入缺失，`3`=加密/无文字层，`4`=缺 PyMuPDF。
- 无文字层走 OCR 兜底（渲染 300 DPI → OCR → 并入 blocks，标 `source:"ocr"`）。
- 提交前按 `SKILL.md` 末尾的自查清单逐项核对。

## 版本与维护

- 版本：1.1.0（2026-11）
- 维护：随 PyMuPDF 升级更新 `fitz`/`pymupdf` 导入兼容；`config/layout_rules.json`
  里的阈值可按新论文版式微调。
