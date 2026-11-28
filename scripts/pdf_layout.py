#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pdf_layout.py — Layout-aware scientific PDF extractor.

Extracts a scientific PDF into a structured, page-referenced JSON document.
Core goals (matching the "阅读01" rubric):

  * ti de quan  (extract fully)  — body, captions, footnotes, references,
                                    no missing lines, headers/footers kept apart;
  * pai de dui  (order correctly) — multi-column reading order, no column bleed;
  * chai de qing (structure clearly) — section hierarchy, table cells, formulas;
  * he de hui   (trace back)     — every block points to page + bbox.

Usage:
    python pdf_layout.py INPUT.pdf [--out OUTPUT.json] [--text OUT.txt]
                                 [--no-tables] [--max-pages N]

The script is dependency-light: it requires only PyMuPDF (fitz) and the
Python standard library. It is designed to run inside the platform's
`scientific-python` tool image, which provides PyMuPDF.

Exit codes:
    0  success (even if some pages are uncertain)
    2  input missing / unreadable
    3  encrypted or image-only PDF (no text layer)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

try:
    import pymupdf as fitz  # PyMuPDF (>=1.23 recommended; 1.24+ uses this name)
except ImportError:  # pragma: no cover - older installs
    import fitz  # type: ignore[no-redef]


# --------------------------------------------------------------------------- #
# Constants / tuning
# --------------------------------------------------------------------------- #
HEADER_FRACTION = 0.10        # top strip considered running header
FOOTER_FRACTION = 0.08        # bottom strip considered running footer
COLUMN_GAP_MIN = 0.03         # fraction of page width that must be white to split columns
NARROW_BLOCK_FRAC = 0.50      # blocks narrower than this fraction are "column" blocks
COLUMN_GAP_FRAC = 0.15        # minimum gap fraction between columns
FULL_WIDTH_FRAC = 0.55        # block width fraction to count as full-width
LINE_HEIGHT_FRAC = 1.5        # multiple of median line height for paragraph grouping
TITLE_SIZE_MIN = 16.0         # minimum point size to consider a title
HEADING_SIZE_STEP = 0.8       # headings are at least this much larger than body
BODY_SIZE_FRAC = 0.95         # central font-size percentile used as "body" size
REFERENCE_HEADINGS = {
    "references", "bibliography", "literature cited", "works cited",
    "参考文献", "引用文献",
}
ABSTRACT_HEADINGS = {"abstract", "summary", "摘要", "概要"}
SECTION_WORD_PATTERNS = [
    r"^(abstract|summary|introduction|methods?|materials?\s+and\s+methods?|"
    r"experimental|results?|discussion|conclusion|conclusions|acknowledg?ments?|"
    r"references|bibliography|appendix|supplementary|background|related\s+work|"
    r"future\s+work|limitations?)$",
    r"^(摘要|引言|绪论|方法|材料与方法|实验|结果|讨论|结论|致谢|参考文献|附录|补充材料)$",
]
NUMBERING_PATTERNS = [
    r"^\d+(\.\d+)*[\.\s]\s*\S",          # 1. / 1.1 / 1.1.1
    r"^[IVX]+\.\s*\S",                    # I. / II.
    r"^[A-Z]\.\s*\S",                     # A. / B.
    r"^第[一二三四五六七八九十]+[章节部分]\s*",  # 第一章
]
FORMULA_MARKERS = re.compile(
    r"[∑∫∏√∂∇∞≤≥≠≈±×÷∈∉⊂⊃∪∩∧∨¬→↔⇒⇔"
    r"αβγδεζηθικλμνξοπρστυφχψω"
    r"ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ]"
)
FORMULA_LATEX_MARKERS = re.compile(r"[\\][a-zA-Z]{2,}|\^|_\{|\$\$|\$")
CAPTION_PATTERNS = [
    re.compile(r"^(fig(?:ure)?\.?\s*\d+|table\s*\d+|scheme\s*\d+|box\s*\d+|"
               r"图\s*\d+|表\s*\d+|方案\s*\d+)", re.IGNORECASE),
    re.compile(r"^(fig(?:ure)?\.?\s*[A-Z]|table\s*[A-Z])", re.IGNORECASE),
]
REFERENCE_ITEM_PATTERN = re.compile(
    r"^(\[\d+\]|\d+\.|\(\d+\)|\[\d+[-,]\d+\])\s*\S", re.IGNORECASE
)


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #
@dataclass
class Block:
    """A text or structural block with page location."""

    id: str
    page: int
    bbox: List[float]
    text: str
    kind: str = "text"          # text|heading|table|formula|figure|caption|reference|header|footer
    role: str = "body"          # title|author|affiliation|abstract|section|subsection|body|caption|...
    column: Optional[int] = None  # 0=left, 1=right, None=full-width/unknown
    font_size: Optional[float] = None
    font_flags: int = 0         # PyMuPDF span flags (bit 4=bold, bit 2=italic, bit 0=superscript)
    font_name: Optional[str] = None
    confidence: float = 1.0
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "id": self.id,
            "page": self.page,
            "bbox": [round(float(v), 2) for v in self.bbox],
            "text": self.text,
            "type": self.kind,
            "role": self.role,
            "column": self.column,
        }
        if self.font_size is not None:
            d["font_size"] = round(float(self.font_size), 2)
        if self.font_flags:
            d["font_flags"] = self.font_flags
        if self.font_name:
            d["font"] = self.font_name
        if self.confidence < 1.0:
            d["confidence"] = round(float(self.confidence), 3)
        if self.note:
            d["note"] = self.note
        return d


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def bbox_area(b: List[float]) -> float:
    return max(0.0, (b[2] - b[0]) * (b[3] - b[1]))


def bbox_overlap(a: List[float], b: List[float]) -> float:
    x0 = max(a[0], b[0])
    x1 = min(a[2], b[2])
    y0 = max(a[1], b[1])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0)


def union_bbox(blocks: List[Block]) -> List[float]:
    if not blocks:
        return [0, 0, 0, 0]
    return [
        min(b.bbox[0] for b in blocks),
        min(b.bbox[1] for b in blocks),
        max(b.bbox[2] for b in blocks),
        max(b.bbox[3] for b in blocks),
    ]


def clean_text(s: str) -> str:
    """Normalise whitespace but preserve meaningful content."""
    s = s.replace("\u00a0", " ").replace("\r", " ").replace("\t", " ")
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def is_mathy(text: str) -> bool:
    if FORMULA_MARKERS.search(text):
        return True
    if FORMULA_LATEX_MARKERS.search(text):
        return True
    # Dense equation-like symbols
    if re.search(r"[=<>]\s*[-+*/]", text):
        return True
    return False


# --------------------------------------------------------------------------- #
# Per-page layout analysis
# --------------------------------------------------------------------------- #
class PageLayout:
    """Analyses one page: columns, header/footer, block classification."""

    def __init__(self, page: fitz.Page, page_index: int):
        self.page = page
        self.index = page_index
        self.page_no = page_index + 1
        self.width = page.rect.width
        self.height = page.rect.height
        self.blocks: List[Block] = []
        self.n_columns = 1
        self.column_gap: Optional[List[float]] = None
        self._raw_blocks: List[Dict[str, Any]] = []

    def extract(self) -> None:
        d = self.page.get_text("dict")
        for bi, b in enumerate(d.get("blocks", [])):
            if b.get("type") != 0:  # only text blocks here
                continue
            text_parts: List[str] = []
            lines = b.get("lines", [])
            font_size = None
            font_flags = 0
            font_name = None
            for line in lines:
                line_parts: List[str] = []
                for span in line.get("spans", []):
                    t = span.get("text", "")
                    if t:
                        line_parts.append(t)
                    if font_size is None:
                        font_size = span.get("size")
                    font_flags = font_flags | span.get("flags", 0)
                    if font_name is None:
                        font_name = span.get("font")
                if line_parts:
                    text_parts.append("".join(line_parts))
            text = clean_text(" ".join(text_parts))
            if not text:
                continue
            bbox = list(b.get("bbox", [0, 0, 0, 0]))
            blk = Block(
                id=f"p{self.page_no}-b{bi}",
                page=self.page_no,
                bbox=bbox,
                text=text,
                font_size=font_size,
                font_flags=font_flags,
                font_name=font_name,
            )
            self._raw_blocks.append({"block": blk, "dict": b})
            self.blocks.append(blk)

    def body_blocks(self) -> List[Block]:
        hdr_h = self.height * HEADER_FRACTION
        ftr_h = self.height * (1.0 - FOOTER_FRACTION)
        return [b for b in self.blocks if b.bbox[1] >= hdr_h and b.bbox[3] <= ftr_h]

    def header_blocks(self) -> List[Block]:
        return [b for b in self.blocks if b.bbox[3] <= self.height * HEADER_FRACTION]

    def footer_blocks(self) -> List[Block]:
        return [b for b in self.blocks if b.bbox[1] >= self.height * (1.0 - FOOTER_FRACTION)]

    def detect_columns(self) -> None:
        """Detect 1 vs 2 columns by finding a central vertical whitespace gap.

        Only narrow blocks (width < 50% of page) participate, so that
        full-width title/abstract/table blocks do not mask the gap.
        """
        body = [b for b in self.body_blocks()
                if (b.bbox[2] - b.bbox[0]) < self.width * NARROW_BLOCK_FRAC]
        if len(body) < 4:
            self.n_columns = 1
            self.column_gap = None
            return
        # Histogram of horizontal text coverage.
        bins = 200
        coverage = [0.0] * bins
        for b in body:
            x0 = int((b.bbox[0] / self.width) * bins)
            x1 = int((b.bbox[2] / self.width) * bins)
            x0 = max(0, min(bins - 1, x0))
            x1 = max(0, min(bins - 1, x1))
            for i in range(x0, x1 + 1):
                coverage[i] += 1.0
        # Find the longest run of low coverage (a "valley") in the middle of
        # the page. We use a relative threshold (15% of the busiest bin) so a
        # stray wide block crossing the gap does not mask the column split.
        max_cov = max(coverage) if coverage else 1.0
        threshold = max(1.0, max_cov * 0.15)
        mid_start = int(bins * 0.30)
        mid_end = int(bins * 0.70)
        best_run = (0, 0)
        run_start = None
        for i in range(mid_start, mid_end):
            if coverage[i] < threshold:
                if run_start is None:
                    run_start = i
            else:
                if run_start is not None:
                    run_len = i - run_start
                    if run_len > best_run[1] - best_run[0]:
                        best_run = (run_start, i)
                    run_start = None
        if run_start is not None:
            run_len = mid_end - run_start
            if run_len > best_run[1] - best_run[0]:
                best_run = (run_start, mid_end)
        gap_bins = best_run[1] - best_run[0]
        gap_frac = gap_bins / bins
        if gap_frac >= COLUMN_GAP_MIN and best_run[0] > 0 and best_run[1] < bins:
            self.n_columns = 2
            self.column_gap = [
                best_run[0] / bins * self.width,
                best_run[1] / bins * self.width,
            ]
        else:
            self.n_columns = 1
            self.column_gap = None

    def classify_columns(self) -> None:
        """Assign each body block to left/right/full-width column."""
        if self.n_columns < 2 or self.column_gap is None:
            for b in self.blocks:
                b.column = None
            return
        g0, g1 = self.column_gap
        gap_center = (g0 + g1) / 2.0
        for b in self.blocks:
            w = b.bbox[2] - b.bbox[0]
            if w >= self.width * FULL_WIDTH_FRAC:
                b.column = None  # full-width
            else:
                # Use the horizontal centre, not merely overlap with the gap:
                # a short formula ending inside the gutter still belongs to its
                # originating column.
                center_x = (b.bbox[0] + b.bbox[2]) / 2.0
                b.column = 0 if center_x < gap_center else 1


# --------------------------------------------------------------------------- #
# Document-level analysis
# --------------------------------------------------------------------------- #
class DocumentLayout:
    """Whole-document extraction and structure detection."""

    def __init__(self, path: str):
        self.path = path
        self.doc = fitz.open(path)
        self.source_page_count = len(self.doc)
        self.max_pages: Optional[int] = None
        self.extract_tables_enabled = True
        self.pages: List[PageLayout] = []
        self.blocks: List[Block] = []
        self.body_size: Optional[float] = None
        self.headers_text: List[str] = []
        self.footers_text: List[str] = []
        self.warnings: List[str] = []
        self.spanning_regions: Dict[int, List[List[float]]] = {}

    def run(self) -> Dict[str, Any]:
        if self.doc.is_encrypted:
            try:
                self.doc.authenticate("")
            except Exception:
                pass
        if self.doc.needs_pass:
            raise RuntimeError("encrypted PDF requires password")

        for i, page in enumerate(self.doc):
            if self.max_pages is not None and i >= self.max_pages:
                break
            pl = PageLayout(page, i)
            pl.extract()
            if not pl.blocks:
                self.warnings.append(f"page {i + 1}: no text blocks (possible scanned page)")
            pl.detect_columns()
            pl.classify_columns()
            self.pages.append(pl)
            self.blocks.extend(pl.blocks)

        if not self.blocks:
            raise RuntimeError("no text layer found (image-only PDF)")

        self._estimate_body_size()
        self._split_embedded_headings()
        self._classify_blocks()
        self._classify_headers_footers()
        self._split_reference_blocks()
        return self._build_output()

    def _split_embedded_headings(self) -> None:
        """Split blocks where a section keyword was merged with previous text.

        PyMuPDF sometimes groups an author line and a following "Abstract"
        heading (or another section label) into one block when the vertical
        gap is small. This splits such blocks at the keyword so the heading
        is extracted as its own structural element (提得全 / 拆得清).
        """
        keywords = list(ABSTRACT_HEADINGS) + list(REFERENCE_HEADINGS)
        # Longest first so "literature cited" matches before "cited".
        keywords.sort(key=len, reverse=True)
        split_pattern = re.compile(
            r"(?<=\s)(?=" + "|".join(re.escape(k) for k in keywords) + r")\b",
            re.IGNORECASE,
        )
        new_blocks: List[Block] = []
        for b in self.blocks:
            m = split_pattern.search(b.text)
            if not m or m.start() == 0:
                new_blocks.append(b)
                continue
            head = b.text[:m.start()].strip()
            tail = b.text[m.start():].strip()
            if not head or not tail:
                new_blocks.append(b)
                continue
            # Split proportionally by character count (approximate bbox).
            frac = len(head) / len(b.text)
            b_head = Block(
                id=b.id + "a",
                page=b.page,
                bbox=[b.bbox[0], b.bbox[1], b.bbox[0] + (b.bbox[2] - b.bbox[0]) * frac, b.bbox[3]],
                text=head,
                font_size=b.font_size,
                font_flags=b.font_flags,
                font_name=b.font_name,
                confidence=0.95,
                note="split from %s at embedded heading" % b.id,
            )
            b_tail = Block(
                id=b.id + "b",
                page=b.page,
                bbox=[b.bbox[0] + (b.bbox[2] - b.bbox[0]) * frac, b.bbox[1], b.bbox[2], b.bbox[3]],
                text=tail,
                font_size=b.font_size,
                font_flags=b.font_flags,
                font_name=b.font_name,
                confidence=0.95,
                note="split from %s at embedded heading" % b.id,
            )
            new_blocks.extend([b_head, b_tail])
        self.blocks = new_blocks
        # Rebuild per-page block lists.
        for p in self.pages:
            p.blocks = [b for b in self.blocks if b.page == p.page_no]

    def _estimate_body_size(self) -> None:
        """Estimate body font size as the median of text sizes.

        Median is robust against a few very large (title) or very small
        (header/footer) fonts, unlike a high percentile.
        """
        sizes = [b.font_size for b in self.blocks if b.font_size]
        if not sizes:
            self.body_size = 10.0
            return
        sizes_sorted = sorted(sizes)
        n = len(sizes_sorted)
        self.body_size = sizes_sorted[n // 2]

    def _classify_blocks(self) -> None:
        """Classify each block's kind/role using position, font, and content."""
        body = self.body_size or 10.0
        seen_title = False
        seen_abstract = False
        for i, b in enumerate(self.blocks):
            if b.role != "body":
                continue
            size = b.font_size or body
            bold = bool(b.font_flags & 16)
            text = b.text
            lower = text.lower().strip()

            # Title: page 1, largest font (checked before header/footer so a
            # large page-1 title is never mistaken for a running header).
            if b.page == 1 and size >= TITLE_SIZE_MIN and size >= body * 1.35:
                b.kind = "heading"
                b.role = "title"
                seen_title = True
                continue

            # Running header / footer handled separately; skip tiny margin text.
            if b.bbox[3] <= self.pages[b.page - 1].height * HEADER_FRACTION:
                b.kind = "header"
                b.role = "header"
                continue
            if b.bbox[1] >= self.pages[b.page - 1].height * (1.0 - FOOTER_FRACTION):
                b.kind = "footer"
                b.role = "footer"
                continue

            # Authors / affiliations: page 1, right after title, before abstract.
            if b.page == 1 and seen_title and not seen_abstract:
                low = lower
                if low in ABSTRACT_HEADINGS or low.startswith(("abstract", "摘要")):
                    b.kind = "heading"
                    b.role = "abstract"
                    seen_abstract = True
                    continue
                # Short line with author-like separators or an affiliation marker.
                if (len(text) < 200 and
                        (re.search(r"[,\u3001]|and|et al|university|institute|"
                                   r"laboratory|department|大学|学院|研究所|实验室|email|@", text, re.IGNORECASE) or
                         size > body)):
                    b.kind = "text"
                    b.role = "author"
                    b.note = "page-1 author/affiliation line"
                    continue

            # Abstract heading / body.
            if lower in ABSTRACT_HEADINGS or (lower.startswith("abstract") and len(lower) < 60):
                b.kind = "heading"
                b.role = "abstract"
                seen_abstract = True
                continue

            # References section heading.
            if lower in REFERENCE_HEADINGS or lower.startswith(("references", "参考文献")):
                b.kind = "heading"
                b.role = "references_heading"
                continue

            # Numbered/word section headings.
            if self._looks_like_heading(text, size, bold, body):
                b.kind = "heading"
                b.role = self._heading_role(text, i)
                continue

            # Caption.
            if any(p.match(text) for p in CAPTION_PATTERNS) and len(text) < 400:
                if text.lower().startswith(("fig", "figure", "图")):
                    b.kind = "caption"
                    b.role = "figure_caption"
                elif text.lower().startswith(("table", "表")):
                    b.kind = "caption"
                    b.role = "table_caption"
                else:
                    b.kind = "caption"
                    b.role = "caption"
                continue

            # Reference list item.
            if b.role == "references_heading" or self._in_references_section(b.page, b.bbox):
                if REFERENCE_ITEM_PATTERN.match(text) or b.kind == "reference":
                    b.kind = "reference"
                    b.role = "reference"
                    continue

            # Formula-like block.
            if is_mathy(text) and len(text) < 600 and (
                b.column is None or (size >= body * 0.9 and size <= body * 1.4)
            ):
                b.kind = "formula"
                b.role = "formula"
                continue

            # Default body text.
            b.kind = "text"
            b.role = "body"

    def _looks_like_heading(self, text: str, size: float, bold: bool, body: float) -> bool:
        t = text.strip()
        if len(t) > 120:
            return False
        if any(re.match(p, t) for p in NUMBERING_PATTERNS):
            return True
        low = t.lower()
        if any(re.match(p, low) for p in SECTION_WORD_PATTERNS):
            return True
        # Font-size heuristic: significantly larger than body, short text.
        if size >= body * (1.0 + HEADING_SIZE_STEP) and len(t) <= 60:
            return True
        # Bold + clearly larger-than-body (>= 1.15x) and short, with no
        # terminal punctuation. This avoids capturing bold author lines or
        # run-in bold labels at body size as headings.
        if bold and size >= body * 1.15 and len(t) <= 60 and not t.endswith(
            (".", ",", ";", "。", "，", "；", ":", "：")
        ):
            return True
        return False

    def _heading_role(self, text: str, idx: int) -> str:
        t = text.strip().lower()
        # Numeric heading: "1.", "1.1", "1.1.1", "I.", "A." etc.
        m = re.match(r"^(\d+(?:\.\d+)*)\s*[\.\s]", text.strip())
        if m:
            level = m.group(1).count(".") + 1
            return "section" if level <= 1 else "subsection"
        if t.startswith(("abstract", "摘要")):
            return "abstract"
        if t.startswith(("references", "bibliography", "参考文献")):
            return "references_heading"
        return "section"

    def _in_references_section(self, page_no: int, bbox: List[float]) -> bool:
        """True if a block on `page_no` appears after the references heading."""
        # Simple approximation: if references heading seen on an earlier page,
        # treat following blocks as references.
        for b in self.blocks:
            if b.role == "references_heading" and b.page <= page_no:
                if b.page < page_no or b.bbox[1] <= bbox[1]:
                    return True
        return False

    def _classify_headers_footers(self) -> None:
        """Mark running headers/footers by recurrence across pages.

        A block in the top/bottom strip is only a true running header/footer
        if the same text appears in the same strip on >= 2 pages. Page-1
        titles, author lines and section labels are not running headers and
        are left with their previous classification.
        """
        from collections import Counter
        hdr: List[str] = []
        ftr: List[str] = []
        for p in self.pages:
            hdr.extend(b.text for b in p.header_blocks())
            ftr.extend(b.text for b in p.footer_blocks())
        # Recurring text (appears on >= 2 pages) is the true running header/footer.
        self.headers_text = [t for t, c in Counter(hdr).items() if c >= 2]
        self.footers_text = [t for t, c in Counter(ftr).items() if c >= 2]

        for p in self.pages:
            for b in p.header_blocks():
                if b.role in ("title", "heading", "section", "subsection"):
                    # A large page-1 title is not a running header.
                    if b.text not in self.headers_text:
                        b.note = "top strip but not recurring; kept as %s" % b.role
                    continue
                if b.text in self.headers_text:
                    b.kind = "header"
                    b.role = "header"
                    b.confidence = 1.0
                else:
                    b.kind = "header"
                    b.role = "header"
                    b.confidence = 0.7
                    b.note = "in header strip but text does not recur"
            for b in p.footer_blocks():
                if b.text in self.footers_text:
                    b.kind = "footer"
                    b.role = "footer"
                    b.confidence = 1.0
                else:
                    b.kind = "footer"
                    b.role = "footer"
                    b.confidence = 0.7
                    b.note = "in footer strip but text does not recur"

    def _split_reference_blocks(self) -> None:
        """Split bracket-numbered references merged into one text block.

        PDF text extraction often groups several entries such as ``[1] ... [2]
        ...`` into one block. Split at explicit ``[n]`` / ``(n)`` markers while
        retaining the original page and an approximate shared bbox. Numeric
        ``1.`` markers are intentionally not split because they are ambiguous
        with ordinary numbered prose.
        """
        marker = re.compile(r"(?<!\S)(?:\[(\d+)\]|\((\d+)\))\s*")
        new_blocks: List[Block] = []
        for b in self.blocks:
            if b.kind != "reference":
                new_blocks.append(b)
                continue
            matches = list(marker.finditer(b.text))
            if len(matches) < 2:
                new_blocks.append(b)
                continue
            for idx, m in enumerate(matches):
                end = matches[idx + 1].start() if idx + 1 < len(matches) else len(b.text)
                text = b.text[m.start():end].strip()
                if not text:
                    continue
                new_blocks.append(Block(
                    id=f"{b.id}-r{idx + 1}",
                    page=b.page,
                    bbox=list(b.bbox),
                    text=text,
                    kind="reference",
                    role="reference",
                    column=b.column,
                    font_size=b.font_size,
                    font_flags=b.font_flags,
                    font_name=b.font_name,
                    confidence=0.95,
                    note=f"split from {b.id}; bbox shared with source block",
                ))
        self.blocks = new_blocks
        for p in self.pages:
            p.blocks = [b for b in self.blocks if b.page == p.page_no]

    # ------------------------------------------------------------------ #
    def _build_output(self) -> Dict[str, Any]:
        # Detect spanning tables/figures first: their captions become vertical
        # barriers during reading-order reconstruction.
        tables: List[Dict[str, Any]] = (
            self._extract_tables() if self.extract_tables_enabled else []
        )
        figures: List[Dict[str, Any]] = self._extract_figures()

        # ---- reading order ----
        order: List[str] = []
        full_text_parts: List[str] = []
        for p in self.pages:
            page_ids = self._reading_order(p)
            order.extend(page_ids)
            for bid in page_ids:
                blk = next(b for b in self.blocks if b.id == bid)
                if blk.role in ("header", "footer"):
                    continue  # excluded from running text by default
                full_text_parts.append(blk.text)

        # ---- sections ----
        sections: List[Dict[str, Any]] = []
        for b in self.blocks:
            if b.kind == "heading":
                level = 1 if b.role == "section" else (2 if b.role == "subsection" else 0)
                sections.append({
                    "title": b.text,
                    "level": level,
                    "page": b.page,
                    "bbox": [round(v, 2) for v in b.bbox],
                    "block_id": b.id,
                    "role": b.role,
                })

        # ---- formulas ----
        formulas = [b.to_dict() for b in self.blocks if b.kind == "formula"]

        # ---- references ----
        references: List[Dict[str, Any]] = []
        for b in self.blocks:
            if b.kind != "reference":
                continue
            item = b.to_dict()
            m = re.match(r"^(?:\[(\d+)\]|\((\d+)\)|(\d+)\.)", b.text)
            if m:
                item["index"] = int(next(g for g in m.groups() if g is not None))
            references.append(item)

        # ---- document metadata ----
        title = ""
        author_lines = [b for b in self.blocks if b.page == 1 and b.role == "author"]
        affiliation_pattern = re.compile(
            r"university|institute|laboratory|department|school|college|"
            r"hospital|大学|学院|研究所|实验室|医院|email|@", re.IGNORECASE
        )
        authors = "\n".join(
            b.text for b in author_lines if not affiliation_pattern.search(b.text)
        )
        affiliations = "\n".join(
            b.text for b in author_lines if affiliation_pattern.search(b.text)
        )
        abstract_parts: List[str] = []
        in_abstract = False
        for b in self.blocks:
            if b.page != 1:
                continue
            if b.role == "title" and not title:
                title = b.text
            if b.role == "abstract":
                in_abstract = True
                continue
            if in_abstract and b.kind == "heading":
                break
            if in_abstract and b.role in ("body", "abstract") and b.kind == "text":
                abstract_parts.append(b.text)
        abstract = "\n\n".join(abstract_parts)

        return {
            "meta": {
                "source": self.path,
                "parser": "pdf_layout.py",
                "engine": f"PyMuPDF {fitz.version[0]}",
                "page_count": len(self.pages),
                "source_page_count": self.source_page_count,
                "warnings": self.warnings,
            },
            "document": {
                "title": title,
                "authors": authors,
                "affiliations": affiliations,
                "abstract": abstract,
            },
            "layout": {
                "per_page": [
                    {
                        "page": p.page_no,
                        "width": round(p.width, 2),
                        "height": round(p.height, 2),
                        "columns": p.n_columns,
                        "column_gap": (
                            [round(v, 2) for v in p.column_gap]
                            if p.column_gap else None
                        ),
                        "n_blocks": len(p.blocks),
                    }
                    for p in self.pages
                ],
                "headers": self.headers_text,
                "footers": self.footers_text,
            },
            "blocks": [b.to_dict() for b in self.blocks],
            "sections": sections,
            "tables": tables,
            "figures": figures,
            "formulas": formulas,
            "references": references,
            "reading_order": order,
            "full_text": "\n\n".join(full_text_parts),
            "uncertain": [
                b.to_dict() for b in self.blocks if b.confidence < 1.0
            ],
        }

    def _reading_order(self, p: PageLayout) -> List[str]:
        """Return block ids in reading order for one page."""
        headers = [b for b in p.header_blocks() if b.role == "header"]
        footers = [b for b in p.footer_blocks() if b.role == "footer"]
        body = [b for b in p.blocks if b.role not in ("header", "footer")]
        if p.n_columns < 2:
            body.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
            # Only true running headers/footers go at the ends; a page-1 title
            # lying in the top strip must not be emitted twice.
            return ([b.id for b in headers] + [b.id for b in body] +
                    [b.id for b in footers])

        # A short caption can belong to a full-width table/figure even though
        # its own text bbox is narrow. Use the detected object region instead.
        for b in body:
            if b.role not in ("caption", "table_caption", "figure_caption"):
                continue
            for region in self.spanning_regions.get(p.page_no, []):
                vertical_gap = max(
                    0.0,
                    max(region[1], b.bbox[1]) - min(region[3], b.bbox[3]),
                )
                horizontal_overlap = min(region[2], b.bbox[2]) - max(region[0], b.bbox[0])
                if vertical_gap <= 100 and horizontal_overlap > 0:
                    b.column = None
                    break

        full = [b for b in body if b.column is None]
        left = [b for b in body if b.column == 0]
        right = [b for b in body if b.column == 1]
        full.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
        left.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
        right.sort(key=lambda b: (b.bbox[1], b.bbox[0]))

        # Treat full-width blocks as vertical barriers. Within each band between
        # two barriers, read the left column top-to-bottom and then the right
        # column. This preserves the usual two-column flow without moving a
        # mid-page spanning table/equation to the top of the page.
        result: List[str] = []
        band_start = float("-inf")
        for barrier in full:
            band_end = barrier.bbox[1]
            for column_blocks in (left, right):
                for b in column_blocks:
                    center_y = (b.bbox[1] + b.bbox[3]) / 2.0
                    if band_start <= center_y < band_end:
                        result.append(b.id)
            result.append(barrier.id)
            band_start = barrier.bbox[3]
        for column_blocks in (left, right):
            for b in column_blocks:
                center_y = (b.bbox[1] + b.bbox[3]) / 2.0
                if center_y >= band_start:
                    result.append(b.id)
        return [b.id for b in headers] + result + [b.id for b in footers]

    def _extract_tables(self) -> List[Dict[str, Any]]:
        tables: List[Dict[str, Any]] = []
        for p in self.pages:
            try:
                found = p.page.find_tables()
            except Exception:
                found = None
            if not found or not found.tables:
                continue
            for ti, tab in enumerate(found.tables):
                try:
                    cells = tab.extract()
                except Exception:
                    cells = []
                if not cells:
                    continue
                header_row = [str(c) for c in cells[0]] if cells else []
                rows = [[str(c) for c in row] for row in cells[1:]]
                bbox = list(tab.bbox) if hasattr(tab, "bbox") else []
                if bbox and (bbox[2] - bbox[0]) >= p.width * FULL_WIDTH_FRAC:
                    self.spanning_regions.setdefault(p.page_no, []).append(list(bbox))
                tables.append({
                    "id": f"table-{len(tables) + 1}",
                    "page": p.page_no,
                    "bbox": [round(float(v), 2) for v in bbox],
                    "n_rows": len(cells),
                    "n_cols": len(cells[0]) if cells else 0,
                    "header": header_row,
                    "rows": rows,
                    "source": "find_tables",
                    "confidence": 0.9,
                    "note": "auto-detected by PyMuPDF find_tables; verify against rendered page",
                })
        return tables

    def _extract_figures(self) -> List[Dict[str, Any]]:
        figures: List[Dict[str, Any]] = []
        for p in self.pages:
            images = p.page.get_images(full=True)
            for img in images:
                xref = img[0]
                try:
                    rects = p.page.get_image_rects(xref)
                except Exception:
                    rects = []
                for r in rects:
                    rect_values = list(r)
                    if (rect_values[2] - rect_values[0]) >= p.width * FULL_WIDTH_FRAC:
                        self.spanning_regions.setdefault(p.page_no, []).append(rect_values)
                    figures.append({
                        "id": f"fig-{len(figures) + 1}",
                        "page": p.page_no,
                        "bbox": [round(float(v), 2) for v in list(r)],
                        "image_xref": xref,
                        "caption": None,
                        "note": "image region; caption matched separately",
                    })
        # Attach captions by vertical proximity.
        for f in figures:
            for b in self.blocks:
                if b.page != f["page"]:
                    continue
                if b.role != "figure_caption" and b.role != "caption":
                    continue
                # Caption directly below figure.
                if b.bbox[1] >= f["bbox"][3] - 5 and (b.bbox[1] - f["bbox"][3]) < 80:
                    if f["caption"] is None:
                        f["caption"] = b.text
                        f["caption_block_id"] = b.id
        return figures


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", help="Path to the input PDF")
    ap.add_argument("--out", default=None, help="Output JSON path (default: INPUT.layout.json)")
    ap.add_argument("--text", default=None, help="Optional plain-text output path")
    ap.add_argument("--no-tables", action="store_true", help="Skip table detection")
    ap.add_argument("--max-pages", type=int, default=None, help="Only parse first N pages")
    args = ap.parse_args(argv)

    if not args.input:
        ap.print_help()
        return 2

    try:
        dl = DocumentLayout(args.input)
        dl.max_pages = args.max_pages
        dl.extract_tables_enabled = not args.no_tables
    except FileNotFoundError:
        print(f"FATAL: input not found: {args.input}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"FATAL: cannot open PDF: {exc}", file=sys.stderr)
        return 2

    try:
        result = dl.run()
    except RuntimeError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 3

    out_path = args.out or (args.input.rsplit(".", 1)[0] + ".layout.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)

    if args.text:
        with open(args.text, "w", encoding="utf-8") as fh:
            fh.write(result["full_text"])

    print(json.dumps({
        "status": "ok",
        "source": args.input,
        "output": out_path,
        "page_count": result["meta"]["page_count"],
        "n_blocks": len(result["blocks"]),
        "n_tables": len(result["tables"]),
        "n_figures": len(result["figures"]),
        "n_formulas": len(result["formulas"]),
        "n_sections": len(result["sections"]),
        "n_uncertain": len(result["uncertain"]),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
