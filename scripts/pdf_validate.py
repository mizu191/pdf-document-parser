#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pdf_validate.py — Cross-check layout extraction against pdftotext and report
character-level coverage (supports the "提得全 / 核得回" rubric).

Usage:
    python pdf_validate.py INPUT.pdf LAYOUT.json [--pdftotext-bin pdftotext]
                                                  [--out report.json]

Exit codes:
    0  validation completed (even with gaps)
    2  input missing
    3  pdftotext unavailable
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path


def norm(s: str) -> str:
    """Normalise for coverage comparison: NFKC + collapse whitespace."""
    s = unicodedata.normalize("NFKC", s or "")
    s = s.replace("\u00a0", " ")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def char_multiset(s: str) -> Counter:
    return Counter(ch for ch in s if not ch.isspace())


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input")
    ap.add_argument("layout_json")
    ap.add_argument("--pdftotext-bin", default="pdftotext")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    if not Path(args.input).exists():
        print(f"FATAL: PDF not found: {args.input}", file=sys.stderr)
        return 2
    if not Path(args.layout_json).exists():
        print(f"FATAL: layout JSON not found: {args.layout_json}", file=sys.stderr)
        return 2

    pdftotext = shutil.which(args.pdftotext_bin)
    if not pdftotext:
        # Fall back to a few common locations.
        for cand in ["pdftotext.exe", "/usr/bin/pdftotext", "/opt/bin/pdftotext"]:
            if Path(cand).exists():
                pdftotext = cand
                break
    if not pdftotext:
        print("FATAL: pdftotext not found on PATH", file=sys.stderr)
        return 3

    # Write pdftotext output next to the input (avoids Windows temp-dir issues).
    out_txt = Path(args.input).with_suffix(".pdftotext.txt")
    proc = subprocess.run(
        [pdftotext, "-layout", args.input, str(out_txt)],
        check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if not out_txt.exists() or out_txt.stat().st_size == 0:
        print("FATAL: pdftotext produced no output", file=sys.stderr)
        print("stderr:", proc.stderr.decode(errors="replace")[:500], file=sys.stderr)
        return 3

    pdftotext_text = norm(out_txt.read_text(encoding="utf-8", errors="replace"))
    try:
        os.remove(out_txt)
    except OSError:
        pass

    layout = json.loads(Path(args.layout_json).read_text(encoding="utf-8"))
    extracted = norm(layout.get("full_text", ""))

    ref_ms = char_multiset(pdftotext_text)
    ext_ms = char_multiset(extracted)

    # full_text deliberately excludes running headers/footers, while pdftotext
    # includes them. Subtract exactly the margin blocks recorded by the parser
    # so intentional separation is not misreported as missing body content.
    margin_ms = Counter()
    for block in layout.get("blocks", []):
        if block.get("role") in ("header", "footer"):
            margin_ms.update(char_multiset(norm(block.get("text", ""))))
    for ch, count in margin_ms.items():
        remaining = ref_ms.get(ch, 0) - count
        if remaining > 0:
            ref_ms[ch] = remaining
        else:
            ref_ms.pop(ch, None)

    missing = {ch: ref_ms[ch] - ext_ms.get(ch, 0) for ch in ref_ms}
    extra = {ch: ext_ms.get(ch, 0) - ref_ms.get(ch, 0) for ch in ext_ms}
    missing = {k: v for k, v in missing.items() if v > 0}
    extra = {k: v for k, v in extra.items() if v > 0}

    ref_chars = sum(ref_ms.values()) or 1
    coverage = 1.0 - sum(missing.values()) / ref_chars

    report = {
        "coverage_vs_pdftotext": round(coverage, 4),
        "pdftotext_chars": sum(ref_ms.values()),
        "extracted_chars": sum(ext_ms.values()),
        "excluded_margin_chars": sum(margin_ms.values()),
        "missing_chars": dict(sorted(missing.items(), key=lambda kv: -kv[1])[:50]),
        "extra_chars": dict(sorted(extra.items(), key=lambda kv: -kv[1])[:50]),
        "verdict": "ok" if coverage >= 0.99 else ("acceptable" if coverage >= 0.95 else "gap"),
        "note": (
            "Coverage compares the skill's full_text against pdftotext -layout "
            "after subtracting parser-recorded header/footer blocks. "
            "Characters 'missing' are present in pdftotext but absent from the "
            "skill output; 'extra' are the reverse. Multi-column order is NOT "
            "captured here — verify reading order against rendered pages."
        ),
    }

    out = args.out or (args.layout_json.rsplit(".", 1)[0] + ".validate.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
