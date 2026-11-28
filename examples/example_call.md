# 最小调用示例（示意，非正式案例结果）

> 以下输入、调用与输出均为**示意**，用于说明接口与完整流程，
> **不冒充**正式测评案例结果。

## 1. 输入

`/input/case.json`：
```json
{
  "case_id": "demo-001",
  "output_contract": {
    "title": "string",
    "authors": "string",
    "section_1_title": "string",
    "first_table_markdown": "string"
  },
  "material": "/input/paper.pdf"
}
```

`/input/task.md`（摘要）：
> 提取论文标题、作者、第 1 个章节标题，并把第 1 张表输出为 Markdown。
> 关键结论需给出页码/区块证据。

## 2. 调用

```bash
# 版面感知提取
python scripts/pdf_layout.py /input/paper.pdf \
  --out /app/work/paper.layout.json

# 导出表格
python scripts/pdf_tables.py /app/work/paper.layout.json \
  --format markdown --out /app/work/tables/
```

## 3. 示意输出（标明为示例）

`/app/output/result.json`：
```json
{
  "case_id": "demo-001",
  "status": "success",
  "results": {
    "title": "A Synthetic Study of Multi-Column PDF Layout Parsing",
    "authors": "Alice Author, Bob Scientist",
    "section_1_title": "1. Introduction",
    "first_table_markdown": "| Method | Accuracy | Speed |\n|---|---|---|\n| pdftotext | 0.72 | fast |\n| layout-aware | 0.95 | medium |\n| manual | 1.00 | slow |"
  },
  "evidence": [
    {"field": "title", "page": 1, "block_id": "p1-b2", "bbox": [36.0, 50.7, 508.0, 75.5]},
    {"field": "authors", "page": 1, "block_id": "p1-b3a", "bbox": [36.0, 80.2, 165.6, 113.7]},
    {"field": "section_1_title", "page": 1, "block_id": "p1-b5", "bbox": [36.0, 162.2, 119.3, 178.7]},
    {"field": "first_table_markdown", "page": 1, "block_id": "table-1", "bbox": [36.0, 495.0, 576.0, 560.0]}
  ],
  "uncertainty": [],
  "sources": {
    "pdf": "/input/paper.pdf",
    "layout_json": "/app/work/paper.layout.json"
  },
  "changes": ["使用 scripts/pdf_layout.py v1.0.0 提取；表格为 find_tables 自动检测"]
}
```
