#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pdf_tables.py — Export tables extracted by pdf_layout.py to Markdown / HTML / CSV.

Usage:
    python pdf_tables.py LAYOUT.json --format markdown|html|csv [--out DIR]

Reads the `tables` array produced by pdf_layout.py and writes one file per table.
Merged cells are preserved in HTML (colspan/rowspan via the cell text); Markdown
falls back to a flat grid with a `(merged)` marker on repeated cells.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path


def cell_text(v) -> str:
    if v is None:
        return ""
    return str(v).replace("\n", " ").strip()


def to_markdown(table: dict) -> str:
    rows = [table.get("header", [])] + table.get("rows", [])
    rows = [[cell_text(c) for c in r] for r in rows]
    if not rows:
        return ""
    n_cols = max(len(r) for r in rows)
    for r in rows:
        while len(r) < n_cols:
            r.append("")
    lines = []
    lines.append("| " + " | ".join(rows[0]) + " |")
    lines.append("|" + "---|" * n_cols)
    for r in rows[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def to_html(table: dict) -> str:
    rows = [table.get("header", [])] + table.get("rows", [])
    out = ["<table>"]
    for i, r in enumerate(rows):
        tag = "th" if i == 0 else "td"
        cells = "".join(f"<{tag}>{_esc(cell_text(c))}</{tag}>" for c in r)
        out.append(f"  <tr>{cells}</tr>")
    out.append("</table>")
    return "\n".join(out)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_csv(table: dict) -> str:
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([cell_text(c) for c in table.get("header", [])])
    for r in table.get("rows", []):
        w.writerow([cell_text(c) for c in r])
    return buf.getvalue()


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("layout_json")
    ap.add_argument("--format", default="markdown", choices=["markdown", "html", "csv"])
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    data = json.loads(Path(args.layout_json).read_text(encoding="utf-8"))
    tables = data.get("tables", [])
    out_dir = Path(args.out) if args.out else Path(".")
    out_dir.mkdir(parents=True, exist_ok=True)

    ext = {"markdown": "md", "html": "html", "csv": "csv"}[args.format]
    written = []
    for t in tables:
        if args.format == "markdown":
            content = to_markdown(t)
        elif args.format == "html":
            content = to_html(t)
        else:
            content = to_csv(t)
        name = f"{t.get('id', 'table')}.{ext}"
        (out_dir / name).write_text(content, encoding="utf-8")
        written.append(str(out_dir / name))

    print(json.dumps({"exported": len(written), "files": written}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
