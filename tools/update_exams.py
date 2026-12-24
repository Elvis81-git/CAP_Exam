#!/usr/bin/env python3
"""Discover, download and parse official CAP （國中教育會考） exam files.

Source: 心測中心 https://cap.rcpet.edu.tw/examination.html 「歷屆試題」.
Each year page (exam/{year}/{year}exam.html) links Google Drive files:
參考答案 / 國文科 / 英語（閱讀）/ 英語（聽力）ZIP (per-question mp3 +
listening PDF) / 數學科 / 社會科 / 自然科. Links are discovered from the
official page, never guessed. A year is published only when every paper
parses and validates. Output is manifest + one JSON per exam, crop
images and listening audio for lazy loading on GitHub Pages.
"""
from __future__ import annotations

import argparse
import io
import subprocess
import zipfile
import concurrent.futures
import datetime as dt
import json
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

import fitz  # PyMuPDF
from PIL import Image, ImageChops

BASE = "https://cap.rcpet.edu.tw/exam/{year}/{year}exam.html"
UA = {"User-Agent": "CAP-Exam-Automation/1.0 (school practice site updater)"}

# code -> (short name, full name, answer-table column header)
SUBJECTS = {
    "chi": ("國文", "國文科", "國文"),
    "engr": ("英文（閱讀）", "英語科（閱讀）", "閱讀"),
    "engl": ("英文（聽力）", "英語科（聽力）", "聽力"),
    "math": ("數學", "數學科", "數學"),
    "soc": ("社會", "社會科", "社會"),
    "sci": ("自然", "自然科", "自然"),
}
CATEGORIES = {k: v[0] for k, v in SUBJECTS.items()}
# Official year-page link labels per subject (103 uses 英語科 /
# 英語科聽力語音檔； 109 page has no listening link at all).
LINK_LABELS = {
    "chi": ("國文科",),
    "engr": ("英語(閱讀)", "英語科"),
    "engl": ("英語(聽力)", "英語科聽力語音檔(壓縮檔)-備註",
             "英語科聽力語音檔"),
    "math": ("數學科",),
    "soc": ("社會科",),
    "sci": ("自然科",),
}

OPTION_RE = re.compile(r"\(\s*([A-D])\s*\)")
QUESTION_RE = re.compile(r"(?m)^\s*(\d{1,2})\s*[.．、]\s*")
FIGURE_WORDS = (
    "如圖", "下圖", "圖(", "圖（", "圖一", "圖二", "圖三", "圖四", "圖五",
    "下表", "表(", "表（", "表一", "表二", "表三", "圖表", "示意圖",
    "電路圖", "流程圖", "座標圖", "統計圖", "地圖", "照片", "圖片",
    "圖形", "圖示", "圖中", "右圖", "左圖", "上圖",
    "picture", "Picture", "photo", "Photo",
)
GROUP_HINTS = (
    "題組", "閱讀下文", "閱讀下列", "依據下文", "依據下列", "請閱讀",
    "下文為", "下列文章", "閱讀測驗", "克漏字", "文意選填", "段落重組",
    "依據下表", "依據下圖",
)


def fetch(url, timeout=45, retries=3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last = e
            if isinstance(e, urllib.error.HTTPError) and e.code == 404:
                raise
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"fetch failed {url}: {last}")


def discover(year):
    """Return {label: drive_file_id} from the official year page."""
    html = fetch(BASE.format(year=year)).decode("utf-8", "ignore")
    out = {}
    for fid, label in re.findall(
            r'href="https://drive\.google\.com/file/d/([^/"]+)/[^"]*"'
            r'[^>]*>([^<]{1,40})', html):
        label = clean(label)
        if label and label not in out:
            out[label] = fid
    if "參考答案" not in out:
        raise RuntimeError(f"{year}: official page has no 參考答案 link "
                           f"(labels: {sorted(out)[:12]})")
    return out


def drive_url(file_id):
    return f"https://drive.google.com/uc?export=download&id={file_id}"


def expected_papers():
    return [(code, code, short, full)
            for code, (short, full, _h) in SUBJECTS.items()]


def source_key(cat, subj):
    return (cat, subj)


# Circled/enclosed markers (①②③, Ⓐ, ㊑...) carry meaning in stems
# and combination options, but NFKC folds them to bare digits/letters
# (115 商業與管理群專業一 Q8: "上述①甲公司...②乙公司" and options
# "(A)①1.1、②$160,000" became "上述1甲公司...2乙公司" /
# "1 1.1、2$160,000", the marker digit glued to the following
# number). Park them in supplementary private-use codepoints during
# normalization, then restore. Parenthesized forms like ⑴/⒈ are
# deliberately left to NFKC: "(1)"/"1." stay readable.
_PRESERVE_NFKC = (
    (0x2460, 0x2473),  # ①-⑳
    (0x24B6, 0x24E9),  # Ⓐ-ⓩ
    (0x24EA, 0x24EA),  # ⓪
    (0x24F5, 0x24FE),  # ⓵-⓾
    (0x2776, 0x2793),  # dingbat circled digits
    (0x3200, 0x32FF),  # enclosed CJK (㊑, ㈱...)
)
_PARK_BASE = 0xF0000


def _park_enclosed(text):
    return "".join(
        chr(_PARK_BASE + ord(c))
        if any(lo <= ord(c) <= hi for lo, hi in _PRESERVE_NFKC) else c
        for c in text)


def _unpark_enclosed(text):
    out = []
    for c in text:
        orig = ord(c) - _PARK_BASE
        if any(lo <= orig <= hi for lo, hi in _PRESERVE_NFKC):
            out.append(chr(orig))
        else:
            out.append(c)
    return "".join(out)


def clean(text):
    # Strip C0/C1 control characters (extraction artefacts such as
    # \u001b in 106-chi Q30 option D); keep newline/tab.
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "",
                  text or "")
    # Private-use glyphs are footnote markers (\uf026) / icon fonts in
    # these PDFs; they render as tofu boxes. Zero-width chars too.
    # (Circled digits are parked above U+F0000, outside this range.)
    text = re.sub(r"[\ue000-\uf8ff\u200b-\u200d\ufeff\ufffd]", " ", text)
    # English fill-in blanks extract as ideographic-space runs with
    # an underline drawing (115-engr Q1/Q4: "wearing\u2006\u3000\u3000\u3000\u2006."
    # -> "wearing .", every Q1-19 blank lost). Restore a visible
    # blank before NFKC folds \u3000 to a plain space. Mid-line runs
    # of 2+; line-start runs need 3+ so paragraph indents
    # ("\n\u3000\u3000早在史前時代...") stay indents.
    text = re.sub(r"(?<=\S)[\u2006\u2009 ]*\u3000{2,}[\u2006\u2009 ]*(?=\S)",
                  " ＿＿＿＿ ", text or "")
    text = re.sub(r"(^|\n)([ \t]*)\u3000{3,}[\u2006\u2009 ]*(?=\S)",
                  r"\1\2＿＿＿＿ ", text)
    text = _unpark_enclosed(
        unicodedata.normalize("NFKC", _park_enclosed(text)))
    text = text.replace("\u00ad", "").replace("ˉ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(" \n")


def join_lines(text):
    parts = []
    for para in re.split(r"\n\s*\n", text):
        lines = [clean(x) for x in para.splitlines() if clean(x)]
        if not lines:
            continue
        buf = lines[0]
        for line in lines[1:]:
            cjk = ("\u4e00" <= buf[-1] <= "\u9fff") and ("\u4e00" <= line[0] <= "\u9fff")
            buf += line if cjk else " " + line
        parts.append(clean(buf))
    return "\n".join(parts)


_ELEMENTS = {
    "H", "He", "Li", "Be", "B", "C", "N", "O", "F", "Ne", "Na", "Mg",
    "Al", "Si", "P", "S", "Cl", "Ar", "K", "Ca", "Cr", "Mn", "Fe",
    "Co", "Ni", "Cu", "Zn", "Br", "Ag", "Sn", "I", "Ba", "Pt", "Au",
    "Hg", "Pb",
}
_CHEM_BLACKLIST = {"B2B", "B2C", "C2C", "O2O", "P2P"}


def _chem_token_sub(m):
    token = m.group(0)
    if token in _CHEM_BLACKLIST:
        return token
    parts = re.findall(r"[A-Z][a-z]?|\d+", token)
    if "".join(parts) != token:
        return token
    elems = [p for p in parts if not p.isdigit()]
    if len(elems) < 2 or not any(p.isdigit() for p in parts):
        return token
    if any(e not in _ELEMENTS for e in elems):
        return token
    return re.sub(r"([A-Za-z])(\d+)", r"\1<sub>\2</sub>", token)


def restore_scripts(text):
    """Restore flattened super/subscripts as <sup>/<sub> (conservative)."""
    t = text or ""
    if not t:
        return t
    # Scientific notation: × 10 13 / × 10– 7 (minus is the exponent sign).
    t = re.sub(r"(×\s*10)\s*[-–−]\s*(\d{1,2})(?!\d)",
               r"\1<sup>-\2</sup>", t)
    t = re.sub(r"(×\s*10)\s+(\d{1,2})"
               r"(?=\s*(?:[，。,;；)）]|$|[\u4e00-\u9fff]"
               r"|(?:ppb|ppm|kgf|kg|cm|mm|km|mol|Pa|m|L|W|J|g)\b))",
               r"\1<sup>\2</sup>", t)
    # Standalone 10–7 before a CJK unit (en-dash is not a range here).
    t = re.sub(r"\b10\s*[–−]\s*(\d{1,2})(?=\s*[\u4e00-\u9fff])",
               r"10<sup>-\1</sup>", t)
    # Unit negative exponents after a middle dot: W · m- 2 · °C - 1,
    # g · cm-3, kg ∙ m–3. The dot requirement keeps variable
    # subtraction like "m - 2" untouched.
    t = re.sub(r"°C\s*[-–−]\s*1\b", "°C<sup>-1</sup>", t)
    t = re.sub(r"([·∙・]\s*)(cm|mm|km|mol|kg|m|g|s|h|W|J|Pa|K|L)"
               r"\s*[-–−]\s*([123])\b", r"\1\2<sup>-\3</sup>", t)
    # Area/volume: "100 m 2" (number + unit + bare 2/3 before CJK/end).
    t = re.sub(r"(\d+(?:\.\d+)?\s*)(cm|mm|km|m)\s+([23])"
               r"(?=\s*(?:[，。,;；?？)）]|$|[\u4e00-\u9fff]))",
               r"\1\2<sup>\3</sup>", t)
    # Area unit without a leading number: "面積應設計為多少 m 2?"
    # (115 化工群專業一 Q50).
    t = re.sub(r"(?<=[\u4e00-\u9fff]\s)(cm|mm|km|m)\s+([23])"
               r"(?=\s*[?？，。,;；)）])", r"\1<sup>\2</sup>", t)
    # Unit exponent after a slash: "10 m / s 2", "210 kgf / cm 2",
    # "g / m 2", "9.0 g / cm 3", "43 kg / mm 2", "10 rad / s 2",
    # "10 m/s 2". Require a number/unit before the slash so plain
    # division of variables is untouched.
    t = re.sub(r"((?:\d+(?:\.\d+)?|kgf|rad|kg|cm|mm|km|mol|Pa|Wb|N|W|J|m|g|s|個)"
               r"\s*/\s*)(cm|mm|km|m|s|h)\s+([23])(?!\d)",
               r"\1\2<sup>\3</sup>", t)
    # Glued volume/area after a number: "0.00314 m3 ∙ s-1" (115
    # 化工群專業一 Q45 group stem), "5 cm3". The following-context
    # requirement keeps model names like "M3" (no leading number)
    # and codes like "3m3" alone.
    t = re.sub(r"(\d+(?:\.\d+)?\s*)(cm|mm|km|m)([23])"
               r"(?=\s*(?:[，。,;；)）·∙・]|$|[\u4e00-\u9fff]))",
               r"\1\2<sup>\3</sup>", t)
    # Glued unit exponent after a slash at option end:
    # "30 g/cm3" (114 CAP sci Q11 option D).
    t = re.sub(r"(/\s*)(cm|mm|km|m)([23])"
               r"(?=\s*(?:[，。,;；)）]|$|[\u4e00-\u9fff]))",
               r"\1\2<sup>\3</sup>", t)
    # Radical lost before an electrical unit: "220 3 V" for 220√3 V
    # (112 電機類專業二 Q30), options "5 2 A" for 5√2 A. A bare
    # single digit 2-9 between a number and V/A/Ω is the radicand;
    # the √ itself is a vector drawing in these papers.
    t = re.sub(r"(?<![\d.])(\d+(?:\.\d+)?)\s+([2-9])\s+(V|A|Ω)(?![A-Za-z])",
               r"\1√\2 \3", t)
    # log base: log 10 ( x ) -> log<sub>10</sub>( x )
    t = re.sub(r"\blog\s+(2|3|5|10)\s*\(", r"log<sub>\1</sub>(", t)
    # Chemical formulas, spaced first: C 3 H 8 / C 2 H 6 / CH 4 / CO 2.
    def _spaced_pair(m):
        e1, n1, e2, n2 = m.groups()
        if e1 in _ELEMENTS and e2 in _ELEMENTS:
            return f"{e1}<sub>{n1}</sub>{e2}<sub>{n2}</sub>"
        return m.group(0)
    # Note: \b fails between a digit and a CJK character (both are
    # word characters), so "0.1 M AgNO3標準水溶液" (113 化工群專業二
    # Q49 group stem) was missed. Use ASCII-only boundaries instead.
    t = re.sub(r"(?<![A-Za-z0-9])([A-Z][a-z]?)\s+(\d{1,2})\s+"
               r"([A-Z][a-z]?)\s+(\d{1,2})(?![A-Za-z0-9])",
               _spaced_pair, t)
    t = re.sub(r"(?<![A-Za-z0-9])(CH|CO|NH|SO|NO)\s+(\d)(?![A-Za-z0-9])",
               r"\1<sub>\2</sub>", t)
    t = re.sub(r"(?<![A-Za-z0-9])H\s+2\s+(O|S)(?![A-Za-z0-9])",
               r"H<sub>2</sub>\1", t)
    # Chemical formulas, compact: CO2, H2SO4, C8H18 (validated elements).
    t = re.sub(r"(?<![A-Za-z0-9])(?:[A-Z][a-z]?\d*){2,}(?![A-Za-z0-9])",
               _chem_token_sub, t)
    # Single-element diatomic formulas.
    t = re.sub(r"(?<![A-Za-z0-9])(H|O|N|F|Cl|Br|I)(2)(?![A-Za-z0-9])",
               r"\1<sub>\2</sub>", t)
    # Coefficient + variable power: 27t 2 + 52t -> 27t<sup>2</sup> + 52t.
    t = re.sub(r"\b(\d+)([a-z])\s+([2-9])(?=\s*[+\-−=,，。])",
               r"\1\2<sup>\3</sup>", t)
    # Parenthesised base with flattened exponent: ( 5x −2 )2 的因式分解
    # (113-math Q10), (x+3)2 的圖形, (−3)3 之值, (−3)4 − ... The
    # following-context requirement (CJK particle / operator / end)
    # keeps ordinary ")2" sequences such as list numbering alone.
    t = re.sub(r"(\([^\n)]*[\dA-Za-z]\s*\))\s*([2-9])"
               r"(?=\s*(?:[，。?？的之為是]|$|[+\-−×÷=]))",
               r"\1<sup>\2</sup>", t)
    return t



# Page header/footer furniture. Extraction often merges furniture into the
# last option of a page (e.g. "...(D) 1/2 115年四技數學(A)共同科目" or
# "國文 共同科目 共12頁 公告試題僅供參考"), so cut from the marker onward
# instead of only dropping whole lines that match exactly.
FURNITURE_RE = re.compile(
    r"公告試題僅供參考"
    r"|\d{3}\s*年國中教育會考"
    r"|請翻頁繼續作答"
    r"|試題結束"
    r"|【以下空白】"
    r"|共\s*\d+\s*頁"
    r"|第\s*\d+\s*頁\s*共\s*\d+\s*頁"
)


def strip_page_furniture(text, year):
    raw_lines = text.splitlines()
    nonempty = [i for i, x in enumerate(raw_lines) if clean(x)]
    edge = {nonempty[0], nonempty[-1]} if nonempty else set()
    lines = []
    for idx, line in enumerate(raw_lines):
        s = clean(line)
        if not s:
            lines.append("")
            continue
        # Standalone digit line: page number only at page edge; in the
        # middle it is usually a superscript exponent (e.g. 115 math(A)
        # Q15 options' "5" on its own line) and must not be deleted.
        if idx in edge and re.fullmatch(r"-?\s*\d+\s*-?", s):
            continue
        if re.fullmatch(r"第\s*\d+\s*頁.*", s):
            continue
        m = FURNITURE_RE.search(line)
        if m:
            line = line[:m.start()].rstrip(" \t-–—")
            if not clean(line):
                continue
            s = clean(line)
        # Standalone header line, e.g. "國文 共同科目" / "數學(A) 共同科目"
        # (also what remains after cutting "共12頁 公告試題僅供參考").
        if re.fullmatch(r"[\u4e00-\u9fffA-Za-z()（）]{1,20}\s*"
                        r"(共同科目|試題本)", s):
            continue
        lines.append(line)
    return "\n".join(lines)




def _formula_drawing_spans(drawings, page_width):
    """Radical signs and system braces drawn as vector paths.

    In CAP math papers √ and { are not in the text layer at all:
    115 math Q3 "若 √504 的最簡根式為 a√b" extracts as
    "若 504 的最簡根式為 a b" and Q1's brace grouping
    x+2y=5 / 2x-2y=1 vanishes, running the equations together.
    A radical is a small filled check-like glyph (8 path items,
    ~7-9pt wide, ~11-16pt tall in 104-115 CAP math) with the
    vinculum stroke starting at its top-right corner; a brace is a
    tall narrow filled glyph (~5pt wide, ~34pt tall, many items).
    Record positions so affected questions get a crop image.
    Returns (radical_spans, brace_spans)."""
    strokes = [d["rect"] for d in drawings
               if d["type"] == "s" and d["rect"].height <= 1.5
               and 5 <= d["rect"].width <= 80]
    radical_spans, brace_spans = [], []
    for d in drawings:
        if d["type"] not in ("f", "fs"):
            continue
        r = d["rect"]
        span = {"x0": r.x0, "y0": r.y0,
                "column": 0 if r.x0 < page_width / 2 else 1}
        if 5 <= r.width <= 10 and 9 <= r.height <= 18                 and len(d["items"]) <= 10 and any(
                    abs(s.y0 - r.y0) < 2 and abs(s.x0 - r.x1) < 3
                    for s in strokes):
            radical_spans.append(span)
        elif 3 <= r.width <= 8 and 24 <= r.height <= 45                 and len(d["items"]) >= 10:
            brace_spans.append(span)
    return radical_spans, brace_spans


def pdf_pages(path):
    doc = fitz.open(path)
    pages = []
    for i, page in enumerate(doc, start=1):
        images = []
        for img in page.get_image_info(xrefs=True):
            bbox = img.get("bbox") or (0, 0, 0, 0)
            w, h = abs(bbox[2] - bbox[0]), abs(bbox[3] - bbox[1])
            if w >= 35 and h >= 25:
                images.append({"width": round(w, 1), "height": round(h, 1)})
        # Super/subscript spans: body text is ~12pt, exponents/indices
        # are ~7pt. Text extraction displaces or drops them (115
        # math(A) Q15: 100(0.88)^5 extracts as "100(0.88 )"), so record
        # their positions to flag affected questions for crop images.
        script_spans = []
        text_spans = []
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                for s in line["spans"]:
                    t = clean(s["text"])
                    if t:
                        text_spans.append((t, s["bbox"]))
                    if s["size"] <= 9.5 and t and len(t) <= 4 \
                            and t not in {"ˉ", "-", "−"}:
                        script_spans.append({
                            "text": t, "x0": s["bbox"][0],
                            "y0": s["bbox"][1],
                            "column": 0 if s["bbox"][0] < page.rect.width / 2 else 1,
                        })
        # Fraction bars: a short horizontal rule with a short span
        # directly above (numerator) and below (denominator). Unlike
        # exponents, fraction parts are full-size (~12pt), so the
        # script-span check misses them; sorted extraction then merges
        # numerator/denominator into neighbouring options (115
        # math(A) Q8: (A)2 (B)3/2 (C)1 (D)1/2 extracted as
        # A:"2 3" B:"2" C:"1 1" D:"2"). Record bar positions so
        # affected questions get a crop image.
        drawings = page.get_drawings()
        radical_spans, brace_spans = _formula_drawing_spans(
            drawings, page.rect.width)
        fraction_spans = []
        for d in drawings:
            r = d["rect"]
            if not (4 <= r.width <= 60 and r.height <= 1.5):
                continue
            def _near(above):
                for t, (x0, y0, x1, y1) in text_spans:
                    # Numerator/denominator are short math tokens.
                    # Underlined CJK option words ("(A)埃及" with a
                    # rule under 埃及, 115-soc Q6) otherwise look
                    # like fraction bars and flag clean questions.
                    if len(t) > 8 or not any(c.isdigit() for c in t) \
                            or not re.fullmatch(
                                r"[0-9A-Za-z.+\-()√/ ]+", t):
                        continue
                    if x1 < r.x0 - 4 or x0 > r.x1 + 4:
                        continue
                    # Fraction digit bboxes overlap the bar itself
                    # (106-math Q6: bar y=279, denominator y0=276),
                    # so allow several points of overlap.
                    if above and -8 <= r.y0 - y1 <= 8:
                        return True
                    if not above and -8 <= y0 - r.y1 <= 8:
                        return True
                return False
            if _near(True) and _near(False):
                fraction_spans.append({
                    "x0": r.x0, "y0": r.y0,
                    "column": 0 if r.x0 < page.rect.width / 2 else 1,
                })
        pages.append({
            "number": i, "text": page.get_text("text"),
            "textSorted": page.get_text("text", sort=True),
            "images": images, "drawings": len(drawings),
            "scriptSpans": script_spans,
            "fractionSpans": fraction_spans,
            "radicalSpans": radical_spans,
            "braceSpans": brace_spans,
        })
    return pages


def subject_full_name(pages, subj, fallback):
    if fallback:
        return fallback
    first = clean(pages[0]["text"]) if pages else ""
    m = re.search(r"專業科目\s*[（(]([一二])[）)]\s*[:：]?\s*([^\n【]{2,90})", first)
    if m:
        name = clean(m.group(2)).replace(" ", "")
        name = re.split(r"【|注意事項", name)[0]
        return f"專業科目({m.group(1)})：{name}"
    return "專業科目(一)" if subj == "1" else "專業科目(二)"


def parse_answer_table(path):
    """Parse 參考答案一覽表： columns 國文/閱讀/聽力/數學/社會/自然.

    Column x-centers come from the header words themselves; each row is
    a question number followed by one letter per subject (blank when the
    subject has fewer questions). Returns {subject_code: {n: answer}}.
    """
    doc = fitz.open(path)
    headers = {v[2]: k for k, v in SUBJECTS.items()}
    headers["(閱讀)"] = "engr"
    headers["（閱讀）"] = "engr"
    centers = {}
    rows = {}
    for page in doc:
        words = page.get_text("words")
        for x0, y0, x1, y1, w, *_ in words:
            if w in headers:
                centers[headers[w]] = (x0 + x1) / 2
        if len(centers) < 4:
            continue
        numbers = [(y0, int(w)) for x0, y0, x1, y1, w, *_ in words
                   if re.fullmatch(r"\d{1,2}", w) and x0 < 130]
        for ny, n in numbers:
            for x0, y0, x1, y1, w, *_ in words:
                if abs(y0 - ny) > 6 or x0 < 130:
                    continue
                if not re.fullmatch(r"[A-D]{1,4}|送分|一律給分", w):
                    continue
                cx = (x0 + x1) / 2
                code = min(centers, key=lambda c: abs(centers[c] - cx))
                if abs(centers[code] - cx) < 45:
                    rows.setdefault(code, {})[n] = w
    doc.close()
    return rows


def parse_answers(path):
    return parse_answer_table(path)


def option_sequence(body, n_options=4):
    # Two-column layouts may extract options out of order (e.g. B A C D).
    first = {}
    for m in OPTION_RE.finditer(body):
        if m.group(1) in "ABCD"[:n_options]:
            first.setdefault(m.group(1), m)
    if len(first) != n_options:
        return [first[k] for k in sorted(first, key=lambda k: first[k].start())]
    return sorted(first.values(), key=lambda m: m.start())


def _strip_trailing_figure_labels(raw_d, other_options):
    """Figure label text often sits at the end of a page's text layer,
    after the last question's (D) option (e.g. 115 math(A) Q12:
    "(D) 35" followed by Q11 figure labels "x / y / 輸入密碼").
    Strip such a tail only when it is clearly label-like: short lines,
    no sentence punctuation, contains a CJK word or single-char labels,
    while (A)-(C) and the (D) head are all short complete options."""
    lines = [clean(x) for x in raw_d.splitlines() if clean(x)]
    if len(lines) < 2:
        return raw_d
    head, tail = lines[0], lines[1:]
    others = [clean(v) for v in other_options.values()]
    if not others or any(not o or len(o) > 20 for o in others):
        return raw_d
    if len(head) > 20 or head[-1] in "=+−-×÷/<>≤≥":
        return raw_d
    tail_text = "".join(tail)
    if any(len(x) > 8 for x in tail) or len(tail_text) > 24:
        return raw_d
    if re.search(r"[。？！；：、]", tail_text):
        return raw_d
    cjk = sum(1 for c in tail_text if "\u4e00" <= c <= "\u9fff")
    if cjk < 2 and not all(len(x) == 1 for x in tail):
        return raw_d
    return head



def clean_leakage(text):
    """Remove page-number / broadcast-end leakage from extracted text.

    Last option on a page often absorbs the printed page number
    ("Parents.\n5", "英國\n13": 43+14 questions in Gemini scan) and
    listening last options absorb 聽力試題播音完畢. Also cut
    next-group announcements absorbed into an option tail."""
    t = text or ""
    # 104-engl Q21 uses 播音結束 instead of 播音完畢.
    t = re.split(r"聽力試題播音(?:完畢|結束)|播音(?:完畢|結束)", t)[0]
    # Next-group announcement absorbed after a complete option.
    t = re.split(
        r"(?:\n|\s)(?=(?:請閱讀以下|閱讀以下短文|請閱讀下列|閱讀下列敘述|"
        r"請回答第\s*\d+\s*[~～\-–—]\s*\d+\s*題|"
        r"回答第\s*\d+\s*[~～\-–—]\s*\d+\s*題))", t)[0]
    # Next-group announcement glued directly onto the option with no
    # separator (108-chi Q46 D: "...皆可生長以下是兩篇...回答47~48題:").
    m = re.search(
        r"(請閱讀以下|閱讀以下|請閱讀下列|閱讀下列|"
        r"以下是[^，。]{0,14}(?:短文|文章|選文)|二、題組|題組[:：])"
        r"[^。]{0,34}回答\s*\d+\s*[~～\-–—]\s*\d+\s*題", t)
    if m and m.start() >= 4:
        t = t[:m.start()]
    # English-reading group range marker absorbed into the last
    # option ("...that day. likely 可能 (28-31)"): cut the marker and
    # any footnote gloss stranded before it.
    m = re.search(r"\s*\(\d{1,2}\s*[-~～]\s*\d{1,2}\)", t)
    if m and m.start() >= 2:
        t = t[:m.start()]
        t = re.sub(r"(?<=[。．.!！?？])\s*[A-Za-z][A-Za-z ]{0,24}"
                   r"[\u4e00-\u9fff]{2,4}\s*$", "", t)
    # Next page's table row absorbed after the option
    # (112-soc Q24 D: "由行政院院長提請總統任命\n6 70,000").
    t = re.sub(r"\s*\n\s*\d{1,2}\s+[\d,]+\s*$", "", t)
    # Trailing standalone page number on its own line/paragraph.
    t = re.sub(r"\s*\n\s*\d{1,2}\s*$", "", t)
    t = re.sub(r"(?<=[。．.!！?？])\s*\d{1,2}\s*$", "", t) \
        if "\n" in t else t
    return t.strip(" \n")


def _exotic_count(text):
    """Chars from scripts that never occur in CAP papers (Indic,
    Arabic, Thai, Hebrew...): extraction garble of a figure/font
    region, e.g. 110-chi Q6 poem box and Q33/Q38 table options."""
    n = 0
    for c in text or "":
        o = ord(c)
        if o < 0x250 or 0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF \
                or 0xFF00 <= o <= 0xFFEF or 0x2000 <= o <= 0x2BFF \
                or 0x3040 <= o <= 0x30FF or 0x3100 <= o <= 0x312F \
                or 0x3200 <= o <= 0x32FF or 0x370 <= o <= 0x3FF:
            continue
        n += 1
    return n

def _truncate_leaked_last_option(options):
    """Last option absorbed the next passage/figure text.

    Gemini scan: 26 questions where opt_D contains the whole next
    reading passage glued after a short complete option (104-chi
    Q35/Q37, 105-engr Q22...). Truncate only on strong evidence;
    uncertain cases keep their text and get a crop via _is_garbled.
    """
    if len(options) < 3:
        return options
    last_key = sorted(options)[-1]
    last = options[last_key]
    others = [options[k] for k in sorted(options)[:-1]]
    lens = [len(o) for o in others]
    if not lens or max(lens) == 0 or max(lens) >= 80:
        return options
    if len(last) <= 120 or len(last) <= 3 * max(lens):
        return options
    avg = sum(lens) / len(lens)
    cut = None
    first_line = last.split("\n")[0].strip()
    if 4 <= len(first_line) <= max(lens) * 2 + 15 \
            and len(first_line) < len(last) / 2:
        cut = first_line
    elif len(set(lens)) == 1 and lens[0] >= 4:
        # A-C identical length (common in chi): D's real option is
        # the same length, passage starts right after it.
        cut = last[:lens[0]].strip()
    else:
        lo, hi = int(avg * 0.6), int(avg * 2.2) + 20
        m = re.search(r"[。！？.!?]", last[lo:hi])
        if m:
            cut = last[:lo + m.start() + 1].strip()
    if cut and len(cut) >= 2:
        options = dict(options)
        options[last_key] = cut
    return options


def _strip_last_option_pagenum(text):
    # After sentence punctuation a trailing 1-2 digit number is the
    # page number; after CJK only a single digit on a long option
    # (115-chi Q25 D), so "將 30 改為 55" (104-sci Q34 D) survives.
    t = re.sub(r"(?<=[。．.!！?？])\s+\d{1,2}\s*$", "", text or "")
    if len(t) > 15:
        t = re.sub(r"(?<=[\u4e00-\u9fff])\s+\d\s*$", "", t)
    return t


def split_options(body, n_options=4):
    seq = option_sequence(body, n_options)
    if len(seq) != n_options:
        return clean(body), {}, [m.group(1) for m in seq]
    question = restore_scripts(clean_leakage(
        join_lines(body[:seq[0].start()])))
    options = {}
    for i, m in enumerate(seq):
        end = seq[i + 1].start() if i < len(seq) - 1 else len(body)
        raw = body[m.end():end]
        # Footnote gloss box absorbed after an option, introduced
        # by the private-use book marker (115-chi Q10 D: "隸書
        # \uf026 1.古文：上古的文字..."). The gloss is not part of
        # the option; cut at the marker (clean() would only blank
        # the marker and leave the gloss glued to the option).
        _fm = raw.find("\uf026")
        if _fm >= 2:
            raw = raw[:_fm]
        if i == len(seq) - 1:
            raw = _strip_trailing_figure_labels(
                raw, {k: v for k, v in options.items()})
        options[m.group(1)] = restore_scripts(
            clean_leakage(join_lines(raw)))
    # Last option on a page absorbs the printed page number on the
    # same line (109-engr Q27 D "...across the country. 7",
    # 113-engl Q13 C "Take a taxi. 3", 115-chi Q25 D "...稍縱即逝 6").
    # Only the last option, and only after sentence punctuation or a
    # CJK character: a full-bank audit showed no legitimate visible
    # last option ends that way.
    _lk = sorted(options)[-1]
    options[_lk] = _strip_last_option_pagenum(options[_lk])
    options = _truncate_leaked_last_option(options)
    return question, options, list(options)


def _is_soup(segment):
    """Dense digit/letter soup, e.g. graph axis labels merged into an
    option: "1 x y -1 O -2 x y -1 O -2 -1 ...". Real English sentences
    have longer word tokens, so they do not trip this."""
    s = clean(segment)
    if len(s) < 30:
        return False
    cjk = sum(1 for c in s if "\u4e00" <= c <= "\u9fff")
    if cjk / len(s) > 0.15:
        return False
    tokens = s.split()
    if len(tokens) < 8:
        # No spaces at all but long and mostly digits/letters: merged
        # fraction/footer soup like "1xy-10-2xy-10-2-1xy-101-2-1-2".
        alnum = sum(c.isalnum() for c in s)
        return alnum / len(s) > 0.7 and sum(c.isdigit() for c in s) >= 8
    short = sum(1 for t in tokens if len(t) <= 2)
    return short / len(tokens) > 0.7


def _is_garbled(q, late=True):
    parts = [q.get("question", "")] + list(q.get("options", {}).values())
    text = " ".join(parts)
    if FURNITURE_RE.search(text):
        return True
    if any("\ue000" <= c <= "\uf8ff" for c in text):  # private-use glyphs
        return True
    if any(_is_soup(p) for p in parts):
        return True
    # One option far longer than the rest with little CJK: merged
    # figure/footer text (legit long Chinese options keep CJK density).
    opts = [clean(v) for v in q.get("options", {}).values() if clean(v)]
    if len(opts) == 4:
        lens = sorted(len(o) for o in opts)
        longest = max(opts, key=len)
        cjk = sum(1 for c in longest if "\u4e00" <= c <= "\u9fff")
        if lens[3] >= 40 and lens[3] > 4 * max(lens[1], 1) \
                and cjk / max(len(longest), 1) < 0.15:
            return True
    # Figure caption leaked at the end of an option, e.g.
    # "...順序為視點 → 投影面 → 物體 右側視圖" or "...1→3→6 圖 ( 十一 )".
    for opt in q.get("options", {}).values():
        o = clean(opt)
        if len(o) > 12 and re.search(
                r"\s[圖表]\s*[（(][一二三四五六七八九十\d]+[）)]\s*$", o):
            return True
        if len(o) > 15 and re.search(
                r"\s[\u4e00-\u9fff]{2,6}(視圖|剖面圖|立體圖|示意圖)\s*$", o):
            return True
    # (D) far longer than short (A)-(C): trailing figure-label leak that
    # the stripper could not confidently remove, e.g. "35 x y 輸入密碼".
    options = q.get("options", {})
    if len(options) == 4:
        others = [clean(options.get(k, "")) for k in "ABC"]
        d = clean(options.get("D", ""))
        # Only when (A)-(C) are short non-CJK (numeric/letter) options
        # and (D) gained a CJK tail: legit long Chinese (D) options
        # have Chinese (A)-(C) too.
        if all(0 < len(o) <= 8 for o in others) \
                and not any("\u4e00" <= c <= "\u9fff"
                            for o in others for c in o) \
                and len(d) >= 12 \
                and len(d) > 2.5 * max(len(o) for o in others) \
                and re.search(r"\s.*[\u4e00-\u9fff]{2,}", d):
            return True
    # Superscript exponent displaced to the front of an option, e.g.
    # "5 100(0.88 )" for 100(0.88)^5, or inside the parenthesis
    # "100(0.88 5 )".
    for opt in q.get("options", {}).values():
        o = clean(opt)
        if re.match(r"^\d{1,2}\s+\d+\s*\(", o) or re.search(
                r"\(\s*[\d.]+\s+\d{1,2}\s*\)", o):
            return True
    # Displaced exponents / coefficient soup in the stem. Content-order
    # extraction moves super/subscripts away from their base (115
    # math(A) Q21: "(x-2)^2+(y+2)^2=4, L:3x-4y+1=0" extracts as
    # "2 2 ( 2) ( 2) 4 x y - + + = ... 3 4 1 0 x y - + + ="), and
    # sorted extraction leaves them trailing ("( x - 2) 2 + ...",
    # "x 2 + y 2 = 25"). Either way the printed formula is not
    # faithfully readable, so flag for a crop image. Patterns are
    # math-specific; audited against 112-115 (8,148 questions) with
    # hits essentially only in math/engineering/chemistry stems.
    stem = "\n".join([q.get("groupStem", ""), q.get("question", "")])
    if re.search(r"(?:\b\d{1,2}\s+){2,}\(", stem):
        return True  # exponent cluster before formula: "2 2 ( 2)..."
    if re.search(r"(?:\b\d\b\s+){2,}(?:[a-zA-Z]{1,2}\s+){1,3}"
                 r"[+\-−–]\s*[+\-−–]?\s*=", stem):
        return True  # coefficients separated: "3 4 1 0 x y - + + ="
    if re.search(r"\)\s*\d{1,2}\s*[+\-−–=]", stem):
        return True  # trailing exponent: "( x - 2) 2 + ..."
    if re.search(r"\b[a-z]\s+\d\s*[+\-−–=]", stem):
        return True  # trailing exponent: "x 2 + y 2 = 25"
    if re.search(r"[=<>≤≥]\s*[+\-−–]?\s*[，。、；,](?!\d)", stem):
        return True  # missing operand: "alpha*beta = ,", "i = -。" (root lost)
    if re.search(r"\(\s*\d+\s*\)\s*\(\s*\d+\s*\)", stem):
        return True  # variables displaced out: "( 2) ( 2) x y"
    if re.search(r"\(\s*\)\s*[fg]\s*[a-z]\b", stem):
        return True  # function displaced: "( ) f x" for f(x)
    # Radical sign lost: it is a vector drawing, not text, in CAP
    # math papers (115 math Q3: "若 √504 的最簡根式為 a√b" extracts
    # as "若 504 的最簡根式為 a b"). A 根式 question with no √
    # anywhere in stem/options cannot be read as printed.
    if "根式" in stem and "√" not in text:
        return True
    # System brace lost (also a drawing): the two equations run
    # together (115 math Q1: "聯立方程式 x + 2y = 5 2x − 2y = 1"),
    # or vanish entirely (110 math Q3). Papers where { extracts
    # as text keep it and are not flagged by this rule.
    if "聯立方程式" in stem and "{" not in stem:
        return True
    # Exotic-script garble (figure/font region extracted as random
    # Indic/Arabic/Thai glyphs): 110-chi Q6/Q33/Q38.
    if _exotic_count(text) >= 6 or _exotic_count(
            q.get("groupStem", "")) >= 6:
        return True
    # Side-box two-column interleave: stem refers to 右列/左列資料
    # and the box text is woven into stem/options (115-chi Q4).
    if re.search(r"[左右]列", stem):
        return True
    # Fraction flattened into stem/option text: "( 3 2 × 4 )",
    # "含量的3 2" (105-math Q2, 115-sci Q49).
    if re.search(r"\(\s*\d+\s+\d+\s*[×÷+\-−]", stem):
        return True
    for opt in q.get("options", {}).values():
        if re.search(r"的\d+\s+\d+\s*$", clean(opt)):
            return True
    # Circled numbers lost leaving duplicated words:
    # "算法與算法" for 算法①與算法② (113-math Q24).
    if re.search(r"([\u4e00-\u9fff]{2})與\1", stem):
        return True
    # Last option absorbed the next passage/figure text and the
    # truncator could not confidently cut it (104-chi Q37 D is
    # 789 chars against 23-char A-C): crop hides the polluted text.
    _opts = q.get("options", {})
    if len(_opts) >= 3:
        _last = clean(_opts[sorted(_opts)[-1]])
        _others = [len(clean(_opts[k])) for k in sorted(_opts)[:-1]]
        if _others and 0 < max(_others) < 80 and len(_last) > 120 \
                and len(_last) > 3 * max(_others):
            return True
    # Fraction options flattened to digit pairs: probability /
    # arithmetic questions whose options are all "1 5"-style pairs
    # (106-math Q6, 108-math Q1/Q14, 109-math Q3, 113-math Q6).
    _raw = [clean(v) for v in _opts.values()]
    if len(_raw) == 4 and all(
            re.fullmatch(r"-?\d+ -?\d+", o) for o in _raw) \
            and re.search(r"機率|算式|分數|之值為何", stem):
        return True
    # Fraction with variable denominator flattened and inverted:
    # "最簡分數分別為 10 a 、18 b" for a/10, b/18 (113-math Q15).
    if "分數" in stem and re.search(r"\d+\s+[a-z]\s*[、,，]", stem):
        return True
    # Stem refers to a poem/passage that extraction dropped
    # entirely (110-chi Q6: poem box garbled away, only the
    # question sentence remains, no group stem): crop shows it.
    if not clean(q.get("groupStem", "")) \
            and len(clean(q.get("question", ""))) < 55 \
            and re.search(r"這首詩|本詩|本文|上文|右側|左側",
                          q.get("question", "")):
        return True
    # Symbol glyphs lost inside quotes: check/cross/circle marks
    # are drawings, not text (115-soc Q10: 畫上「✓」/「✗」/「○」
    # extracts as 畫上「 」). 「」中 is a legit reference to the
    # quoted character, so exclude that form.
    if re.search(r"「\s*」(?![中內裡])|『\s*』(?![中內裡])", text):
        return True
    # Boxed 資料/介紹 passage dropped entirely: image-only box
    # (115-chi Q8 《第十二夜》簡介) or box text extracted at page
    # end into another question (115-sci Q2 物質介紹). Only the
    # short question sentence remains, with no group stem.
    if not clean(q.get("groupStem", "")) \
            and len(clean(q.get("question", ""))) < 60 \
            and re.search(r"根據資料|依資料|根據上文|依上文",
                          q.get("question", "")):
        return True
    if re.search(r"(介紹|資料|說明|內容|敘述)[:：]\s*"
                 r"(上述|根據|請問|下列)", q.get("question", "")):
        return True
    # Duplicate options (whitespace-insensitive): extraction lost the
    # distinguishing part (fraction bar, exponent, sign, waveform).
    # Legitimately identical options are vanishingly rare, and a crop
    # image is the safe fallback. E.g. 115 math(A) Q8 after footer
    # stripping: A:"2 3" B:"2" C:"1 1" D:"2" (B == D).
    opts = ["".join(clean(v).split())
            for v in q.get("options", {}).values()]
    if len(opts) >= 3 and all(opts) and len(set(opts)) < len(opts):
        return True
    # Fraction split across option lines: every option is a bare
    # number or digit pair, but token counts differ (some options
    # absorbed a numerator/denominator, e.g. "20" / "20 2" / "20 3" /
    # "45" for 20, 20/2... or 20√2). Uniform digit pairs are left
    # alone: combination options like "1 2" / "1 3" / "2 4" / "3 4"
    # (①②-style) are legitimate and common.
    raw_opts = [clean(v) for v in q.get("options", {}).values()]
    if len(raw_opts) == 4 and all(
            re.fullmatch(r"-?\d+(?:\.\d+)?(?: -?\d+(?:\.\d+)?)?", o)
            for o in raw_opts):
        counts = [len(o.split()) for o in raw_opts]
        if len(set(counts)) > 1:
            return True
    # Sidebar footnote gloss （注釋／名詞解釋） interleaved into the
    # question or options by column extraction: numbered glosses in
    # chi papers ("...縱橫無礙 1.蓰:音ㄒㄧˇ,五倍", fragments split
    # across options in 106-chi Q47) and the book-icon gloss in soc
    # papers, where the icon extracts as "&" ("落磯山脈 & 落磯山脈=
    # 洛磯山脈", trailing "&" in 113-soc Q14). The gloss is needed
    # vocabulary help, so crop the original instead of deleting it:
    # the crop shows stem, options and sidebar notes as printed.
    # English "&" (Brothers & Sisters, Habibi & Hawara) has no CJK
    # gloss after it and is not flagged.
    if not late:
        return False
    for part in parts:
        if re.search(r"\s\d\.[^\s]{1,14}[:：]", part):
            return True
        if re.search(r"\s&\s*[\u4e00-\u9fff]|\s&\s*$", part):
            return True
    # Figure labels extracted as Latin garble lines above the stem
    # (114-chi Q7 couplet figures: "Ĵ Ĵ\ij IJ\ij IJ\n根據甲、乙二圖").
    if re.search(r"Ĵ|(?:^|\n)\s*ij\s+IJ\b", q.get("question", "")):
        return True
    # Absolute-value bars lost (drawn, not text): "(−2) × −5 − −3"
    # for (−2) × |−5| − |−3| (106-math Q1). A bare negative operand
    # after × with no parentheses is not how CAP prints it.
    if re.search(r"×\s*−\d+\s*[+\-−]\s*−\d+", stem):
        return True
    return False


def quality_flags(q, page_meta, late=True):
    flags = []
    text = " ".join([
        q.get("groupStem", ""), q.get("question", ""),
        " ".join(q.get("options", {}).values()),
    ])
    if any(w in text for w in FIGURE_WORDS) or re.search(
            r"[圖表]\s*[（(]\s*[一二三四五六七八九十\d]", text):
        flags.append("figure_or_table_reference")
    if any(not v.strip() for v in q.get("options", {}).values()):
        flags.append("empty_option_text_image_likely")
    if len(q.get("question", "").strip()) < 4:
        flags.append("very_short_question_text")
    if "�" in text:
        flags.append("replacement_character")
    if _is_garbled(q, late=late):
        flags.append("garbled_text_crop_likely")
    symbols = sum(text.count(c) for c in "=<>≤≥√∫∑πθλΩαβγΔ±×÷")
    if symbols >= 3:
        flags.append("formula_heavy_check_original")
    pages = q.get("sourcePages") or []
    if any(page_meta.get(p, {}).get("images") for p in pages) and (
        "figure_or_table_reference" in flags
        or "empty_option_text_image_likely" in flags
    ):
        flags.append("page_contains_images")
    return sorted(set(flags))


def parse_questions(pages, year, expected, text_key="text", n_options=4):
    chunks, spans, pos = [], [], 0
    for p in pages[1:]:
        t = strip_page_furniture(p[text_key], year)
        chunks.append(t)
        spans.append((pos, pos + len(t), p["number"]))
        pos += len(t) + 1
    full = "\n".join(chunks)
    # Math: MC section ends where 非選擇題 begins; reference formulas
    # are printed on the last page. Neither belongs to the last MC item.
    m = re.search(r"第二部分\s*[：:]?\s*非選擇題", full)
    if m:
        full = full[:m.start()]
    # Math papers print a numbered reference-formula list before Q1.
    ref = full.find("參考公式")
    if ref >= 0:
        ones = [m.start() for m in re.finditer(r"(?m)^\s*1\s*[.．、](?!\d)\s*", full[ref:])]
        if len(ones) >= 2:
            full = full[:ref] + "\n" + full[ref + ones[1]:]

    def page_at(offset):
        for a, b, n in spans:
            if a <= offset <= b:
                return n
        return spans[-1][2] if spans else 1

    candidates = [(int(m.group(1)), m.start(), m.end())
                  for m in QUESTION_RE.finditer(full)]
    starts, want = [], 1
    limit = expected or 60
    for n, a, b in candidates:
        if n == want and want <= limit:
            starts.append((n, a, b))
            want += 1
    # Column extraction can place a later question before earlier ones
    # (e.g. Q49 before a Q47-48 group). Fill any missing numbers from
    # their first unused occurrence, then process in document order.
    found = {n for n, _, _ in starts}
    used = {a for _, a, _ in starts}
    for n in range(1, limit + 1):
        if n not in found:
            for cn, a, b in candidates:
                if cn == n and a not in used:
                    starts.append((cn, a, b)); used.add(a); break
    starts.sort(key=lambda x: x[1])

    questions, pending_group, group_range = [], "", None
    if starts:
        preamble = clean(full[:starts[0][1]])
        if len(preamble) > 120:
            pending_group = preamble
            m = re.search(r"(?:第\s*)?(\d+)\s*[-－~～至]\s*(\d+)\s*題", preamble)
            group_range = (int(m.group(1)), int(m.group(2))) if m else None
    for idx, (n, a, b) in enumerate(starts):
        end = starts[idx + 1][1] if idx + 1 < len(starts) else len(full)
        segment = full[b:end]
        question, options, found = split_options(segment, n_options)
        trailing = ""
        if options and idx + 1 < len(starts):
            seq = option_sequence(segment, n_options)
            if len(seq) == n_options:
                after_d = segment[seq[3].end():]
                split = re.search(
                    r"(?:\n\s*\n\s*|\s)(?=(?:\(\d{1,2}\s*[-~～]\s*\d{1,2}\)\s*[A-Z\u4e00-\u9fff]|"
                    r"[一二三四五六七八九十]+[、.]|"
                    r"第[一二三四五六七八九十\d]+部分|題組|閱讀|依據|請閱讀|回答|"
                    r"請閱讀|閱讀以下|閱讀下列|下文|下列文章|[ⅠⅡⅢⅣⅤ▲●]|"
                    r"\(\d{1,2}\s*[-~～]\s*\d{1,2}\)))",
                    after_d,
                )
                if split:
                    trailing = clean(after_d[split.start():])
                    options["D"] = _strip_last_option_pagenum(
                        restore_scripts(clean_leakage(
                            join_lines(after_d[:split.start()]))))
        gs = restore_scripts(clean_leakage(join_lines(pending_group))) \
            if pending_group and (
                group_range is None
                or group_range[0] <= n <= group_range[1]) else ""
        if gs and group_range is None and "回答內容" in gs[:20]:
            gs = ""  # absorbed table header, not this question's passage
        questions.append({
            "number": n,
            "groupStem": gs,
            "question": question,
            "options": options,
            "_optionsFound": found,
            "sourcePages": sorted({page_at(a), page_at(max(a, end - 1))}),
        })
        if trailing:
            pending_group = trailing
            m = re.search(r"(?:第\s*)?(\d+)\s*[-－~～至]\s*(\d+)\s*題", trailing)
            group_range = (int(m.group(1)), int(m.group(2))) if m else None
        elif group_range is None and questions[-1]["question"].strip() \
                and not questions[-1]["question"].startswith("請依短文"):
            pending_group = ""
        if not questions[-1]["question"].strip() and questions[-1]["groupStem"]:
            questions[-1]["question"] = "請依短文文意，選出一個最適合該空格的答案。"
        elif not questions[-1]["question"].strip():
            questions[-1]["question"] = "（題目為圖片，請看下方原卷裁切圖作答）"
    questions.sort(key=lambda q: q["number"])
    return questions


def parse_practical(pages, year):
    text = "\n".join(strip_page_furniture(p["text"], year) for p in pages[1:])
    parts = re.split(r"(?m)^\s*第([一二])題\s*[:：]", text)
    questions = []
    if len(parts) >= 5:
        for i in range(2):
            body = parts[2 + i * 2] if 2 + i * 2 < len(parts) else ""
            body = re.split(r"【以下空白】", body)[0]
            questions.append({
                "number": i + 1, "groupStem": "",
                "question": join_lines(body)[:6000],
                "options": {}, "answer": "", "_optionsFound": [],
                "sourcePages": [],
                "qualityFlags": ["practical_no_standard_answer",
                                 "figure_or_table_reference"],
            })
    return questions

def validate_exam(exam):
    problems = []
    qs = [q for q in exam["questions"] if not q.get("nonChoice")]
    expected = exam.get("expectedQuestions")
    if not expected:
        return ["no answers parsed"]
    if len(qs) != expected:
        problems.append(f"question count {len(qs)} != answers {expected}")
    nums = [q["number"] for q in qs]
    if nums != list(range(1, expected + 1)):
        problems.append(f"question numbers not 1..{expected}: {nums[:60]}")
    want_opts = ["A", "B", "C"] if exam.get("examType") == "listening" \
        else ["A", "B", "C", "D"]
    for q in qs:
        if sorted(q.get("options", {})) != want_opts:
            problems.append(f"Q{q['number']} options {sorted(q.get('options', {}))}")
        if not q.get("answer"):
            problems.append(f"Q{q['number']} missing answer")
        elif not (re.fullmatch(r"[A-D]{1,4}", q["answer"])
                  or q["answer"] in {"送分", "一律給分"}):
            problems.append(f"Q{q['number']} bad answer {q['answer']!r}")
        if not q.get("question", "").strip() and exam.get("examType") != "listening":
            problems.append(f"Q{q['number']} empty question")
        if exam.get("examType") == "listening" and not q.get("audio"):
            problems.append(f"Q{q['number']} missing audio")
    return problems


def download(url, dest, magic=b"%PDF"):
    if dest.exists() and dest.stat().st_size > 1000 \
            and dest.read_bytes()[:len(magic)] == magic:
        return dest
    data = fetch(url, timeout=180)
    if data[:len(magic)] != magic and b"download-form" in data:
        # Google Drive virus-scan warning for large files: follow the
        # confirmation form (action + hidden inputs) once.
        html = data.decode("utf-8", "ignore")
        action = re.search(r'<form id="download-form" action="([^"]+)"',
                           html)
        fields = re.findall(
            r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html)
        if action and fields:
            import urllib.parse
            confirm_url = action.group(1) + "?" + urllib.parse.urlencode(fields)
            data = fetch(confirm_url, timeout=300)
    if data[:len(magic)] != magic:
        raise RuntimeError(f"unexpected file type: {url} ({len(data)} bytes)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(dest)
    return dest


# ---------------------------------------------------------------------------
# Question crop images
#
# Flagged questions (figure/table/formula/image options) are rendered from
# the official PDF as WebP crops so students see the figure inline instead
# of downloading the PDF. Embedded-image extraction is not viable: circuit
# diagrams, tables and math figures are vector drawings, not image XObjects.
# Question markers are located by PDF text coordinates and verified against
# the parsed stem text; sourcePages alone is unreliable (off by one on some
# math papers). A crop failure never blocks publishing: the question simply
# keeps the official-PDF hint and the failure is listed in the report.
# ---------------------------------------------------------------------------

CROP_DPI = 150
CROP_QUALITY = 75
CROP_MARGIN_X = 36        # pt inset from each page edge
CROP_TOP = 46             # pt skipped at page top (header furniture:
                          # 年四技/第X頁/共同科目/共X頁 lines end ~54pt)
CROP_BOTTOM = 40          # pt skipped at page bottom (footer furniture;
                          # red 公告試題僅供參考 starts ~52pt from bottom)
GROUP_MARKER_RE = re.compile(
    r"(?:第\s*)?(\d{1,2})\s*[-－~～至]\s*(\d{1,2})\s*題")
GROUP_WORDS = ("題組", "閱讀", "依據", "請閱讀", "下文", "文章", "克漏字",
               "文意選填", "段落重組", "▲", "●", "短文", "下表", "下圖",
               "回答")
PRACTICAL_MARKER_RE = re.compile(r"^\s*第([一二])題\s*[:：]")


def _norm_match(text):
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", clean(text or ""))


def _stem_overlap(candidate_text, stem):
    """Fraction of the stem's first bigrams present in candidate text."""
    a, b = _norm_match(candidate_text), _norm_match(stem)[:40]
    if len(b) < 4 or not a:
        return 0.0
    grams = {b[i:i + 2] for i in range(len(b) - 1)}
    return sum(1 for g in grams if g in a) / len(grams)


def pdf_lines(doc, first_page=1):
    """Text lines with coordinates, from page 2 on (page 1 is the cover)."""
    lines = []
    for pno in range(first_page, len(doc)):
        page = doc[pno]
        width = page.rect.width
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block["lines"]:
                text = "".join(s["text"] for s in line["spans"])
                if not clean(text):
                    continue
                x0, y0, x1, y1 = line["bbox"]
                lines.append({
                    "page": pno, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "text": text, "pageWidth": width,
                    "pageHeight": page.rect.height,
                    "column": 0 if x0 < width / 2 else 1,
                })
    lines.sort(key=lambda l: (l["page"], l["column"], l["y0"], l["x0"]))
    for i, line in enumerate(lines):
        line["order"] = i
        line["key"] = (line["page"], line["column"], round(line["y0"], 1))
    return lines


def _following_text(lines, idx, count=3):
    return " ".join(l["text"] for l in lines[idx:idx + count])


def find_question_markers(lines, questions, practical=False):
    """Locate each question-number line; returns {number: line}."""
    candidates = {}
    for i, line in enumerate(lines):
        if practical:
            m = PRACTICAL_MARKER_RE.match(line["text"])
            if m:
                n = {"一": 1, "二": 2}[m.group(1)]
                candidates.setdefault(n, []).append((i, line, line["text"]))
            continue
        m = re.match(r"\s*(\d{1,2})\s*[.．、]\s*(.*)", line["text"]) \
            or re.match(r"\s*第\s*(\d{1,2})\s*題\s*(.*)", line["text"])
        if not m:
            continue
        # Question numbers sit at the left margin of a column.
        if not (line["x0"] < 200 or 260 < line["x0"] < 400):
            continue
        candidates.setdefault(int(m.group(1)), []).append(
            (i, line, m.group(2)))
    markers, prev_key = {}, (-1, 0, 0.0)
    for q in sorted(questions, key=lambda x: x["number"]):
        n = q["number"]
        options = []
        for i, line, rest in candidates.get(n, []):
            if line["key"] <= prev_key:
                continue
            score = _stem_overlap(
                rest + " " + _following_text(lines, i + 1, 2),
                q.get("question", ""))
            pages = q.get("sourcePages") or []
            if line["page"] + 1 in pages:
                score += 0.5
            elif any(abs(line["page"] + 1 - p) == 1 for p in pages):
                score += 0.25
            options.append((score, line))
        if not options:
            continue
        chosen = next((l for s, l in options if s >= 0.6), None)
        if chosen is None:
            chosen = max(options, key=lambda x: x[0])[1]
        markers[n] = chosen
        prev_key = chosen["key"]
    return markers


def flag_script_questions(pdf_path, pages, questions):
    """Flag questions whose region contains super/subscript or
    fraction-bar spans.

    Extraction displaces exponents (100(0.88)^5 -> "100(0.88 )" or
    "5 100(0.88 )") and merges fraction numerator/denominator into
    neighbouring options, so these questions need a crop image for
    students to see the original. Returns count newly flagged."""
    doc = fitz.open(pdf_path)
    try:
        lines = pdf_lines(doc)
    finally:
        doc.close()
    markers = find_question_markers(lines, questions)
    if not markers:
        return 0
    ordered = sorted(markers.items(), key=lambda kv: kv[1]["key"])
    # A superscript on the question's first line sits above that
    # line's top edge (115 math(A) Q21: exponent spans at y=673.5,
    # marker line at y=674.4), so a bound starting exactly at the
    # marker assigns first-line scripts to the *previous* question
    # and Q21 got no flag. Start each range a few points above the
    # marker instead; line spacing is ~20pt, so 8pt cannot reach
    # the previous question's last line. Ranges partition at the
    # next question's adjusted start, so no span is double-counted.
    starts = [(n, (line["page"], line["column"], line["key"][2] - 8))
              for n, line in ordered]
    bounds = {}
    for i, (n, start_key) in enumerate(starts):
        end_key = starts[i + 1][1] if i + 1 < len(starts) \
            else (10 ** 9, 9, 1e9)
        bounds[n] = (start_key, end_key)
    spans = []
    for p in pages:
        for s in p.get("scriptSpans", []):
            # pdf_lines pages are 0-based; page numbers here are 1-based.
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "superscript_subscript_crop_likely"))
        for s in p.get("fractionSpans", []):
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "fraction_crop_likely"))
        for s in p.get("radicalSpans", []):
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "radical_crop_likely"))
        for s in p.get("braceSpans", []):
            spans.append(((p["number"] - 1, s["column"], round(s["y0"], 1)),
                          "brace_crop_likely"))
    newly = 0
    for q in questions:
        if q["number"] not in bounds:
            continue
        start_key, end_key = bounds[q["number"]]
        # Ignore the reference-formula box before Q1 (its spans sit
        # above the Q1 marker, so the range check already excludes
        # them) and figure-axis labels are fine to flag: crop helps.
        for k, flag in spans:
            if start_key <= k < end_key:
                flags = q.setdefault("qualityFlags", [])
                if flag not in flags:
                    flags.append(flag)
                    flags.sort()
                    newly += 1
    return newly


def find_group_markers(lines):
    """Lines announcing a question group, e.g. 閱讀下文，回答第47-48題."""
    out = []
    for line in lines:
        m = GROUP_MARKER_RE.search(line["text"]) or re.match(
            r"\s*\((\d{1,2})\s*[-~～]\s*(\d{1,2})\)", line["text"])
        if m and (any(w in line["text"] for w in GROUP_WORDS)
                  or line["text"].strip().startswith("(")):
            out.append({"start": int(m.group(1)), "end": int(m.group(2)),
                        "line": line})
    return out


def _segment_parts(doc, start, end):
    """(page, y0, y1) slices from start marker to end marker (exclusive).

    start/end are line dicts or None (doc start of questions / doc end).
    Full-width crops are used, which stays safe on two-column papers.
    """
    last = len(doc) - 1
    if start is None:
        sp, sy = 1, CROP_TOP
    else:
        sp, sy = start["page"], max(CROP_TOP - 10, start["y0"] - 3)
    if end is None:
        ep, ey = last, doc[last].rect.height - CROP_BOTTOM
    else:
        ep, ey = end["page"], end["y0"] - 4
    if ep < sp or (ep == sp and ey <= sy):
        # Two-column wrap or bad boundary: take to the page bottom.
        ep, ey = sp, doc[sp].rect.height - CROP_BOTTOM
    parts = []
    for p in range(sp, ep + 1):
        h = doc[p].rect.height
        y0 = sy if p == sp else CROP_TOP
        y1 = ey if p == ep else h - CROP_BOTTOM
        if y1 - y0 >= 18:
            parts.append((p, y0, y1))
    return parts


def render_crop(doc, parts, dest, masks=None):
    """Render segment slices, stitch vertically, trim, save WebP."""
    if not parts or sum(y1 - y0 for _, y0, y1 in parts) > 2600:
        return False
    zoom = CROP_DPI / 72.0
    images = []
    for pno, y0, y1 in parts:
        page = doc[pno]
        clip = fitz.Rect(CROP_MARGIN_X, y0,
                         page.rect.width - CROP_MARGIN_X, y1)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip)
        images.append(Image.frombytes(
            "RGB", (pix.width, pix.height), pix.samples))
    width = max(im.width for im in images)
    canvas = Image.new("RGB", (width, sum(im.height for im in images)),
                       "white")
    y = 0
    offsets = []
    for (pno, y0, _y1), im in zip(parts, images):
        offsets.append((pno, y0, y))
        canvas.paste(im, (0, y))
        y += im.height
    # White-out masked page rects (next question's figure that
    # starts beside this question's options, 115-soc Q6 crop
    # showing half of Q7's cartoon).
    if masks:
        from PIL import ImageDraw
        draw = ImageDraw.Draw(canvas)
        for mp, mx0, my0, mx1, my1 in masks:
            for pno, py0, oy in offsets:
                if pno != mp:
                    continue
                draw.rectangle(
                    [(mx0 - CROP_MARGIN_X) * zoom,
                     oy + (my0 - py0) * zoom,
                     (mx1 - CROP_MARGIN_X) * zoom,
                     oy + (my1 - py0) * zoom], fill="white")
    # White-out the red 公告試題僅供參考 footer stamp (content is black).
    raw = bytearray(canvas.tobytes())
    for i in range(0, len(raw), 3):
        if raw[i] > 150 and raw[i] - raw[i + 1] > 60 \
                and raw[i] - raw[i + 2] > 60:
            raw[i] = raw[i + 1] = raw[i + 2] = 255
    canvas = Image.frombytes("RGB", canvas.size, bytes(raw))
    # Trim surrounding white, keep a small pad.
    gray = canvas.convert("L").point(lambda v: 0 if v > 248 else 255)
    bbox = gray.getbbox()
    if not bbox:
        return False
    pad = 12
    bbox = (max(0, bbox[0] - pad), max(0, bbox[1] - pad),
            min(canvas.width, bbox[2] + pad),
            min(canvas.height, bbox[3] + pad))
    canvas = canvas.crop(bbox)
    if canvas.height < 40:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part.webp")
    canvas.save(tmp, "WEBP", quality=CROP_QUALITY, method=4)
    tmp.replace(dest)
    return True


def _valid_image(path):
    try:
        if path.exists() and path.stat().st_size > 800:
            with Image.open(path) as im:
                im.verify()
            return True
    except Exception:
        pass
    return False


def generate_crops(pdf_path, exam, source_exam_id, image_cache):
    """Crop flagged questions of one paper into image_cache.

    Sets image/groupImage fields on questions. Returns (made, failures)
    where failures is a list of human-readable strings. Shared papers are
    generated once under the source exam id and referenced by all sharers.
    """
    questions = exam["questions"]
    flagged = [q for q in questions if q.get("qualityFlags")]
    made, failures = 0, []
    doc = fitz.open(pdf_path)
    try:
        lines = pdf_lines(doc)
        practical = False
        markers = find_question_markers(lines, questions, practical)
        group_markers = find_group_markers(lines)
        end_line = next((l for l in lines if "以下空白" in l["text"]),
                        None)
        extra_bounds = [l for l in lines
                        if ("非選擇題" in l["text"] and l["page"] > 1)
                        or l["text"].strip().startswith("參考公式")]
        boundaries = sorted(
            [l for l in markers.values()]
            + [g["line"] for g in group_markers]
            + extra_bounds
            + ([end_line] if end_line else []),
            key=lambda l: l["key"])

        def next_boundary(line):
            return next((b for b in boundaries if b["key"] > line["key"]),
                        None)

        out_dir = image_cache / source_exam_id
        rel_dir = f"data/images/{source_exam_id}"

        # Reference-formula page (CAP math): printed on the LAST
        # page under a 參考公式： heading; the cover merely mentions
        # it ("試題本的最後一頁附有參考公式..."), which the old
        # detection cropped instead. Pick the heading on the
        # highest page and always re-render (a stale wrong
        # reference.webp may already sit in the image cache).
        ref_candidates = [
            l for l in pdf_lines(doc, first_page=0)
            if l["page"] >= 1
            and clean(l["text"]).startswith("參考公式")]
        if ref_candidates:
            ref_line = max(ref_candidates, key=lambda l: l["key"])
            dest = out_dir / "reference.webp"
            page_lines = [l for l in pdf_lines(doc, first_page=0)
                          if l["page"] == ref_line["page"]
                          and l["y0"] >= ref_line["y0"]
                          and not re.fullmatch(r"\d{1,2}",
                                               clean(l["text"]))]
            y1 = max((l["y1"] for l in page_lines),
                     default=ref_line["y1"] + 300) + 12
            ok = render_crop(
                doc, [(ref_line["page"],
                       max(CROP_TOP - 10, ref_line["y0"] - 3), y1)],
                dest)
            if ok:
                exam["referenceImage"] = f"{rel_dir}/reference.webp"
                made += 1
            else:
                failures.append(f"{exam['id']}: reference crop failed")
        # Group-stem figures: one shared crop per announced group.
        # Many groups extract as a bare announcement ("請閱讀以下
        # 短文,並回答38~39題:") with the passage missing or absorbed
        # into a sibling crop / previous option D (Gemini scan: 6
        # groups fully missing, 40+ absorbed), so crop every group
        # whose stem announces a range, however short the stem is.
        groups = {}
        for q in questions:
            stem = q.get("groupStem") or ""
            ranges = [(int(a), int(b)) for a, b in re.findall(
                r"(\d{1,2})\s*[~～\-–—至]\s*(\d{1,2})\s*題", stem)]
            # English reading announces groups as "(23-24)" only.
            ranges += [(int(a), int(b)) for a, b in re.findall(
                r"\((\d{1,2})\s*[-~～]\s*(\d{1,2})\)", stem)]
            ranges = [(a, b) for a, b in ranges
                      if 1 <= a <= b <= 70 and b - a <= 5]
            if ranges:
                # Section header (33~48) + subgroup (33~34): smallest.
                first, last_n = min(ranges, key=lambda r: r[1] - r[0])
                groups.setdefault((first, last_n), stem)
            elif stem and len(stem) > 30:
                groups.setdefault((q["number"], q["number"]), stem)
        # Groups announced in the PDF but lost in text extraction:
        # the first chi group each year keeps only the section
        # header as its stem ("二、題組:(33~48題)"), so stem-derived
        # ranges miss it entirely (110-chi Q33-34 passage missing).
        # Crop every PDF group marker with a plausible span.
        for g in group_markers:
            a, b = g["start"], g["end"]
            if 1 <= a < b <= 70 and b - a <= 5 \
                    and a in markers \
                    and g["line"]["key"] < markers[a]["key"]:
                stem = next((q.get("groupStem") or ""
                             for q in questions
                             if a <= q["number"] <= b
                             and q.get("groupStem")), "")
                groups.setdefault((a, b), stem)
        for (first, last_n), stem in sorted(groups.items()):
            nums = [n for n in range(first, last_n + 1)
                    if any(q["number"] == n for q in questions)]
            if not nums:
                continue
            name = f"group{first}-{last_n}.webp"
            dest = out_dir / name
            gm_candidates = [g for g in group_markers
                             if g["start"] == first and g["end"] == last_n
                             and (first not in markers
                                  or g["line"]["key"] < markers[first]["key"])]
            if not gm_candidates:
                gm_candidates = [g for g in group_markers
                                 if g["start"] <= first
                                 and g["end"] >= last_n
                                 and (first not in markers
                                      or g["line"]["key"]
                                      < markers[first]["key"])]
            gm = max(gm_candidates, key=lambda g: g["line"]["key"],
                     default=None)
            # Always re-render: a stale crop in the image cache may
            # predate boundary/mask fixes (115-soc Q6 half-figure).
            ok = False
            if not ok:
                if gm is not None and first in markers:
                    ok = render_crop(
                        doc,
                        _segment_parts(doc, gm["line"], markers[first]),
                        dest)
                elif first == 1 and first in markers:
                    ok = render_crop(
                        doc, _segment_parts(doc, None, markers[first]),
                        dest)
                if not ok and gm is not None and last_n in markers:
                    # Side-by-side layout (108-engr Q16-17 poem in
                    # the left column, questions on the right): the
                    # announcement-to-first-question slice is a few
                    # points tall. Crop through the group's last
                    # question instead so the passage is included.
                    ok = render_crop(
                        doc,
                        _segment_parts(
                            doc, gm["line"],
                            next_boundary(markers[last_n])),
                        dest)
            if not ok:
                ok = _valid_image(dest)
            if ok:
                made += 1
                for q in questions:
                    if q["number"] in nums:
                        q["groupImage"] = f"{rel_dir}/{name}"
                        if not q.get("groupStem"):
                            q["groupStem"] = stem
            else:
                failures.append(
                    f"{exam['id']} group {first}-{last_n}: "
                    "group figure not located")

        # Math non-choice items: crop from their 1./2. markers after
        # the 非選擇題 heading (numbered 101/102 in our data).
        nonchoice = [q for q in questions if q.get("nonChoice")]
        if nonchoice:
            head = next((l for l in lines if "非選擇題" in l["text"]
                         and l["page"] > 1), None)
            nc_markers = {}
            if head is not None:
                for l in lines:
                    if l["key"] <= head["key"]:
                        continue
                    m = re.match(r"\s*([12])\s*[.．、]\s*", l["text"])
                    if m and int(m.group(1)) not in nc_markers \
                            and l["x0"] < 200:
                        nc_markers[int(m.group(1))] = l
            ordered = [nc_markers[k] for k in sorted(nc_markers)]
            for q in nonchoice:
                k = q["number"] - 100
                if k not in nc_markers:
                    failures.append(f"{exam['id']} Q{q['number']}: "
                                    "non-choice marker not located")
                    continue
                name = f"q{q['number']}.webp"
                dest = out_dir / name
                end = next((l for l in ordered
                            if l["key"] > nc_markers[k]["key"]), None)
                ok = render_crop(
                    doc, _segment_parts(doc, nc_markers[k], end),
                    dest) or _valid_image(dest)
                if ok:
                    q["image"] = f"{rel_dir}/{name}"
                    made += 1
                else:
                    failures.append(f"{exam['id']} Q{q['number']}: "
                                    "non-choice crop rejected")
        for q in flagged:
            if q.get("nonChoice"):
                continue
            n = q["number"]
            name = f"q{n}.webp"
            dest = out_dir / name
            marker = markers.get(n)
            if marker is None:
                failures.append(f"{exam['id']} Q{n}: marker not located")
                continue
            try:
                end_b = next_boundary(marker)
                masks = []
                qtext = (q.get("question", "") + " "
                         + " ".join(q.get("options", {}).values()))
                has_fig_ref = any(w in qtext for w in FIGURE_WORDS) \
                    or bool(re.search(
                        r"[圖表]\s*[（(]\s*[一二三四五六七八九十\d]",
                        qtext))
                if end_b is not None \
                        and end_b["page"] == marker["page"] \
                        and not has_fig_ref:
                    # A large figure crossing the segment end
                    # belongs to the next question when this one
                    # never references a figure (115-soc Q6 vs
                    # Q7's cartoon starting beside Q6 options).
                    page = doc[marker["page"]]
                    rects = [fitz.Rect(im["bbox"]) for im in
                             page.get_image_info(xrefs=True)]
                    rects += [d["rect"] for d in page.get_drawings()]
                    end_y = end_b["y0"] - 4
                    for r in rects:
                        if r.width > 70 and r.height > 40 \
                                and r.y0 < end_y - 10 \
                                and r.y1 > end_y + 30 \
                                and r.y0 > marker["y0"] + 15:
                            masks.append((marker["page"],
                                          r.x0 - 2, r.y0 - 2,
                                          r.x1 + 2, r.y1 + 2))
                ok = render_crop(
                    doc,
                    _segment_parts(doc, marker, end_b),
                    dest, masks=masks) or _valid_image(dest)
            except Exception as e:  # never block publishing on a crop
                ok = False
                failures.append(f"{exam['id']} Q{n}: render error {e}")
            if ok:
                q["image"] = f"{rel_dir}/{name}"
                made += 1
            else:
                failures.append(f"{exam['id']} Q{n}: crop rejected")
    finally:
        doc.close()
    return made, failures



# ---------------------------------------------------------------------------
# English listening: official ZIP contains per-question mp3 files
# (e.g. "04 第1題.mp3", section intros "03 第一部分.mp3") plus the
# listening question PDF (3 options A-C, picture options in part 1).
# Audio is transcoded to mono 48kbps mp3 to keep the repo small.
# ---------------------------------------------------------------------------

def transcode_audio(src_bytes, dest):
    if dest.exists() and dest.stat().st_size > 1000:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_in = dest.with_suffix(".src.mp3")
    tmp_in.write_bytes(src_bytes)
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(tmp_in),
             "-ac", "1", "-b:a", "32k", str(dest)],
            capture_output=True, timeout=120)
        ok = r.returncode == 0 and dest.exists() \
            and dest.stat().st_size > 1000
        if not ok:  # ffmpeg missing/failed: keep original bytes
            dest.write_bytes(src_bytes)
            ok = dest.stat().st_size > 1000
        return ok
    except Exception:
        dest.write_bytes(src_bytes)
        return dest.stat().st_size > 1000
    finally:
        tmp_in.unlink(missing_ok=True)


def audio_duration(path):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def parse_listening(zip_path, year, answers, audio_cache):
    """Return (questions, pdf_path, failures)."""
    exam_id = f"{year}-engl"
    out_dir = audio_cache / exam_id
    rel_dir = f"data/audio/{exam_id}"
    failures = []
    zf = zipfile.ZipFile(zip_path)
    names = zf.namelist()
    # 104/105: mp3s are inside a nested .rar
    rar_name = next((n for n in names if n.lower().endswith(".rar")), None)
    rar_files = {}
    if rar_name:
        import tempfile
        # extract next to the cache (not /tmp: large mp3s can hit
        # tmpfs limits in some environments)
        with tempfile.TemporaryDirectory(dir=zip_path.parent) as td:
            rar_path = Path(td) / "listening.rar"
            rar_path.write_bytes(zf.read(rar_name))
            extracted = False
            for cmd in (["unrar", "x", "-o+", str(rar_path), td + "/"],
                        ["7z", "x", "-y", f"-o{td}", str(rar_path)],
                        ["bsdtar", "-xf", str(rar_path), "-C", td]):
                try:
                    r = subprocess.run(cmd, capture_output=True, timeout=180)
                    if r.returncode == 0:
                        extracted = True
                        break
                except Exception:
                    continue
            if not extracted:
                raise RuntimeError(
                    f"{year} listening rar extraction failed "
                    "(install unrar or 7z)")
            for mp3 in Path(td).rglob("*.mp3"):
                rar_files[mp3.name] = mp3.read_bytes()
    def read_member(name):
        return rar_files[name] if name in rar_files else zf.read(name)
    if rar_files:
        names = names + list(rar_files)
    pdf_name = next((n for n in names if n.lower().endswith(".pdf")), None)
    if pdf_name is None:
        raise RuntimeError(f"{year} listening zip has no PDF: {names}")
    pdf_path = zip_path.parent / f"{year}-engl.pdf"
    pdf_path.write_bytes(zf.read(pdf_name))
    # per-question and section-intro audio
    q_audio, intros = {}, {}
    for name in names:
        base = Path(name).name
        try:  # Big5 filenames stored without UTF-8 flag (106/107)
            base = base.encode("cp437").decode("big5")
        except Exception:
            pass
        m = re.search(r"第\s*(\d{1,2})\s*題\.mp3$", base)
        if m:
            q_audio[int(m.group(1))] = name
            continue
        m = re.search(r"第([一二三四])部分\.mp3$", base)
        if m:
            intros[{"一": 1, "二": 2, "三": 3, "四": 4}[m.group(1)]] = name
    pages = pdf_pages(pdf_path)
    page_meta = {p["number"]: p for p in pages}
    expected = max(answers) if answers else None
    variants = []
    for key in ("text", "textSorted"):
        qs = parse_listening_questions(pages, year, expected, key)
        for q in qs:
            q["answer"] = answers.get(q["number"], "")
            q["qualityFlags"] = quality_flags(q, page_meta)
            # picture options / short stems always get a crop
            if any(not v.strip() for v in q["options"].values()):
                if "empty_option_text_image_likely" not in q["qualityFlags"]:
                    q["qualityFlags"].append("empty_option_text_image_likely")
                    q["qualityFlags"].sort()
        probe = {"examType": "listening", "expectedQuestions": expected,
                 "questions": [dict(q, audio="x") for q in qs]}
        variants.append((len(validate_exam(probe)), qs))
    questions = min(variants, key=lambda x: x[0])[1]
    # section boundaries from PDF text: 第一部分（第1-3題）etc.
    full = "\n".join(p["text"] for p in pages)
    section_start = {}
    for m in re.finditer(r"第([一二三四])部分[^\n]*第\s*(\d{1,2})\s*[-~～至]\s*\d+\s*題", full):
        section_start[{"一": 1, "二": 2, "三": 3, "四": 4}[m.group(1)]] = int(m.group(2))
    if not q_audio:
        # Filenames lost their Chinese text (105 rar: "04???.mp3"):
        # assign sequentially using the PDF section ranges.
        seq = sorted(n for n in names if n.lower().endswith(".mp3"))
        ranges = sorted(section_start.items())
        pos = 2  # skip 檢查試題本 + 播音開始
        for i, (sec, start_q) in enumerate(ranges):
            end_q = (ranges[i + 1][1] - 1) if i + 1 < len(ranges) \
                else (expected or start_q)
            if pos < len(seq):
                intros[sec] = seq[pos]
                pos += 1
            for n in range(start_q, end_q + 1):
                if pos < len(seq):
                    q_audio[n] = seq[pos]
                    pos += 1
    for sec, name in intros.items():
        dest = out_dir / f"intro{sec}.mp3"
        if transcode_audio(read_member(name), dest):
            start_q = section_start.get(sec)
            for q in questions:
                if q["number"] == start_q:
                    q["audioIntro"] = f"{rel_dir}/intro{sec}.mp3"
    for q in questions:
        n = q["number"]
        if n not in q_audio:
            failures.append(f"{exam_id} Q{n}: no mp3 in official zip")
            continue
        dest = out_dir / f"q{n}.mp3"
        if transcode_audio(read_member(q_audio[n]), dest):
            q["audio"] = f"{rel_dir}/q{n}.mp3"
            if audio_duration(dest) <= 0:
                failures.append(f"{exam_id} Q{n}: audio duration 0")
        else:
            failures.append(f"{exam_id} Q{n}: audio transcode failed")
    return questions, pdf_path, failures


def parse_listening_questions(pages, year, expected, text_key="text"):
    chunks, spans, pos = [], [], 0
    for p in pages[1:]:
        t = strip_page_furniture(p[text_key], year)
        chunks.append(t)
        spans.append((pos, pos + len(t), p["number"]))
        pos += len(t) + 1
    full = "\n".join(chunks)
    # drop worked examples （示例題） blocks: they contain (A)(B)(C) too
    full = re.sub(r"示例題：.*?塗黑、塗滿，即：[^\n]*", "", full, flags=re.S)

    def page_at(offset):
        for a, b, n in spans:
            if a <= offset <= b:
                return n
        return spans[-1][2] if spans else 1

    candidates = [(int(m.group(1)), m.start(), m.end())
                  for m in re.finditer(r"(?m)^\s*第\s*(\d{1,2})\s*題\s*$", full)]
    starts, want = [], 1
    for n, a, b in candidates:
        if n == want and (not expected or want <= expected):
            starts.append((n, a, b))
            want += 1
    questions = []
    for idx, (n, a, b) in enumerate(starts):
        end = starts[idx + 1][1] if idx + 1 < len(starts) else len(full)
        segment = full[b:end]
        # cut trailing section heading of the next part
        segment = re.split(r"第[一二三四]部分[：:]", segment)[0]
        question, options, found = split_options(segment, 3)
        questions.append({
            "number": n, "groupStem": "",
            "question": question or "請聽音檔，選出正確答案。",
            "options": options, "_optionsFound": found,
            "sourcePages": sorted({page_at(a), page_at(max(a, end - 1))}),
        })
    questions.sort(key=lambda q: q["number"])
    return questions


def parse_math_nonchoice(pages, year):
    """Math 第二部分非選擇題 (2 items): reference practice, not scored."""
    full = "\n".join(strip_page_furniture(p["text"], year) for p in pages[1:])
    m = re.search(r"第二部分\s*[：:]?\s*非選擇題", full)
    if not m:
        return []
    body = full[m.end():]
    body = re.split(r"參考公式|和的平方公式|\uf026", body)[0]
    parts = re.split(r"(?m)^\s*([12])\s*[.．、]\s*", body)
    out = []
    for i in range(1, len(parts) - 1, 2):
        n = int(parts[i])
        text = restore_scripts(clean_leakage(join_lines(parts[i + 1])))
        if len(text) < 20:
            continue
        out.append({
            "number": 100 + n, "groupStem": "",
            "question": text[:4000], "options": {}, "answer": "",
            "_optionsFound": [], "sourcePages": [],
            "nonChoice": True,
            "referenceAnswer": "非選擇題無標準答案，請對照官方試題說明／評分原則練習完整解題過程。",
            "qualityFlags": ["figure_or_table_reference"],
        })
    return out[:2]


def build_year(year, cache, jobs=8, image_cache=None, audio_cache=None):
    links = discover(year)
    image_cache = image_cache or (cache / "images")
    audio_cache = audio_cache or (cache / "audio")
    # resolve subject file ids from official labels
    file_ids = {}
    for code, labels in LINK_LABELS.items():
        fid = next((links[l] for l in labels if l in links), None)
        if fid is None and code != "engl":
            raise RuntimeError(f"{year}: official page missing {labels} "
                               f"(labels: {sorted(links)[:12]})")
        file_ids[code] = fid  # engl may be None (109 page has no link)
    year_cache = cache / str(year)
    ans_path = download(drive_url(links["參考答案"]),
                        year_cache / f"{year}-answers.pdf")
    all_answers = parse_answer_table(ans_path)

    def one(code):
        if file_ids[code] is None:
            return code, None
        if code == "engl":
            return code, download(drive_url(file_ids[code]),
                                  year_cache / f"{year}-engl.zip",
                                  magic=b"PK")
        return code, download(drive_url(file_ids[code]),
                              year_cache / f"{year}-{code}.pdf")

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
        paths = dict(ex.map(one, SUBJECTS))

    exams, failures, image_failures = [], [], []
    for code, (short, full, _h) in SUBJECTS.items():
        answers = all_answers.get(code, {})
        expected = max(answers) if answers else None
        if code == "engl" and paths[code] is None:
            failures.append({"id": f"{year}-engl",
                             "problems": ["official page has no listening "
                                          "link; skipped"]})
            continue
        if code == "engl":
            questions, pdf_path, audio_failures = parse_listening(
                paths[code], year, answers, audio_cache)
            image_failures.extend(audio_failures)
            exam_type = "listening"
        else:
            pdf_path = paths[code]
            pages = pdf_pages(pdf_path)
            page_meta = {p["number"]: p for p in pages}
            variants = []
            for key in ("text", "textSorted"):
                qs = parse_questions(pages, year, expected, text_key=key)
                for q in qs:
                    q["answer"] = answers.get(q["number"], "")
                    for k in "ABCD":
                        q["options"].setdefault(k, "")
                    q["qualityFlags"] = quality_flags(q, page_meta, late=False)
                probe = {"examType": "multiple_choice",
                         "expectedQuestions": expected, "questions": qs}
                score = (abs(len(qs) - (expected or 0)) * 10
                         + len(validate_exam(probe)),
                         sum(1 for q in qs if q["qualityFlags"]))
                variants.append((score, qs))
            questions = min(variants, key=lambda x: x[0])[1]
            # Late garble patterns (footnote gloss, figure garble,
            # lost absolute-value bars) flag for crop only after the
            # extraction variant is chosen, so they cannot flip the
            # whole paper to the other extraction order.
            for q in questions:
                q["qualityFlags"] = quality_flags(q, page_meta)
            flag_script_questions(pdf_path, pages, questions)
            exam_type = "multiple_choice"
            if code == "math":
                questions = questions + parse_math_nonchoice(pages, year)
        exam = {
            "id": f"{year}-{code}",
            "year": str(year), "categoryCode": code,
            "categoryName": short, "subjectCode": code,
            "subjectShort": short,
            "title": f"{year}年國中教育會考 {short}",
            "subjectFullName": full,
            "totalQuestions": expected or 0,
            "expectedQuestions": expected,
            "examType": exam_type,
            "sourceExamPdf": drive_url(file_ids[code]),
            "sourceAnswerPdf": drive_url(links["參考答案"]),
            "questions": questions,
        }
        problems = validate_exam(exam)
        exam["validation"] = {
            "ok": not problems, "problems": problems,
            "flaggedQuestions": sum(1 for q in questions
                                    if q.get("qualityFlags")),
        }
        # listening-without-link is a known official gap, not a failure
        real = [pr for pr in problems]
        if real:
            failures.append({"id": exam["id"], "problems": real})
        try:
            made, crop_failures = generate_crops(
                pdf_path, exam, exam["id"], image_cache)
        except Exception as e:
            made, crop_failures = 0, [f"{exam['id']}: crop error {e}"]
        exam["validation"]["cropImages"] = made
        image_failures.extend(crop_failures)
        exams.append(exam)
    # drop the known-gap pseudo failure if it is the only one for engl
    failures = [f for f in failures
                if not (f["id"].endswith("-engl")
                        and f["problems"] and "skipped" in f["problems"][0])]
    return exams, failures, image_failures

def public_exam(exam):
    out = json.loads(json.dumps(exam, ensure_ascii=False))
    for q in out["questions"]:
        q.pop("_optionsFound", None)
    return out


def write_output(root, years_data, keep_years=99, image_cache=None, audio_cache=None):
    years = sorted(years_data)[-keep_years:]
    staging = root / ".staging-data"
    if staging.exists():
        shutil.rmtree(staging)
    (staging / "exams").mkdir(parents=True)
    manifest_exams = []
    for year in years:
        for exam in years_data[year]:
            rel = f"data/exams/{exam['id']}.json"
            (staging / "exams" / f"{exam['id']}.json").write_text(
                json.dumps(public_exam(exam), ensure_ascii=False,
                           separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            manifest_exams.append({
                "id": exam["id"], "year": exam["year"],
                "categoryCode": exam["categoryCode"],
                "categoryName": exam["categoryName"],
                "subjectCode": exam["subjectCode"],
                "subjectShort": exam["subjectShort"],
                "title": exam["title"],
                "subjectFullName": exam["subjectFullName"],
                "totalQuestions": exam["totalQuestions"],
                "examType": exam["examType"],
                "flaggedQuestions": exam["validation"]["flaggedQuestions"],
                "path": rel,
            })
    # Crop images: preserve existing ones (years not rebuilt this run),
    # overlay freshly generated ones, drop years no longer retained.
    staging_images = staging / "images"
    existing_images = root / "data" / "images"
    if existing_images.exists():
        shutil.copytree(existing_images, staging_images)
    if image_cache and Path(image_cache).exists():
        for src_dir in sorted(Path(image_cache).iterdir()):
            if not src_dir.is_dir():
                continue
            if src_dir.name.split("-")[0] not in {str(y) for y in years}:
                continue
            dest_dir = staging_images / src_dir.name
            dest_dir.mkdir(parents=True, exist_ok=True)
            for img in src_dir.glob("*.webp"):
                shutil.copyfile(img, dest_dir / img.name)
    if staging_images.exists():
        keep = {str(y) for y in years}
        for d in staging_images.iterdir():
            if d.is_dir() and d.name.split("-")[0] not in keep:
                shutil.rmtree(d)
    staging_audio = staging / "audio"
    existing_audio = root / "data" / "audio"
    if existing_audio.exists():
        shutil.copytree(existing_audio, staging_audio)
    if audio_cache and Path(audio_cache).exists():
        for src_dir in sorted(Path(audio_cache).iterdir()):
            if not src_dir.is_dir():
                continue
            if src_dir.name.split("-")[0] not in {str(y) for y in years}:
                continue
            dest_dir = staging_audio / src_dir.name
            dest_dir.mkdir(parents=True, exist_ok=True)
            for mp3 in src_dir.glob("*.mp3"):
                shutil.copyfile(mp3, dest_dir / mp3.name)
    manifest = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": "https://cap.rcpet.edu.tw/examination.html",
        "years": [str(y) for y in years],
        "categories": [{"code": k, "name": v} for k, v in CATEGORIES.items()],
        "exams": manifest_exams,
    }
    (staging / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    target, old = root / "data", root / ".old-data"
    if old.exists():
        shutil.rmtree(old)
    if target.exists():
        target.rename(old)
    staging.rename(target)
    if old.exists():
        shutil.rmtree(old)
    return manifest


def load_existing_years(root):
    manifest_path = root / "data" / "manifest.json"
    if not manifest_path.exists():
        return {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    years = {}
    for item in manifest.get("exams", []):
        p = root / item["path"]
        if p.exists():
            exam = json.loads(p.read_text(encoding="utf-8"))
            exam.setdefault("validation", {
                "ok": True, "problems": [],
                "flaggedQuestions": item.get("flaggedQuestions", 0),
            })
            years.setdefault(int(item["year"]), []).append(exam)
    return years

def current_roc_year():
    return dt.date.today().year - 1911


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path,
                    default=Path(__file__).resolve().parents[1])
    ap.add_argument("--years", help="comma list, e.g. 112,113,114,115")
    ap.add_argument("--backfill", type=int, default=0)
    ap.add_argument("--keep-years", type=int, default=99)
    ap.add_argument("--cache", type=Path, default=Path(".cache/pdfs"))
    ap.add_argument("--report", type=Path,
                    default=Path("reports/update-report.json"))
    ap.add_argument("--check-only", action="store_true")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    cache = args.cache if args.cache.is_absolute() else root / args.cache
    report_path = args.report if args.report.is_absolute() else root / args.report
    if args.years:
        years = [int(x) for x in args.years.split(",") if x.strip()]
    elif args.backfill:
        years, y = [], current_roc_year()
        while len(years) < args.backfill and y > current_roc_year() - 20:
            try:
                discover(y)
                years.append(y)
            except Exception as e:
                print(f"{y}: not available ({e})")
            y -= 1
        years.sort()
    else:
        years = []
        for y in range(current_roc_year(), current_roc_year() - 3, -1):
            try:
                discover(y)
                years = [y]
                break
            except Exception as e:
                print(f"{y}: not available yet ({e})")
        if not years:
            print("No official exam year page found; nothing to do.")
            return 0
    if args.check_only:
        for y in years:
            print(y, len(discover(y)), "official download links")
        return 0
    existing = load_existing_years(root)
    results, all_failures, all_image_failures = {}, [], []
    for year in years:
        print(f"Building {year} ...", flush=True)
        exams, failures, image_failures = build_year(
            year, cache, image_cache=cache / "images",
            audio_cache=cache / "audio")
        results[year] = exams
        all_failures.extend(failures)
        all_image_failures.extend(image_failures)
        print(f"  crop images: "
              f"{sum(e['validation'].get('cropImages', 0) for e in exams)}, "
              f"{len(image_failures)} crop failures")
        print(f"  {len(exams)} exams, "
              f"{sum(e['totalQuestions'] for e in exams)} questions, "
              f"{len(failures)} validation failures")
    report = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "yearsBuilt": years, "failures": all_failures,
        "imageFailures": all_image_failures,
        "exams": [
            {"id": e["id"], "questions": e["totalQuestions"],
             "expected": e.get("expectedQuestions"),
             "flagged": e["validation"]["flaggedQuestions"],
             "ok": e["validation"]["ok"]}
            for y in years for e in results[y]
        ],
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if all_failures:
        print("VALIDATION FAILED; published data left untouched.",
              file=sys.stderr)
        for f in all_failures:
            print(" ", f, file=sys.stderr)
        return 2
    merged = dict(existing)
    merged.update(results)
    manifest = write_output(root, merged, keep_years=args.keep_years,
                            image_cache=cache / "images",
                            audio_cache=cache / "audio")
    print(f"Published years {manifest['years']}: "
          f"{len(manifest['exams'])} exams")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
