#!/usr/bin/env python3
"""
Dedicated extractor & Maker-X JSON builder for RBE SSC GD 2025 Hindi Compilation PDFs.
Combines PyMuPDF structural coordinates (shift date/time headers, Answer Key tables,
colored option markers, underline locations) with 4.0x watermark/underline-cleaned
Tesseract (hin+eng) crops for crisp Unicode Devanagari extraction.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

try:
    import fitz
except ImportError:
    fitz = None
from PIL import Image, ImageChops, ImageDraw

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))

from audit_tests import audit_directory
from paths import ensure_dir
from punjabi_translator import save_cache, translate_bundle
from ai_verifier import verify_questions_with_ai

SHIFT_HDR_RE = re.compile(r"(\d{1,2}/\d{1,2}/202\d)\s*[-–>]*\s*\(([^)]+)\)")
QNUM_START_RE = re.compile(r"^Q\.?\s*(\d{1,2})\s*\)?\s*[-–:\.]?", re.I)
OPT_WORD_RE = re.compile(r"^([1-4])\.(.*)$")
PROMO_RE = re.compile(
    r"(?:Download\s+RBE|Revolution\s+By\s+Education|Shubham\s+Jain|GST\s+Inspector|"
    r"Your\s+life|https?://t\.me/|https?://www\.youtube\.com|Telegram\s*\(Previous)",
    re.I,
)
IDX_TO_LETTER = ["A", "B", "C", "D"]


def _is_red_color(color_int):
    r = (color_int >> 16) & 255
    g = (color_int >> 8) & 255
    b = color_int & 255
    return r >= 100 and (r - max(g, b)) >= 35


def _clean_watermark_gray(img_rgb, wm_thresh=172):
    """Strip light-gray RBE diagonal watermark while keeping black stems & dark-red options crisp."""
    r, g, b = img_rgb.split()
    mn = ImageChops.darker(r, ImageChops.darker(g, b))
    return mn.point(lambda p: 255 if p > wm_thresh else (0 if p <= 55 else int((p - 55) * 255 / (wm_thresh - 55))))


def _tight_ink_crop(img_gray, pad=10):
    """Crop tightly around dark ink (<225) and add clean white padding."""
    mask = img_gray.point(lambda p: 255 if p < 225 else 0)
    bbox = mask.getbbox()
    if not bbox:
        return img_gray
    x0 = max(0, bbox[0] - pad)
    y0 = max(0, bbox[1] - pad)
    x1 = min(img_gray.width, bbox[2] + pad)
    y1 = min(img_gray.height, bbox[3] + pad)
    return img_gray.crop((x0, y0, x1, y1))


def _collect_underline_rects(page, word_boxes):
    """Collect thin horizontal underline bars beneath text words (leaving standalone '____' blanks untouched)."""
    pw = page.rect.width
    ph = page.rect.height
    underlines = []

    def _has_text_above(rx0, ry0, rx1):
        for wx0, wy0, wx1, wy1 in word_boxes:
            wym = (wy0 + wy1) * 0.5
            if ry0 - 15.0 <= wym <= ry0 + 2.5 and rx0 - 3.0 <= wx1 and rx1 + 3.0 >= wx0:
                return True
        return False

    try:
        for drw in page.get_drawings():
            rect = drw.get("rect")
            if rect:
                w = rect.width
                h = rect.height
                if 6.0 <= w <= pw * 0.45 and h <= 2.5 and ph * 0.04 <= rect.y0 <= ph * 0.943:
                    if _has_text_above(rect.x0, rect.y0, rect.x1):
                        underlines.append((rect.x0, rect.y0, rect.x1, rect.y1))
            for item in drw.get("items", []):
                if item[0] == "l":
                    p1, p2 = item[1], item[2]
                    dx, dy = abs(p2.x - p1.x), abs(p2.y - p1.y)
                    ym = (p1.y + p2.y) * 0.5
                    rx0, rx1 = min(p1.x, p2.x), max(p1.x, p2.x)
                    if 6.0 <= dx <= pw * 0.45 and dy <= 1.8 and ph * 0.04 <= ym <= ph * 0.943:
                        if _has_text_above(rx0, ym, rx1):
                            underlines.append((rx0, ym - 0.8, rx1, ym + 0.8))
    except Exception:
        pass

    # Also detect combining low line glyphs (U+0332/U+0333/U+035F) using preceding glyph bbox when zero-width
    try:
        rd = page.get_text("rawdict")
        for blk in rd.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                for sp in ln.get("spans", []):
                    chars = sp.get("chars", [])
                    for ci, ch in enumerate(chars):
                        if ch.get("c") in ("\u0332", "\u0333", "\u035f"):
                            cx0, cy0, cx1, cy1 = ch["bbox"]
                            if (cx1 - cx0) < 1.5 and ci > 0:
                                px0, py0, px1, py1 = chars[ci - 1]["bbox"]
                                ux0, uy0, ux1, uy1 = px0, max(py0, py1 - 2.2), px1, py1 + 1.2
                            else:
                                ux0, uy0, ux1, uy1 = cx0 - 0.5, max(cy0, cy1 - 2.4), cx1 + 0.5, cy1 + 1.2
                            if ph * 0.04 <= uy1 <= ph * 0.943 and (ux1 - ux0) >= 1.5:
                                underlines.append((ux0, uy0, ux1, uy1))
    except Exception:
        pass

    # Merge adjacent per-character underline rects into word-level bars
    merged = []
    for ux0, uy0, ux1, uy1 in sorted(underlines, key=lambda r: (round(r[1], 1), r[0])):
        if merged and abs(uy0 - merged[-1][1]) <= 3.0 and ux0 <= merged[-1][2] + 8.0:
            merged[-1] = (min(merged[-1][0], ux0), min(merged[-1][1], uy0), max(merged[-1][2], ux1), max(merged[-1][3], uy1))
        else:
            merged.append((ux0, uy0, ux1, uy1))
    return merged


def _ocr_crop(img_gray, tmp_path, lang="hin", psm="6"):
    pad = 14
    canvas = Image.new("L", (img_gray.width + pad * 2, img_gray.height + pad * 2), 255)
    canvas.paste(img_gray, (pad, pad))
    canvas.save(tmp_path)
    res = subprocess.run(
        ["tesseract", tmp_path, "stdout", "-l", lang, "--psm", psm],
        capture_output=True,
        text=True,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
    )
    txt = res.stdout.strip()
    return re.sub(r"[ \t]+", " ", txt).strip()


def _page_lines_and_words(page):
    """Extract sorted lines with spans and word bboxes from fitz dict + words."""
    ph = page.rect.height
    pw = page.rect.width
    d = page.get_text("dict")
    words_raw = page.get_text("words")  # (x0,y0,x1,y1,word,bno,lno,wno)

    footer_y = ph * 0.963
    promo_rects = []
    tg_y0, tg_y1 = ph * 0.963, 0.0
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            y0 = ln["bbox"][1]
            y1 = ln["bbox"][3]
            txt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
            if y0 >= ph * 0.910 and PROMO_RE.search(txt):
                promo_rects.append(ln["bbox"])
                if y0 < ph * 0.965:
                    if y0 < tg_y0:
                        tg_y0 = y0
                        tg_y1 = y1
                    elif y0 <= tg_y0 + 3.0:
                        tg_y1 = max(tg_y1, y1)

    span_entries = []
    lines = []
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            x0, y0, x1, y1 = ln["bbox"]
            spans = ln.get("spans", [])
            txt = "".join(sp.get("text", "") for sp in spans).strip()
            if not txt:
                continue
            if y1 < ph * 0.036 or y0 >= footer_y:
                continue
            if y0 >= ph * 0.910 and PROMO_RE.search(txt):
                continue
            if y0 < ph * 0.145 and PROMO_RE.search(txt):
                continue
            has_red = any(_is_red_color(sp.get("color", 0)) for sp in spans if sp.get("text", "").strip())
            has_black = any(not _is_red_color(sp.get("color", 0)) for sp in spans if sp.get("text", "").strip())
            lines.append({
                "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                "text": txt,
                "has_red": has_red,
                "has_black": has_black,
                "spans": spans,
            })
            for sp in spans:
                span_entries.append((sp["bbox"], _is_red_color(sp.get("color", 0))))

    lines.sort(key=lambda it: (round(it["y0"], 1), it["x0"]))

    words = []
    for wx0, wy0, wx1, wy1, wtxt, *_ in words_raw:
        if wy1 < ph * 0.036 or wy0 >= footer_y:
            continue
        wcx, wcy = (wx0 + wx1) * 0.5, (wy0 + wy1) * 0.5
        if any(px0 - 1 <= wcx <= px1 + 1 and py0 <= wcy <= py1 for px0, py0, px1, py1 in promo_rects):
            continue
        if wy0 >= ph * 0.945 and PROMO_RE.search(wtxt):
            continue
        w_red = False
        for (sx0, sy0, sx1, sy1), s_red in span_entries:
            if sx0 - 1 <= wcx <= sx1 + 1 and sy0 - 1 <= wcy <= sy1 + 1:
                w_red = s_red
                break
        words.append({
            "x0": wx0, "y0": wy0, "x1": wx1, "y1": wy1,
            "text": wtxt, "is_red": w_red,
        })
    words.sort(key=lambda it: (round(it["y0"], 1), it["x0"]))
    return lines, words, pw, ph, (tg_y0, tg_y1)


def _detect_shifts(doc):
    """Locate every DD/MM/YYYY -> (Time) shift header across the PDF."""
    shifts = []
    for p_idx in range(len(doc)):
        lines, _, _, _, _ = _page_lines_and_words(doc[p_idx])
        for ln in lines:
            m = SHIFT_HDR_RE.search(ln["text"])
            if m:
                shifts.append({
                    "date_raw": m.group(1).strip(),
                    "time_raw": re.sub(r"\s+", " ", m.group(2)).strip(),
                    "start_page": p_idx,
                    "start_y": ln["y0"],
                })

    # Sort chronologically by date + start time
    def _sort_key(sh):
        try:
            dt = datetime.strptime(sh["date_raw"], "%d/%m/%Y")
        except Exception:
            dt = datetime(2025, 1, 1)
        tm = re.search(r"(\d{1,2})[:\.](\d{2})\s*(AM|PM)", sh["time_raw"], re.I)
        if tm:
            hh, mm, ap = int(tm.group(1)), int(tm.group(2)), tm.group(3).upper()
            if ap == "PM" and hh != 12:
                hh += 12
            elif ap == "AM" and hh == 12:
                hh = 0
            mins = hh * 60 + mm
        else:
            mins = 0
        return (dt, mins, sh["start_page"])

    for idx, sh in enumerate(shifts):
        if idx + 1 < len(shifts):
            sh["end_page"] = shifts[idx + 1]["start_page"]
            sh["end_y"] = shifts[idx + 1]["start_y"]
        else:
            sh["end_page"] = len(doc) - 1
            sh["end_y"] = 99999.0

    shifts.sort(key=_sort_key)
    day_counts = {}
    for idx, sh in enumerate(shifts, start=1):
        d_dash = sh["date_raw"].replace("/", "-")
        day_counts[d_dash] = day_counts.get(d_dash, 0) + 1
        sh["shift_idx"] = idx
        sh["shift_of_day"] = day_counts[d_dash]
        sh["date_dash"] = d_dash
        t_clean = re.sub(r":00\s*", "", sh["time_raw"]).replace(" ", "")
        sh["filename"] = f"{idx:02d}_{d_dash}_Shift-{sh['shift_of_day']}_{t_clean}.json"
    return shifts


def _parse_answer_key_words(ak_words):
    """Pair every 'Q.<n>' word with the digit '1..4' immediately to its right on the same row."""
    ans_map = {}
    q_items = []
    val_items = []
    for w in ak_words:
        mq = re.match(r"^Q\.?(\d{1,2})$", w["text"].strip(), re.I)
        if mq:
            q_items.append((int(mq.group(1)), w["x0"], (w["y0"] + w["y1"]) * 0.5))
        elif re.match(r"^[1-4]$", w["text"].strip()):
            val_items.append((int(w["text"].strip()) - 1, w["x0"], (w["y0"] + w["y1"]) * 0.5))

    for qn, qx, qy in q_items:
        cands = [(vx - qx, v) for v, vx, vy in val_items if abs(vy - qy) <= 7.0 and 4.0 <= (vx - qx) <= 95.0]
        if cands:
            cands.sort(key=lambda t: t[0])
            ans_map[qn] = cands[0][1]
    return ans_map


def _render_shift_pages(doc, start_page, end_page, zoom=4.0):
    rendered = {}
    for p_idx in range(start_page, end_page + 1):
        page = doc[p_idx]
        lines, words, pw, ph, (tg_y0, tg_y1) = _page_lines_and_words(page)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        img_rgb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        gray = _clean_watermark_gray(img_rgb)
        draw = ImageDraw.Draw(gray)
        draw.rectangle((0, 0, gray.width, int(ph * 0.036 * zoom)), fill=255)
        cutoff_px = int(min(ph * 0.963, tg_y0) * zoom)
        last_y0 = max((l["y0"] for l in lines), default=0.0)
        if lines and last_y0 >= ph * 0.915 and tg_y0 < ph * 0.963 and tg_y1 > tg_y0:
            lo = max(0, int((last_y0 + 6.0) * zoom))
            hi_pt = min(tg_y1 - 1.0, max(tg_y0 + 3.0, tg_y1 - 4.5))
            hi = min(gray.height - 1, int(hi_pt * zoom))
            if lo < hi:
                x_lo = max(0, int(pw * 0.03 * zoom))
                x_hi = min(gray.width, int(pw * 0.97 * zoom))
                strip = gray.crop((x_lo, lo, x_hi, hi + 1))
                w_s, h_s = strip.size
                px = list(strip.getdata())
                best_y = cutoff_px
                best_cnt = 10**9
                for ry in range(h_s):
                    row_slice = px[ry * w_s : (ry + 1) * w_s]
                    cnt = sum(1 for v in row_slice if v < 220)
                    if cnt <= best_cnt:
                        best_cnt = cnt
                        best_y = lo + ry
                cutoff_px = best_y
        draw.rectangle((0, cutoff_px, gray.width, gray.height), fill=255)

        word_boxes = [(w["x0"], w["y0"], w["x1"], w["y1"]) for w in words]
        ul_rects = _collect_underline_rects(page, word_boxes)
        for ux0, uy0, ux1, uy1 in ul_rects:
            draw.rectangle(
                (
                    max(0, int(ux0 * zoom) - 1),
                    max(0, int(uy0 * zoom) - 2),
                    min(gray.width, int(ux1 * zoom) + 1),
                    min(gray.height, int(uy1 * zoom) + 2),
                ),
                fill=255,
            )
        rendered[p_idx] = {
            "gray": gray,
            "lines": lines,
            "words": words,
            "ul_rects": ul_rects,
            "pw": pw,
            "ph": ph,
            "zoom": zoom,
        }
    return rendered


def _ocr_rect(pg_data, box_pt, tmp_path, mask_rects_pt=None, psm="6"):
    zoom = pg_data["zoom"]
    gray = pg_data["gray"]
    x0, y0, x1, y1 = box_pt
    ax0 = max(0, min(gray.width - 4, int(round(x0 * zoom)) - 4))
    ay0 = max(0, min(gray.height - 4, int(round(y0 * zoom)) - 4))
    ax1 = max(ax0 + 4, min(gray.width, int(round(x1 * zoom)) + 4))
    ay1 = max(ay0 + 4, min(gray.height, int(round(y1 * zoom)) + 4))
    crop = gray.crop((ax0, ay0, ax1, ay1))
    if mask_rects_pt:
        draw = ImageDraw.Draw(crop)
        for mx0, my0, mx1, my1 in mask_rects_pt:
            draw.rectangle(
                (
                    max(0, int(round(mx0 * zoom)) - ax0 - 2),
                    max(0, int(round(my0 * zoom)) - ay0 - 2),
                    min(crop.width, int(round(mx1 * zoom)) - ax0 + 2),
                    min(crop.height, int(round(my1 * zoom)) - ay0 + 2),
                ),
                fill=255,
            )
    tight = _tight_ink_crop(crop, pad=16)
    auto_psm = psm if tight.height > 76 else "7"
    txt = _ocr_crop(tight, tmp_path, lang="hin", psm=auto_psm)
    if txt:
        return txt.replace("\u200c", "").replace("\u200d", "")
    for lang_try, psm_try in (("hin", "7"), ("hin", "8"), ("hin", "13"), ("hin", "6"), ("hin", "11"), ("hin+eng", "8")):
        im_try = crop if psm_try == "6" else tight
        txt = _ocr_crop(im_try, tmp_path, lang=lang_try, psm=psm_try)
        if txt:
            return txt.replace("\u200c", "").replace("\u200d", "")
    return ""


def _extract_single_shift(args_tuple):
    pdf_path, sh = args_tuple
    doc = fitz.open(pdf_path)
    tmp_dir = tempfile.mkdtemp(prefix=f"ssc_s{sh['shift_idx']}_")
    tmp_path = os.path.join(tmp_dir, "crop.png")
    try:
        rendered = _render_shift_pages(doc, sh["start_page"], sh["end_page"], zoom=4.0)

        # Collect ordered lines and answer key lines inside [start .. end)
        all_lines = []
        ak_words = []
        in_ak = False
        ak_start_loc = None
        for p_idx in range(sh["start_page"], sh["end_page"] + 1):
            pdata = rendered[p_idx]
            y_min = sh["start_y"] - 1.0 if p_idx == sh["start_page"] else 0.0
            y_max = sh["end_y"] - 1.0 if p_idx == sh["end_page"] else 99999.0
            for ln in pdata["lines"]:
                if not (y_min <= ln["y0"] < y_max):
                    continue
                t = ln["text"].strip()
                if SHIFT_HDR_RE.search(t) or t.lower() == "hindi":
                    continue
                if re.match(r"^Answer\s*key\b", t, re.I):
                    in_ak = True
                    ak_start_loc = (p_idx, ln["y0"])
                    continue
                if in_ak:
                    continue
                ln_rec = dict(ln)
                ln_rec["page"] = p_idx
                all_lines.append(ln_rec)

            for w in pdata["words"]:
                if not (y_min <= w["y0"] < y_max):
                    continue
                if ak_start_loc:
                    ap, ay = ak_start_loc
                    if p_idx > ap or (p_idx == ap and w["y0"] >= ay - 2.0):
                        ak_words.append(w)

        ans_map = _parse_answer_key_words(ak_words)

        # Segment into question chunks Q.1 .. Q.20 + shared passage (Gadyansh)
        q_starts = []
        for idx, ln in enumerate(all_lines):
            if ln["x0"] <= 115.0:
                mq = QNUM_START_RE.match(ln["text"])
                if mq:
                    qn = int(mq.group(1))
                    if 1 <= qn <= 20:
                        q_starts.append((idx, qn))

        # Locate shared passage before first Cloze question (usually Q.16..20, or any black gadyansh block >= 2 lines after options)
        passage_lines = []
        passage_first_q = None
        for idx, ln in enumerate(all_lines):
            if re.search(r"गद्यांश|gadyansh|\u0917\u0926\u094d\u092f\u093e\u0902\u0936", ln["text"]) or (
                "\u0917" in ln["text"] and "ग" in ln["text"]
            ):
                pass
        # Detect un-numbered black prose block between previous question's red options and Q.(next)
        for qs_i in range(len(q_starts)):
            cur_idx, cur_qn = q_starts[qs_i]
            if qs_i == 0:
                pre_lines = all_lines[:cur_idx]
            else:
                prev_idx, _ = q_starts[qs_i - 1]
                # Find last option line between prev_idx and cur_idx
                last_red = -1
                for k in range(prev_idx, cur_idx):
                    if all_lines[k]["has_red"] and not all_lines[k]["has_black"]:
                        last_red = k
                pre_lines = all_lines[last_red + 1:cur_idx] if last_red >= 0 else []
            # A real Gadyansh prompt/passage has >= 2 black lines between Q.15 options and Q.16
            black_pre = [l for l in pre_lines if not l["has_red"] and len(l["text"]) >= 4]
            if len(black_pre) >= 2 and cur_qn >= 11:
                passage_lines = black_pre
                passage_first_q = cur_qn
                break

        passage_text = ""
        if passage_lines:
            p_by_page = {}
            for l in passage_lines:
                p_by_page.setdefault(l["page"], []).append(l)
            p_chunks = []
            for p_idx in sorted(p_by_page.keys()):
                ls = p_by_page[p_idx]
                pdata = rendered[p_idx]
                box = (
                    max(18.0, min(l["x0"] for l in ls) - 4.0),
                    min(l["y0"] for l in ls) - 2.0,
                    min(pdata["pw"] - 18.0, max(max(l["x1"] for l in ls), pdata["pw"] * 0.90) + 4.0),
                    max(l["y1"] for l in ls) + 2.0,
                )
                txt = _ocr_rect(pdata, box, tmp_path, psm="6")
                if txt:
                    p_chunks.append(txt)
            passage_text = " ".join(p_chunks).strip()

        extracted_qs = []
        for qs_i, (s_idx, qn) in enumerate(q_starts):
            e_idx = q_starts[qs_i + 1][0] if qs_i + 1 < len(q_starts) else len(all_lines)
            q_lines = all_lines[s_idx:e_idx]
            # Drop trailing passage lines if attached after this Q's last red option (e.g. after Q.15)
            if passage_lines and qs_i + 1 < len(q_starts) and q_starts[qs_i + 1][1] == passage_first_q:
                p_set = set(id(x) for x in passage_lines)
                q_lines = [l for l in q_lines if id(l) not in p_set]

            # Split q_lines into black stem lines vs red option region lines
            red_indices = [i for i, l in enumerate(q_lines) if l["has_red"] and not l["has_black"]]
            if not red_indices:
                red_indices = [i for i, l in enumerate(q_lines) if l["has_red"]]
            first_red_i = red_indices[0] if red_indices else len(q_lines)
            stem_lines = q_lines[:first_red_i]
            opt_lines = q_lines[first_red_i:]

            # Extract Q stem cleanly via 4.0x crop per page (masking out Q.N)- word on first line)
            s_by_page = {}
            for l in stem_lines:
                s_by_page.setdefault(l["page"], []).append(l)
            stem_parts = []
            ul_hints = []
            for p_idx in sorted(s_by_page.keys()):
                ls = s_by_page[p_idx]
                pdata = rendered[p_idx]
                sx0 = min(l["x0"] for l in ls)
                sy0 = min(l["y0"] for l in ls)
                sx1 = max(max(l["x1"] for l in ls), pdata["pw"] * 0.88)
                sy1 = max(l["y1"] for l in ls)
                masks = []
                # Mask Q.k)- prefix word
                for w in pdata["words"]:
                    if sy0 - 2 <= w["y0"] <= sy1 + 2 and w["x0"] <= sx0 + 48.0:
                        if QNUM_START_RE.match(w["text"]) or re.match(r"^Q\.?$", w["text"], re.I):
                            masks.append((w["x0"], w["y0"], w["x1"], w["y1"]))
                # Detect any underline rects overlapping stem lines
                for ux0, uy0, ux1, uy1 in pdata["ul_rects"]:
                    if sy0 <= uy0 <= sy1 + 4.0:
                        uw_txt = _ocr_rect(pdata, (ux0 - 2.0, uy0 - 16.0, ux1 + 2.0, uy0 - 0.5), tmp_path, psm="7")
                        if uw_txt:
                            ul_hints.append(uw_txt.strip())
                s_txt = _ocr_rect(pdata, (sx0, sy0, sx1, sy1), tmp_path, mask_rects_pt=masks, psm="6")
                s_txt = QNUM_START_RE.sub("", s_txt).strip()
                s_txt = re.sub(r"^[\)\-\:\.\s]+", "", s_txt).strip()
                if s_txt:
                    stem_parts.append(s_txt)
            q_stem = " ".join(stem_parts).strip()

            # Locate option markers 1..4 inside opt_lines (across 1 or 2 pages)
            opts_out = ["", "", "", ""]
            if opt_lines:
                o_by_page = {}
                for l in opt_lines:
                    o_by_page.setdefault(l["page"], []).append(l)
                def _collect_opt_markers(require_red):
                    markers = []
                    for p_idx in sorted(o_by_page.keys()):
                        ls = o_by_page[p_idx]
                        pdata = rendered[p_idx]
                        oy_min = min(l["y0"] for l in ls) - 2.0
                        oy_max = max(l["y1"] for l in ls) + 2.0
                        for w in pdata["words"]:
                            if oy_min <= w["y0"] <= oy_max and (not require_red or w["is_red"]):
                                mw = OPT_WORD_RE.match(w["text"].strip())
                                if mw:
                                    markers.append({
                                        "k": int(mw.group(1)),
                                        "page": p_idx,
                                        "x0": w["x0"],
                                        "x1": w["x1"],
                                        "y0": w["y0"],
                                        "y1": w["y1"],
                                        "inline": bool(mw.group(2).strip()),
                                    })
                    return markers

                opt_markers = _collect_opt_markers(require_red=True)
                if len(opt_markers) < 4:
                    opt_markers = _collect_opt_markers(require_red=False)

                # Deduplicate preserving strictly increasing 1,2,3,4
                picked = {}
                for m in opt_markers:
                    k_num = m["k"]
                    if k_num not in picked:
                        picked[k_num] = m

                # Group picked markers by (page, visual row)
                sorted_m = sorted(picked.values(), key=lambda m: (m["page"], round(m["y0"], 1), m["x0"]))
                rows = []
                for m in sorted_m:
                    if rows and rows[-1][0]["page"] == m["page"] and abs(m["y0"] - rows[-1][0]["y0"]) <= 6.0:
                        rows[-1].append(m)
                    else:
                        rows.append([m])

                for r_idx, row in enumerate(rows):
                    row.sort(key=lambda m: m["x0"])
                    p_idx = row[0]["page"]
                    pdata = rendered[p_idx]
                    ls_p = o_by_page[p_idx]
                    page_y_end = max(l["y1"] for l in ls_p) + 2.0
                    next_y0 = rows[r_idx + 1][0]["y0"] - 2.0 if (r_idx + 1 < len(rows) and rows[r_idx + 1][0]["page"] == p_idx) else page_y_end
                    row_y0 = min(m["y0"] for m in row) - 2.0
                    row_y1 = max(row_y0 + 14.0, next_y0)

                    for m_idx, m in enumerate(row):
                        if m["inline"]:
                            cx0 = max(0.0, m["x0"] - 0.5)
                        else:
                            next_ws = [
                                w["x0"] for w in pdata["words"]
                                if abs(w["y0"] - m["y0"]) <= 4.0 and w["x0"] > m["x0"] + 0.5
                            ]
                            nx0 = min(next_ws) if next_ws else None
                            if nx0 is not None and nx0 >= m["x1"] + 1.2:
                                cx0 = (m["x1"] + nx0) * 0.5
                            elif nx0 is not None:
                                cx0 = max(0.0, m["x0"] - 0.5)
                            else:
                                cx0 = m["x1"] + 0.3
                        cx1 = row[m_idx + 1]["x0"] - 3.0 if m_idx + 1 < len(row) else pdata["pw"] * 0.94
                        if cx1 <= cx0 + 4.0:
                            cx1 = cx0 + 60.0
                        ot = _ocr_rect(pdata, (cx0, row_y0, cx1, row_y1), tmp_path, psm="6")
                        dev_k = chr(0x0966 + m["k"]) if 1 <= m["k"] <= 4 else ""
                        ot = re.sub(rf"^(?:[{m['k']}{dev_k}1-4१-४lI\|]\s*[\.\)\-:]+\s*)", "", ot).strip()
                        ot = re.sub(r"\s+", " ", ot).strip()
                        if 1 <= m["k"] <= 4:
                            opts_out[m["k"] - 1] = ot

            extracted_qs.append({
                "q_num": qn,
                "passage": passage_text if (passage_text and passage_first_q and qn >= passage_first_q) else "",
                "q_text": q_stem,
                "fitz_raw": " ".join(l["text"] for l in q_lines),
                "underline_hints": ul_hints,
                "options": opts_out,
                "correct_idx": ans_map.get(qn, -1),
                "page": q_lines[0]["page"] + 1 if q_lines else sh["start_page"] + 1,
            })

        return {
            "shift_idx": sh["shift_idx"],
            "date_raw": sh["date_raw"],
            "date_dash": sh["date_dash"],
            "time_raw": sh["time_raw"],
            "shift_of_day": sh["shift_of_day"],
            "filename": sh["filename"],
            "title": f"SSC GD 2025 ({sh['date_dash']} Shift-{sh['shift_of_day']} {sh['time_raw']}) - Hindi",
            "ans_count": len(ans_map),
            "questions": extracted_qs,
        }
    finally:
        doc.close()
        for f in os.listdir(tmp_dir):
            try:
                os.remove(os.path.join(tmp_dir, f))
            except Exception:
                pass
        try:
            os.rmdir(tmp_dir)
        except Exception:
            pass


def stage_extract(pdf_path, out_raw_json, workers=4):
    doc = fitz.open(pdf_path)
    total_pages = len(doc)
    shifts = _detect_shifts(doc)
    doc.close()
    print(f"PDF pages={total_pages}, detected shifts={len(shifts)}", flush=True)

    tasks = [(pdf_path, sh) for sh in shifts]
    out_shifts = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for res in pool.map(_extract_single_shift, tasks):
            out_shifts.append(res)
            missing_ans = sum(1 for q in res["questions"] if q["correct_idx"] not in (0, 1, 2, 3))
            empty_q = sum(1 for q in res["questions"] if not q["q_text"].strip())
            empty_o = sum(1 for q in res["questions"] for o in q["options"] if not str(o).strip())
            print(
                f"  Shift {res['shift_idx']:02d} ({res['date_dash']} {res['time_raw']}): "
                f"qs={len(res['questions'])} ans={res['ans_count']} miss_ans={missing_ans} empty_q={empty_q} empty_o={empty_o}",
                flush=True,
            )

    ensure_dir(os.path.dirname(os.path.abspath(out_raw_json)))
    with open(out_raw_json, "w", encoding="utf-8") as f:
        json.dump({"total_pages": total_pages, "total_shifts": len(out_shifts), "shifts": out_shifts}, f, ensure_ascii=False, indent=2)
    print(f"Saved raw extracted shifts -> {out_raw_json}", flush=True)


def stage_format(raw_json_path, out_root, zip_path=None):
    with open(raw_json_path, "r", encoding="utf-8") as f:
        raw_data = json.load(f)

    sub_dir = ensure_dir(os.path.join(out_root, "SSC GD 2025 Hindi"))
    folder_path = "Competitive / Government & Competitive Exams / SSC / SSC GD / Constable 2025 / Hindi"

    all_to_translate = []
    translate_targets = []
    shifts = raw_data.get("shifts", [])

    # Optional Gemini AI polish & translation when GEMINI_API_KEY is available
    use_gemini = bool(os.environ.get("GEMINI_API_KEY", "").strip())

    for sh in shifts:
        qs_raw = sh.get("questions", [])
        if use_gemini and qs_raw:
            prepped = []
            for q in qs_raw:
                full_q = f"{q['passage']}\n\n{q['q_text']}" if q.get("passage") else q["q_text"]
                prepped.append({
                    "section": "Hindi",
                    "q_text": full_q,
                    "options": q.get("options", ["", "", "", ""]),
                    "correct_idx": q.get("correct_idx", -1),
                    "explanation": q.get("expl_hi", ""),
                })
            verified, ai_ok = verify_questions_with_ai(prepped, target_langs=("hi", "en"))
            if ai_ok:
                for q, v in zip(qs_raw, verified):
                    q["_ai"] = v

        for q in qs_raw:
            if not q.get("q_en"):
                full_q = f"{q['passage']}\n\n{q['q_text']}" if q.get("passage") else q["q_text"]
                ai = q.get("_ai") or {}
                if not ai.get("q_en"):
                    translate_targets.append((q, full_q, q.get("options", ["", "", "", ""])))
                    all_to_translate.extend([full_q] + list(q.get("options", ["", "", "", ""]))[:4])

    if all_to_translate:
        print(f"Translating {len(translate_targets)} Hindi questions -> English...", flush=True)
        en_flat = translate_bundle(all_to_translate, target_lang="en", source_lang="hi")
        cur = 0
        for q, _, _ in translate_targets:
            blk = en_flat[cur:cur + 5]
            cur += 5
            q["q_en"] = blk[0] if len(blk) > 0 else ""
            q["opts_en"] = blk[1:5] if len(blk) >= 5 else list(q.get("options", ["", "", "", ""]))[:4]
        save_cache()

    for sh in shifts:
        formatted_qs = []
        for idx, q in enumerate(sh.get("questions", []), start=1):
            full_hi = f"{q['passage']}\n\n{q['q_text']}" if q.get("passage") else q["q_text"]
            ai = q.get("_ai") or {}
            q_hi = (q.get("q_hi") or ai.get("q_hi") or full_hi).strip()
            q_en = (q.get("q_en") or ai.get("q_en") or q_hi).strip()
            opts_hi = [str(x).strip() for x in (q.get("opts_hi") or ai.get("opts_hi") or q.get("options", ["", "", "", ""]))][:4]
            opts_en = [str(x).strip() for x in (q.get("opts_en") or ai.get("opts_en") or opts_hi)][:4]
            while len(opts_hi) < 4:
                opts_hi.append("")
            while len(opts_en) < 4:
                opts_en.append("")

            expl_hi = (q.get("expl_hi") or ai.get("expl_hi") or "").strip()
            expl_en = (q.get("expl_en") or ai.get("expl_en") or "").strip()
            expl_comb = f"{expl_hi} / {expl_en}" if (expl_hi and expl_en and expl_hi != expl_en) else (expl_hi or expl_en)

            c_idx = q.get("correct_idx", -1)
            c_let = IDX_TO_LETTER[c_idx] if isinstance(c_idx, int) and 0 <= c_idx <= 3 else "?"

            q_comb = f"{q_hi} / {q_en}" if (q_en and q_en != q_hi) else q_hi
            opts_comb = [f"{h} / {e}" if (e and e != h) else h for h, e in zip(opts_hi, opts_en)]

            formatted_qs.append({
                "questionNumber": idx,
                "questionText": q_comb,
                "textByLang": {"hi": q_hi, "en": q_en},
                "options": opts_comb,
                "optionsByLang": {"hi": opts_hi, "en": opts_en},
                "correctAnswerIndex": c_idx,
                "correctAnswerLetter": c_let,
                "explanation": expl_comb,
                "explanationByLang": {"hi": expl_hi, "en": expl_en},
                "section": "Hindi",
                "subject": "Hindi",
                "positiveMarks": 2.0,
                "negativeMarks": 0.25,
                "imageUrl": "",
                "optionImages": [],
                "explanationImageUrl": "",
            })

        test_obj = {
            "title": sh["title"],
            "testType": "Previous Year Paper",
            "folderPath": folder_path,
            "totalQuestions": len(formatted_qs),
            "durationMinutes": 60,
            "totalMarks": round(len(formatted_qs) * 2.0, 2),
            "positiveMarks": 2.0,
            "negativeMarks": 0.25,
            "languages": ["hi", "en"],
            "questions": formatted_qs,
        }
        out_fp = os.path.join(sub_dir, sh["filename"])
        with open(out_fp, "w", encoding="utf-8") as f:
            json.dump(test_obj, f, ensure_ascii=False, indent=2)

    guide_path = os.path.join(out_root, "README_FOLDER_GUIDE.txt")
    with open(guide_path, "w", encoding="utf-8") as gf:
        gf.write(
            "SSC GD 2025 Hindi All 42 Shifts Compilation (Maker-X JSON Package)\n"
            f"Folder Path: {folder_path}\n"
            "Each shift contains 20 Hindi questions (+2.0 / -0.25 marks, 60 minutes, languages: hi + en).\n"
        )

    rep = audit_directory(target_dir=out_root, min_questions=10, enforce_min_questions=True)
    if zip_path:
        ensure_dir(os.path.dirname(os.path.abspath(zip_path)))
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(out_root):
                for fn in sorted(files):
                    fp = os.path.join(root, fn)
                    rel = os.path.relpath(fp, out_root)
                    zf.write(fp, arcname=rel)
        print(f"Packaged ZIP -> {zip_path}", flush=True)
    return rep


def main():
    ap = argparse.ArgumentParser(description="RBE SSC GD 2025 Hindi 42-Shift Factory")
    ap.add_argument("--stage", required=True, choices=["extract", "format"])
    ap.add_argument("--pdf", default="")
    ap.add_argument("--raw-json", required=True)
    ap.add_argument("--out-root", default="")
    ap.add_argument("--zip-out", default="")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    if args.stage == "extract":
        stage_extract(args.pdf, args.raw_json, workers=args.workers)
    else:
        stage_format(args.raw_json, args.out_root, zip_path=args.zip_out or None)


if __name__ == "__main__":
    main()
