#!/usr/bin/env python3
"""
High-Accuracy Geometric Card & Row Segmenter + OCR Worker for Punjab Police 2025 TCS PDFs.
Segments every page deterministically using table borders & tick/cross columns:
  - Profile Boxes (Exam Date, Exam Shift)
  - Section Banners (between cards)
  - Question Text boxes (cropped cleanly right of Q.N column -> zero lost words or Q.100 wrapping bugs)
  - Individual Option Rows 1..4 (zero Question ID leakage, zero merged/dropped options)
  - Deterministic Green-Tick Answer Detection inside each option row
  - Automatic Question Diagram & Option Figure cropping with Cloudinary upload
"""

import argparse
import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor

try:
    import fitz
except ImportError:
    fitz = None
from PIL import Image, ImageChops, ImageDraw, ImageOps

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))

from cloudinary_uploader import is_configured as cloud_ready, upload_bytes


def _has_top_edge_card(mn_img):
    """Return True when page starts a Question Card right at y=0..30 (e.g. 2023 sheets without browser header)."""
    w, h = mn_img.size
    px = mn_img.load()
    min_cnt = int(w * 0.85 * 0.85)
    x0, x1 = int(w * 0.07), int(w * 0.92)
    for y in range(0, max(6, int(h * 0.006))):
        if sum(1 for x in range(x0, x1) if px[x, y] < 242) >= min_cnt:
            return True
    qn_ink = sum(1 for y in range(int(h * 0.005), int(h * 0.028)) for x in range(int(w * 0.035), int(w * 0.070)) if px[x, y] < 165)
    if qn_ink >= 100:
        rt_ink = sum(1 for y in range(2, int(h * 0.030)) for x in range(int(w * 0.70), int(w * 0.97)) if px[x, y] < 180)
        if rt_ink < 1800:
            return True
    return False


def _clean_page_images(img_rgb, top_edge=None, bot_frac=None):
    """
    Create watermark-cleaned RGB (for diagram crops) and min-channel grayscale (for geometry) at 2.0x.
    Preserves black, red, green text and gray section headers while removing pale pink DailyJobAlert watermark.
    """
    w, h = img_rgb.size
    r, g, b = img_rgb.split()
    mn = ImageChops.darker(r, ImageChops.darker(g, b))
    if top_edge is None:
        top_edge = _has_top_edge_card(mn)
    bf = bot_frac if bot_frac is not None else (0.965 if top_edge else 0.945)

    mask = mn.point(lambda p: 255 if p > 195 else 0)
    white_bg = Image.new("RGB", (w, h), (255, 255, 255))
    cleaned_rgb = Image.composite(white_bg, img_rgb, mask)
    draw_rgb = ImageDraw.Draw(cleaned_rgb)
    if not top_edge:
        draw_rgb.rectangle((0, 0, w, int(h * 0.031)), fill=(255, 255, 255))
    draw_rgb.rectangle((0, int(h * bf), w, h), fill=(255, 255, 255))

    return mn, cleaned_rgb


def _clean_ocr_image35(img_rgb35, top_edge=False, bot_frac=None):
    """Create high-res option OCR, banner binary, ink boost, and pink-erased neutral grayscale for Gurmukhi/profile OCR."""
    w, h = img_rgb35.size
    r, g, b = img_rgb35.split()
    mn = ImageChops.darker(r, ImageChops.darker(g, b))
    pink_diff = ImageChops.subtract(r, ImageChops.lighter(g, b))
    bf = bot_frac if bot_frac is not None else (0.965 if top_edge else 0.945)

    # Neutral OCR (black/gray text: questions, Q.N, passages, profile boxes): strip pink watermark down to mn=145
    pink_mask_all = ImageChops.darker(
        pink_diff.point(lambda d: 255 if d > 12 else 0),
        ImageChops.darker(
            mn.point(lambda p: 255 if p >= 145 else 0),
            r.point(lambda v: 255 if v >= 182 else 0),
        ),
    )
    mn_no_pink = ImageChops.lighter(mn, pink_mask_all)
    neutral_ocr = mn_no_pink.point(
        lambda p: 255 if p > 204 else (0 if p < 120 else int((p - 120) * 255 / 84))
    )

    # Option OCR (supports pale/medium red and green option text while wiping DailyJobAlert pale/medium pink watermark)
    wm_opt = ImageChops.darker(
        pink_diff.point(lambda d: 255 if d > 15 else 0),
        ImageChops.darker(
            r.point(lambda v: 255 if v >= 220 else 0),
            mn.point(lambda p: 255 if p >= 180 else 0),
        ),
    )
    mn_opt = ImageChops.lighter(mn, wm_opt)
    cleaned_ocr = mn_opt.point(
        lambda p: 255 if p > 206 else (0 if p < 148 else int((p - 148) * 255 / 58))
    )

    banner_bw = mn_no_pink.point(lambda p: 255 if p > 218 else 0)
    boost_bw = mn_opt.point(
        lambda p: 255 if p > 212 else (0 if p < 164 else int((p - 164) * 255 / 48))
    )

    for im in (cleaned_ocr, banner_bw, boost_bw, neutral_ocr):
        draw = ImageDraw.Draw(im)
        if not top_edge:
            draw.rectangle((0, 0, w, int(h * 0.032)), fill=255)
        draw.rectangle((0, int(h * bf), w, h), fill=255)

    return cleaned_ocr, banner_bw, boost_bw, neutral_ocr


def _strip_table_lines(gray_img):
    """Erase long horizontal & vertical grid lines from bordered Profile Boxes before Tesseract OCR."""
    im = gray_img.copy()
    w, h = im.size
    px = im.load()
    draw = ImageDraw.Draw(im)
    h_thresh = max(10, int((w * 0.5) * 0.55))
    v_thresh = max(10, int((h * 0.5) * 0.35))
    for y in range(h):
        if sum(1 for x in range(0, w, 2) if px[x, y] < 220) >= h_thresh:
            draw.line((0, y, w, y), fill=255)
    for x in range(w):
        if sum(1 for y in range(0, h, 2) if px[x, y] < 220) >= v_thresh:
            draw.line((x, 0, x, h), fill=255)
    return im


def _tight_crop(gray_img):
    """Tightly trim blank outer margins around dark ink for reliable --psm 13 single-line OCR."""
    inv = ImageOps.invert(gray_img)
    bbox = inv.getbbox()
    return gray_img.crop(bbox) if bbox else gray_img


def _ocr_crop_text(crop_img, tmp_path, lang="pan+eng", psm="6", extra_args=None):
    padded = ImageOps.expand(crop_img, border=24, fill=255)
    padded.save(tmp_path, format="PNG")
    cmd = ["tesseract", tmp_path, "stdout", "-l", lang, "--psm", str(psm)]
    if extra_args:
        cmd.extend(extra_args)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 and "+" in lang:
        cmd2 = ["tesseract", tmp_path, "stdout", "-l", "eng", "--psm", str(psm)]
        if extra_args:
            cmd2.extend(extra_args)
        res = subprocess.run(cmd2, capture_output=True, text=True)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in res.stdout.splitlines() if ln.strip()]
    return "\n".join(lines)


def _ocr_crop_tsv_bottom(crop_img, tmp_path, lang="pan+eng", psm="6", return_words=False):
    """Return (text, max_word_bottom_y[, words_list]) relative to unpadded crop_img. Quote-safe TSV split."""
    pad = 24
    cw, ch = crop_img.size
    padded = ImageOps.expand(crop_img, border=pad, fill=255)
    padded.save(tmp_path, format="PNG")
    res = subprocess.run(
        ["tesseract", tmp_path, "stdout", "-l", lang, "--psm", str(psm), "tsv"],
        capture_output=True,
        text=True,
    )
    tsv_lines = res.stdout.splitlines()
    if not tsv_lines:
        return ("", 0, []) if return_words else ("", 0)
    hdr = tsv_lines[0].split("\t")
    cidx = {name: i for i, name in enumerate(hdr)}
    if "text" not in cidx or "left" not in cidx or "top" not in cidx or "height" not in cidx:
        return ("", 0, []) if return_words else ("", 0)

    by_line = {}
    max_bot = 0
    for raw_ln in tsv_lines[1:]:
        cols = raw_ln.split("\t")
        if len(cols) <= cidx["text"]:
            continue
        txt = cols[cidx["text"]].strip()
        if not txt:
            continue
        try:
            blk = int(cols[cidx["block_num"]])
            par = int(cols[cidx["par_num"]])
            ln = int(cols[cidx["line_num"]])
            left = int(cols[cidx["left"]])
            top = int(cols[cidx["top"]])
            wid = int(cols[cidx["width"]]) if "width" in cidx else 24
            bot = top + int(cols[cidx["height"]])
            conf = float(cols[cidx["conf"]]) if "conf" in cidx else -1.0
        except Exception:
            continue
        max_bot = max(max_bot, bot)
        by_line.setdefault((blk, par, ln), []).append((top, left, txt, wid, bot, conf))

    lines = []
    words_out = []
    for k in sorted(by_line.keys(), key=lambda key: min(x[0] for x in by_line[key])):
        ws = sorted(by_line[k], key=lambda x: x[1])
        lines.append(" ".join(x[2] for x in ws).strip())
        for tp, lf, tx, wd, bt, cf in ws:
            words_out.append({
                "text": tx,
                "conf": cf,
                "box": (max(0, lf - pad), max(0, tp - pad), min(cw, lf + wd - pad), min(ch, bt - pad)),
            })
    unpadded_bot = max(0, max_bot - pad) if max_bot > 0 else 0
    full_txt = " ".join(lines).strip()
    return (full_txt, unpadded_bot, words_out) if return_words else (full_txt, unpadded_bot)


_KEEP_EN_TOKENS = frozenset({
    "km", "cm", "mm", "kg", "gm", "mg", "ml", "hr", "min", "sec", "am", "pm", "vs",
    "no", "id", "ms", "gst", "gdp", "cpu", "gpu", "ram", "rom", "usb", "pdf", "url",
    "http", "https", "html", "sql", "ai", "it", "gk", "pufa", "dna", "rna", "ph",
    "tv", "fm", "led", "lcd", "atm", "otp", "sms", "sim", "co", "so", "h2o", "co2",
    "mid", "term", "help", "word", "excel", "powerpoint", "project", "sanjay",
    "she", "box", "wifi", "wi", "fi", "to", "cc", "bcc", "gmail", "pda",
})


def _strip_opt_qid_artifacts(crop_img):
    """Erase long horizontal top/bottom box border strokes (e.g. Question ID box top line) from option crops."""
    im = crop_img.copy()
    w, h = im.size
    if w < 120 or h < 12:
        return im
    px = im.load()
    draw = ImageDraw.Draw(im)
    h_thresh = max(45, int(w * 0.22))
    for y in range(h):
        if sum(1 for x in range(int(w * 0.25), w, 2) if px[x, y] < 210) >= h_thresh:
            # Erase horizontal line pixels inside right zone so Option 4 doesn't pick up '_______'
            draw.line((int(w * 0.25), y, w, y), fill=255)
    return im


def _ocr_eng_span(crop_img, box, tmp_path):
    cw, ch = crop_img.size
    bx0 = max(0, box[0] - 8)
    by0 = max(0, box[1] - 6)
    bx1 = min(cw, box[2] + 8)
    by1 = min(ch, box[3] + 6)
    if bx1 - bx0 < 6 or by1 - by0 < 6:
        return "", -1.0
    scrop = crop_img.crop((bx0, by0, bx1, by1))
    txt, _, ws = _ocr_crop_tsv_bottom(scrop, tmp_path, lang="eng", psm="7", return_words=True)
    confs = [w["conf"] for w in ws if w.get("conf", -1) >= 0]
    mconf = (sum(confs) / len(confs)) if confs else -1.0
    return txt.strip(), mconf


def _rescue_mixed_pan_eng(crop_img, words_list, tmp_path, is_option=False):
    """
    Fix Tesseract pan+eng script-switching hallucinations:
      1) Parenthesized English '(...)' misread with Gurmukhi digits or symbols -> OCR slice in lang='eng'
      2) Punjabi prefix before '(English Phrase)' misread as non-Gurmukhi Latin -> OCR slice in lang='pan'
      3) Contiguous token spans with Gurmukhi digits [੦-੯], '॥', or noise brackets -> OCR slice in lang='eng'
      4) Short acronyms / code options ('To', 'BCC', 'CC', 'GJBJ') misread in Gurmukhi -> verify with 'eng' TSV
    """
    if not words_list:
        return ""
    cw, ch = crop_img.size
    full_txt = " ".join(w["text"] for w in words_list)

    # Whole-crop English fallback when pan+eng misreads an entire English passage/question as Gurmukhi-digit gibberish (e.g. '€0।1ਹ।ਏ1੬।15011:...')
    if not is_option and len(re.findall(r"[\u0A66-\u0A6F]", full_txt)) >= 4:
        en_full, _, en_fws = _ocr_crop_tsv_bottom(crop_img, tmp_path, lang="eng", psm="6", return_words=True)
        en_full = en_full.strip()
        confs = [w["conf"] for w in en_fws if w.get("conf", -1) >= 0]
        mconf = (sum(confs) / len(confs)) if confs else 0.0
        en_letters = len(re.findall(r"[A-Za-z]", en_full))
        en_noise = len(re.findall(r"[`~|_{}\[\]]", en_full))
        if en_full and mconf >= 60.0 and en_letters >= 25 and en_noise <= 3:
            return re.sub(r"\s+", " ", en_full).strip()

    # Short non-Gurmukhi option check (e.g. '੪' -> 'To', '੪੪' -> 'BCC', '=) 1' -> 'BCC', 'ਉਇ' -> 'CC', '[੭' -> 'Q', '6੧4੧' -> 'GJBJ')
    if is_option and len(words_list) <= 3 and (
        re.search(r"[\u0A66-\u0A6F\[\]{}\|॥=€]", full_txt)
        or (len(full_txt) <= 5 and not re.search(r"[\u0A00-\u0A7F]{2,}", full_txt))
        or (len(full_txt) <= 4 and re.search(r"^[\u0A00-\u0A7F]{1,3}$", full_txt))
    ):
        en_txt, _, en_ws = _ocr_crop_tsv_bottom(crop_img, tmp_path, lang="eng", psm="7", return_words=True)
        en_txt = en_txt.strip()
        confs = [w["conf"] for w in en_ws if w.get("conf", -1) >= 0]
        mconf = (sum(confs) / len(confs)) if confs else 0.0
        # Only override short Gurmukhi if eng gives high-confidence ASCII word/acronym (never clobber 'ਚਾਕੂ'/'ਨੌਂ')
        min_req = 55.0 if re.search(r"[\u0A66-\u0A6F\[\]\|॥=€]", full_txt) else 76.0
        if (
            en_txt
            and mconf >= min_req
            and re.search(r"[A-Za-z0-9]", en_txt)
            and re.fullmatch(r"[A-Za-z0-9\s\-\.\(\)\/\,\+:']+", en_txt)
            and not (len(en_txt) == 1 and re.search(r"[\u0A01-\u0A65]", full_txt))
        ):
            return en_txt

    n = len(words_list)
    used = [False] * n
    replacements = {}  # start_idx -> (end_idx_exclusive, replacement_text)

    # Pass 1: Parenthesized bilingual spans '(...)' with Gurmukhi digits / noise / mixed scripts
    i = 0
    while i < n:
        tok = words_list[i]["text"]
        if "(" in tok:
            j = i
            ln_y0, ln_y1 = words_list[i]["box"][1], words_list[i]["box"][3]
            found_close = ")" in tok and tok.find(")") > tok.find("(")
            while not found_close and j + 1 < n:
                nb = words_list[j + 1]["box"]
                if min(ln_y1, nb[3]) <= max(ln_y0, nb[1]) - 8:
                    break  # moved to different line
                j += 1
                if ")" in words_list[j]["text"] or "}" in words_list[j]["text"]:
                    found_close = True
                    break
            span_txt = " ".join(words_list[k]["text"] for k in range(i, j + 1))
            m_par = re.search(r"\(([^()]+)\)?", span_txt)
            inner = m_par.group(1) if m_par else span_txt
            has_bad = bool(
                re.search(r"[\u0A66-\u0A6F%$#|॥><\[\]{}=_~\\]", inner)
                or (re.search(r"[\u0A00-\u0A7F]", inner) and re.search(r"[A-Za-z0-9]", inner))
            )
            if has_bad and len(inner.strip()) >= 2:
                ux0 = min(words_list[k]["box"][0] for k in range(i, j + 1))
                uy0 = min(words_list[k]["box"][1] for k in range(i, j + 1))
                ux1 = max(words_list[k]["box"][2] for k in range(i, j + 1))
                uy1 = max(words_list[k]["box"][3] for k in range(i, j + 1))
                en_s, mconf = _ocr_eng_span(crop_img, (ux0, uy0, ux1, uy1), tmp_path)
                if en_s and mconf >= 45.0 and len(re.findall(r"[A-Za-z0-9]", en_s)) >= 2:
                    pre_par = span_txt[: span_txt.find("(")].strip()
                    if found_close and not en_s.endswith(")"):
                        en_s = en_s.rstrip("} ") + (")" if "(" in en_s else "")
                    if "(" in span_txt and "(" not in en_s:
                        en_s = "(" + en_s
                    rep_val = f"{pre_par} {en_s}".strip() if pre_par else en_s
                    replacements[i] = (j + 1, rep_val)
                    for k in range(i, j + 1):
                        used[k] = True
                    # Also check if option had a bilingual Punjabi prefix BEFORE '(' misread as Latin (e.g. 'Weds Meds (Earthshot Prize)')
                    if is_option and i > 0:
                        pref_idxs = [k for k in range(0, i) if not used[k]]
                        if pref_idxs:
                            pref_txt = " ".join(words_list[k]["text"] for k in pref_idxs)
                            g_cnt = len(re.findall(r"[\u0A00-\u0A7F]", pref_txt))
                            l_cnt = len(re.findall(r"[A-Za-z]", pref_txt))
                            if g_cnt <= 2 and l_cnt >= 3 and re.search(r"[A-Za-z]{4,}", en_s):
                                px0 = max(0, min(words_list[k]["box"][0] for k in pref_idxs) - 8)
                                py0 = max(0, min(words_list[k]["box"][1] for k in pref_idxs) - 6)
                                px1 = min(cw, ux0 - 2)
                                py1 = min(ch, max(words_list[k]["box"][3] for k in pref_idxs) + 6)
                                if px1 - px0 >= 12 and py1 - py0 >= 10:
                                    pa_pref = _ocr_crop_text(crop_img.crop((px0, py0, px1, py1)), tmp_path, lang="pan", psm="7").replace("\n", " ").strip()
                                    if len(re.findall(r"[\u0A00-\u0A7F]", pa_pref)) >= 4:
                                        replacements[pref_idxs[0]] = (pref_idxs[-1] + 1, pa_pref)
                                        for k in pref_idxs:
                                            used[k] = True
                    i = j + 1
                    continue
        i += 1

    # Pass 2: Contiguous token spans containing Gurmukhi digits [੦-੯] or '॥' / symbol-digit mix (e.g. 'MS PowerPoint', 'Gmail', 'A, B, C', '(ii)', 'km/h')
    _CLEAN_PA_RE = re.compile(r"^[\u0A01-\u0A65\u0A70-\u0A76,\.\?!;:'\"“”‘’\-।]+$")
    _NOISE_TRIG_RE = re.compile(r"[\u0A66-\u0A6F॥><\[\]\{\}\|#\$]")
    i = 0
    while i < n:
        if used[i] or not _NOISE_TRIG_RE.search(words_list[i]["text"]):
            i += 1
            continue
        # Expand backwards/forwards across adjacent non-clean-Punjabi tokens on the SAME horizontal line
        st = i
        en = i
        by0, by1 = words_list[i]["box"][1], words_list[i]["box"][3]
        while st > 0 and not used[st - 1] and not _CLEAN_PA_RE.match(words_list[st - 1]["text"]):
            pb = words_list[st - 1]["box"]
            if min(by1, pb[3]) <= max(by0, pb[1]) - 8:
                break
            st -= 1
            by0, by1 = min(by0, pb[1]), max(by1, pb[3])
        while en + 1 < n and not used[en + 1] and not _CLEAN_PA_RE.match(words_list[en + 1]["text"]):
            nb = words_list[en + 1]["box"]
            if min(by1, nb[3]) <= max(by0, nb[1]) - 8:
                break
            en += 1
            by0, by1 = min(by0, nb[1]), max(by1, nb[3])
        ux0 = min(words_list[k]["box"][0] for k in range(st, en + 1))
        uy0 = min(words_list[k]["box"][1] for k in range(st, en + 1))
        ux1 = max(words_list[k]["box"][2] for k in range(st, en + 1))
        uy1 = max(words_list[k]["box"][3] for k in range(st, en + 1))
        en_s, mconf = _ocr_eng_span(crop_img, (ux0, uy0, ux1, uy1), tmp_path)
        if en_s and mconf >= 48.0 and re.search(r"[A-Za-z0-9]", en_s) and "\n" not in en_s:
            replacements[st] = (en + 1, en_s)
            for k in range(st, en + 1):
                used[k] = True
            i = en + 1
            continue
        i += 1

    out = []
    idx = 0
    while idx < n:
        if idx in replacements:
            end_i, rep_txt = replacements[idx]
            out.append(rep_txt)
            idx = end_i
        else:
            out.append(words_list[idx]["text"])
            idx += 1
    return re.sub(r"\s+", " ", " ".join(out)).strip()


def _rescue_latin_words_in_pan(crop_img, words_list, tmp_path):
    """Re-OCR isolated non-English Latin hallucination tokens inside heavy-Gurmukhi text using pure lang='pan'."""
    if not words_list:
        return ""
    cw, ch = crop_img.size
    # Mark indices belonging to genuine contiguous multi-word English clauses (>=3 Latin words & >=14 letters)
    in_eng_clause = set()
    n = len(words_list)
    run = []
    for idx, wobj in enumerate(words_list + [{"text": "ੳ"}]):
        tx = wobj["text"]
        if idx < n and not re.search(r"[\u0A00-\u0A7F]", tx):
            run.append(idx)
        else:
            alpha_cnt = sum(1 for ri in run if re.search(r"[A-Za-z]{2,}", words_list[ri]["text"]))
            lat_chars = sum(len(re.findall(r"[A-Za-z]", words_list[ri]["text"])) for ri in run)
            if alpha_cnt >= 3 and lat_chars >= 14:
                in_eng_clause.update(run)
            run = []

    repaired = []
    for idx, wobj in enumerate(words_list):
        tok = wobj["text"]
        if idx in in_eng_clause or re.search(r"[\u0A00-\u0A7F]", tok) or not re.search(r"[A-Za-z]", tok):
            repaired.append(tok)
            continue
        m_wrap = re.match(r"^([^A-Za-z0-9]*)([A-Za-z0-9]+)([^A-Za-z0-9]*)$", tok)
        if not m_wrap:
            repaired.append(tok)
            continue
        pre, core, post = m_wrap.groups()
        if core.isdigit() or core.lower() in _KEEP_EN_TOKENS:
            repaired.append(tok)
            continue
        is_noise_shape = (
            re.match(r"^[a-z]{1,6}$", core)
            or re.match(r"^[A-Z]{2,5}$", core)
            or re.match(r"^[A-Z][a-z]{1,4}$", core)
            or re.match(r"^[0-9]+[A-Za-z]{2,5}[A-Za-z0-9]*$", core)
            or (core == "I" and pre == "" and post == "")
        )
        if not is_noise_shape:
            repaired.append(tok)
            continue
        bx0, by0, bx1, by1 = wobj["box"]
        wcrop = crop_img.crop((max(0, bx0 - 10), max(0, by0 - 8), min(cw, bx1 + 10), min(ch, by1 + 8)))
        pa_tok = _ocr_crop_text(wcrop, tmp_path, lang="pan", psm="8").replace("\n", " ").strip()
        if pa_tok and re.search(r"[\u0A00-\u0A7F]", pa_tok) and not re.search(r"[A-Za-z]", pa_tok):
            repaired.append(f"{pre}{pa_tok}{post}")
        elif core == "I" and idx == n - 1 and not post:
            repaired.append("।")
        else:
            repaired.append(tok)
    return re.sub(r"\s+", " ", " ".join(repaired)).strip()


def _detect_h_lines(mn_img, x0_frac, x1_frac, min_ratio=0.975, thresh=242, y0_frac=0.031, y1_frac=0.945):
    """Detect uninterrupted horizontal table border lines across [x0_frac..x1_frac]."""
    w, h = mn_img.size
    x0, x1 = int(w * x0_frac), int(w * x1_frac)
    span_w = max(1, x1 - x0)
    min_cnt = int(span_w * min_ratio)
    raw = mn_img.crop((x0, 0, x1, h)).tobytes()
    groups = []
    for y in range(max(0, int(h * y0_frac)), min(h, int(h * y1_frac))):
        row = raw[y * span_w : (y + 1) * span_w]
        if sum(1 for b in row if b < thresh) >= min_cnt:
            if not groups or y - groups[-1][-1] > 4:
                groups.append([y, y])
            else:
                groups[-1][-1] = y
    return [(a + b) // 2 for a, b in groups]


def _max_vert_run_y0(mn_img, x0_frac, y0, x1_frac, y1, min_run=40, thresh=175):
    """Return (max_consecutive_dark_run_px, earliest_page_y0_of_run_ge_min_run) inside region."""
    w, h = mn_img.size
    ax0, ax1 = max(0, int(w * x0_frac)), min(w, int(w * x1_frac))
    ay0, ay1 = max(0, int(y0)), min(h, int(y1))
    if ax1 - ax0 < 8 or ay1 - ay0 < 8:
        return 0, None
    crop = mn_img.crop((ax0, ay0, ax1, ay1))
    cw, ch = crop.size
    raw = crop.tobytes()
    best = 0
    earliest_y0 = None
    for xx in range(0, cw, 2):
        run = 0
        run_st = 0
        for yy in range(ch):
            if raw[yy * cw + xx] < thresh:
                if run == 0:
                    run_st = yy
                run += 1
                if run > best:
                    best = run
                if run >= min_run:
                    py0 = ay0 + run_st
                    if earliest_y0 is None or py0 < earliest_y0:
                        earliest_y0 = py0
            else:
                run = 0
    return best, earliest_y0


def _tight_ink_box(mn_img, y0, y1, x0_frac, x1_frac, min_w=28, min_h=28):
    w, h = mn_img.size
    px = mn_img.load()
    x_lo, x_hi = int(w * x0_frac), int(w * x1_frac)
    y_lo, y_hi = max(0, int(y0)), min(h, int(y1))
    if y_hi - y_lo < min_h:
        return None
    xs, ys = [], []
    for yy in range(y_lo, y_hi, 2):
        for xx in range(x_lo, x_hi, 2):
            if px[xx, yy] < 165:
                xs.append(xx)
                ys.append(yy)
    if not xs:
        return None
    if (max(xs) - min(xs)) < min_w or (max(ys) - min(ys)) < min_h:
        return None
    return (max(0, min(xs) - 8), max(0, min(ys) - 8), min(w, max(xs) + 8), min(h, max(ys) + 8))


def _crop_png_bytes(img_rgb, box):
    buf = io.BytesIO()
    img_rgb.crop(box).save(buf, format="PNG")
    return buf.getvalue()


def _green_tick_row(img_rgb, opt_bounds):
    """Count green pixels inside the checkmark column (x: 10.6%..14.0%) for each of the 4 option rows."""
    w, _ = img_rgb.size
    px = img_rgb.load()
    x0, x1 = int(w * 0.106), int(w * 0.142)
    counts = []
    for k in range(4):
        y0, y1 = opt_bounds[k] + 3, opt_bounds[k + 1] - 3
        gc = 0
        for yy in range(y0, max(y0 + 1, y1), 2):
            for xx in range(x0, x1, 2):
                r, g, b = px[xx, yy]
                if g > 110 and (g - max(r, b)) > 24:
                    gc += 1
        counts.append(gc)
    best = max(range(4), key=lambda k: counts[k])
    return best if counts[best] >= 3 else -1


def _is_dark_cover(img_rgb):
    """Detect dark-blue (2025) or dark-maroon (2023/2024) cover/title pages so we skip OCR cleanly."""
    w, h = img_rgb.size
    pts = [(xf, 0.05) for xf in (0.12, 0.25, 0.75, 0.88)] + [(xf, 0.88) for xf in (0.12, 0.88)]
    samples = [img_rgb.getpixel((int(w * xf), int(h * yf))) for (xf, yf) in pts]
    hits = sum(
        1 for (r, g, b) in samples
        if (r < 75 and g < 105 and b < 145) or (r < 145 and g < 55 and b < 55)
    )
    return hits >= 4


def _detect_mark_blobs(img_rgb, x0_frac=0.082, x1_frac=0.148, y0_frac=0.015, y1_frac=0.955):
    """Detect green tick and red cross blobs (y0, y1, ymid, kind, b_xmin) in the left option column."""
    w, h = img_rgb.size
    w_sc, h_sc = w / 1190.0, h / 1684.0
    px = img_rgb.load()
    x0, x1 = int(w * x0_frac), int(w * x1_frac)
    max_bar_cnt = int((x1 - x0) * 0.80)
    rows = []
    for y in range(int(h * y0_frac), int(h * y1_frac)):
        g_cnt = r_cnt = 0
        g_minx = r_minx = x1
        for x in range(x0, x1):
            r, g, b = px[x, y]
            if min(r, g, b) >= 188:
                continue
            if g > 100 and (g - max(r, b)) > 18:
                g_cnt += 1
                if x < g_minx:
                    g_minx = x
            elif r > 115 and g < 130 and (r - max(g, b)) > 30:
                r_cnt += 1
                if x < r_minx:
                    r_minx = x
        if (g_cnt >= 2 or r_cnt >= 2) and g_cnt <= max_bar_cnt and r_cnt <= max_bar_cnt:
            if g_cnt >= r_cnt:
                rows.append((y, "G", g_minx))
            else:
                rows.append((y, "R", r_minx))

    # Build blobs per icon while splitting out wrapped Line-2 text that shifts leftward of icon head
    blobs = []
    gap_y = max(4, int(4 * h_sc))
    split_dy = int(13 * h_sc)
    head_dy = int(12 * h_sc)
    lshift = max(5, int(5 * w_sc))
    for y, kind, r_minx in rows:
        if blobs and y - blobs[-1][1] <= gap_y and kind == blobs[-1][2][0]:
            b = blobs[-1]
            if (y - b[0]) >= split_dy and r_minx <= b[4] - lshift:
                blobs.append([y, y, [kind], r_minx, r_minx])
            else:
                b[1] = y
                b[2].append(kind)
                if (y - b[0]) <= head_dy:
                    b[4] = min(b[4], r_minx)
                b[3] = min(b[3], r_minx)
        else:
            blobs.append([y, y, [kind], r_minx, r_minx])

    # Drop wrapped Line-2 / Line-3 blobs directly below same-color icon
    marks = []
    min_bh = max(3, int(3 * h_sc))
    drop_dy = int(62 * h_sc)
    for b in blobs:
        if (b[1] - b[0]) < min_bh:
            continue
        ymid = (b[0] + b[1]) // 2
        kind = "G" if b[2].count("G") >= b[2].count("R") else "R"
        b_xmin = b[4]
        if marks and kind == marks[-1][3] and (ymid - marks[-1][2]) <= drop_dy and b_xmin <= marks[-1][4] - lshift:
            continue
        marks.append((b[0], b[1], ymid, kind, b_xmin))
    return marks


def _detect_mark_clusters(img_rgb, x0_frac=0.082, x1_frac=0.148, y1_frac=0.955):
    """Detect groups of 4 tick/cross option icons (green/red) for borderless TCS cards."""
    _, h = img_rgb.size
    h_sc = h / 1684.0
    marks = _detect_mark_blobs(img_rgb, x0_frac=x0_frac, x1_frac=x1_frac, y0_frac=0.015, y1_frac=y1_frac)

    clusters = []
    min_gap, max_gap = int(18 * h_sc), int(225 * h_sc)
    next_guard = int(155 * h_sc)
    i = 0
    while i + 3 < len(marks):
        ys = [marks[i + k][2] for k in range(4)]
        yboxes = [(marks[i + k][0], marks[i + k][1]) for k in range(4)]
        ks = [marks[i + k][3] for k in range(4)]
        gaps = [ys[k + 1] - ys[k] for k in range(3)]
        if all(min_gap <= gp <= max_gap for gp in gaps) and ks.count("G") == 1:
            if i + 4 < len(marks) and (marks[i + 4][2] - ys[3]) < next_guard and ks[0] != "G":
                i += 1
                continue
            mark_x0 = min(marks[i + k][4] for k in range(4))
            clusters.append((ys, yboxes, ks.index("G"), mark_x0))
            i += 4
            continue
        i += 1
    return clusters


def _borderless_card_bounds(mn_img, ys, prev_end, mark_x0=None, x_frame=None, bot_frac=0.945, img_rgb=None):
    """Infer [o0, o1, o2, o3, o4] option row boundaries on borderless TCS cards."""
    w, h = mn_img.size
    w_sc, h_sc = w / 1190.0, h / 1684.0
    px = mn_img.load()
    rgb_px = img_rgb.load() if img_rgb is not None else None
    y_a = max(prev_end + 2, ys[0] - int(155 * h_sc))
    y_b = min(int(h * bot_frac), ys[3] + int(145 * h_sc))
    if x_frame is not None:
        fl, fr = x_frame
        sc = (max(0.55, min(1.0, (fr - fl) / (w * 0.882)))) * w_sc
        x_lo = max(fl + int(12 * sc), (mark_x0 - int(15 * sc)) if mark_x0 is not None else (fl + int((fr - fl) * 0.06)))
        x_hi = int(fl + (fr - fl) * 0.54)
    else:
        x_lo_frac = 0.074 if (mark_x0 is not None and mark_x0 < int(w * 0.116)) else 0.110
        x_lo, x_hi = int(w * x_lo_frac), int(w * 0.535)  # strictly left of Question ID metadata box

    sp_raw = []
    gap_y = max(4, int(4 * h_sc))
    for y in range(y_a, y_b):
        if any(px[x, y] < 185 for x in range(x_lo, x_hi)):
            if sp_raw and y - sp_raw[-1][1] <= gap_y:
                sp_raw[-1][1] = y
            else:
                sp_raw.append([y, y])

    def _span_has_color(y0_s, y1_s):
        if rgb_px is None:
            return False
        cx0 = min(x_hi - 2, x_lo + int(40 * w_sc))
        hits = 0
        for yy in range(max(0, y0_s), min(h, y1_s + 1), 2):
            for xx in range(cx0, x_hi, 3):
                r, g, b = rgb_px[xx, yy]
                if max(r - max(g, b), g - max(r, b)) > 22:
                    hits += 1
                    if hits >= 6:
                        return True
        return False

    # Merge wrapped intra-option lines (gap <= 9*h_sc); never merge black Question text above ys[0] into Option 1
    tol_m = max(4, int(4 * h_sc))
    wrap_gap = int(9 * h_sc)
    sp = []
    for cur in sp_raw:
        if sp and (cur[0] - sp[-1][1]) <= wrap_gap:
            allow_pre_y0 = sp[-1][1] >= ys[0] - tol_m or (sp[-1][0] >= ys[0] - int(45 * h_sc) and _span_has_color(sp[-1][0], sp[-1][1]))
            if allow_pre_y0:
                prev_has_y = any(sp[-1][0] - tol_m <= yk <= sp[-1][1] + tol_m for yk in ys)
                cur_has_y = any(cur[0] - tol_m <= yk <= cur[1] + tol_m for yk in ys)
                if not (prev_has_y and cur_has_y):
                    sp[-1][1] = cur[1]
                    continue
        sp.append([cur[0], cur[1]])

    tops = []
    bots = []
    cand_tol = int(24 * h_sc)
    pad_o = int(10 * h_sc)
    for k in range(4):
        yc = ys[k]
        hit = None
        for s in sp:
            if s[0] - tol_m <= yc <= s[1] + tol_m:
                hit = s
                break
        if hit is None and sp:
            cand = min(sp, key=lambda s: abs((s[0] + s[1]) * 0.5 - yc))
            if abs((cand[0] + cand[1]) * 0.5 - yc) <= cand_tol:
                hit = cand
        if hit is not None:
            tops.append(hit[0])
            bots.append(hit[1])
        else:
            tops.append(yc - pad_o)
            bots.append(yc + pad_o)

    # Absorb any remaining wrapped line spans separated inside Option k before Option k+1
    for k in range(3):
        for s in sp:
            if s[0] > bots[k] and s[1] < tops[k + 1] - 2:
                bots[k] = max(bots[k], s[1])
    opt4_gap, opt4_maxh = int(28 * h_sc), int(55 * h_sc)
    for s in sp:
        if 0 < s[0] - bots[3] <= opt4_gap and (s[1] - s[0]) <= opt4_maxh:
            bots[3] = max(bots[3], s[1])

    o = [0, 0, 0, 0, 0]
    pad_k = max(5, int(5 * h_sc))
    for k in range(1, 4):
        mid = (bots[k - 1] + tops[k]) // 2
        lo_k = ys[k - 1] + pad_k
        hi_k = max(lo_k, ys[k] - pad_k)
        o[k] = max(lo_k, min(hi_k, mid))
    o[4] = min(int(h * bot_frac), max(bots[3], ys[3] + pad_o) + int(6 * h_sc))

    q_prevs = [s for s in sp if s[1] <= tops[0] - tol_m]
    if q_prevs:
        q_bot = q_prevs[-1][1]
        mid0 = (q_bot + tops[0]) // 2
        o[0] = max(prev_end + int(8 * h_sc), min(tops[0] - tol_m, max(tops[0] - int(9 * h_sc), mid0)))
    else:
        o[0] = max(prev_end + int(8 * h_sc), tops[0] - int(6 * h_sc))
    return o


def _segment_question_cards(img_rgb, mn_img, top_edge=False, bot_frac_override=None):
    """Locate every Question Card on the page (bordered tables AND borderless light-gray cards)."""
    if _is_dark_cover(img_rgb):
        return [], []
    w, h = img_rgb.size
    w_sc, h_sc = w / 1190.0, h / 1684.0
    top_frac = 0.0 if top_edge else 0.031
    bot_frac = bot_frac_override if bot_frac_override is not None else (0.965 if top_edge else 0.945)
    top_floor = int(h * top_frac)

    wide_raw = _detect_h_lines(mn_img, 0.07, 0.92, min_ratio=0.96, thresh=242, y0_frac=top_frac, y1_frac=bot_frac)
    wide246 = _detect_h_lines(mn_img, 0.08, 0.90, min_ratio=0.90, thresh=246, y0_frac=top_frac, y1_frac=bot_frac)
    wide_ys = sorted(wide_raw)
    for wy in wide246:
        if not any(abs(wy - w0) <= max(5, int(5 * h_sc)) for w0 in wide_ys):
            wide_ys.append(wy)
    wide_ys.sort()

    mid_ys = _detect_h_lines(mn_img, 0.11, 0.64, min_ratio=0.975, thresh=242, y0_frac=top_frac, y1_frac=bot_frac)

    cards = []
    i = 4
    while i < len(mid_ys):
        has_next = i + 1 < len(mid_ys)
        next_y = mid_ys[i + 1] if has_next else int(h * 0.965)
        gap_after = next_y - mid_ys[i]
        req_gap = int((185 if has_next else 120) * h_sc)
        if gap_after >= req_gap:
            o = mid_ys[i - 4 : i + 1]
            heights = [o[k + 1] - o[k] for k in range(4)]
            if all(int(20 * h_sc) <= hh <= int(195 * h_sc) for hh in heights):
                ans_idx = _green_tick_row(img_rgb, o)
                if ans_idx == -1:
                    px = img_rgb.load()
                    has_red = False
                    for yy in range(o[0] + 3, o[4] - 3, 2):
                        for xx in range(int(w * 0.106), int(w * 0.142), 2):
                            rr, gg, bb = px[xx, yy]
                            if rr > 125 and (rr - max(gg, bb)) > 35:
                                has_red = True
                                break
                        if has_red:
                            break
                    # Skip 2023 Candidate Profile tables with red Website/Telegram links spanning col 2
                    if has_red and o[0] < int(h * 0.38):
                        col2_red = sum(
                            1 for yy in range(o[0] + 3, o[4] - 3, 3) for xx in range(int(w * 0.16), int(w * 0.42), 3)
                            if px[xx, yy][0] > 125 and (px[xx, yy][0] - max(px[xx, yy][1], px[xx, yy][2])) > 35
                        )
                        if col2_red > int(220 * w_sc * h_sc):
                            has_red = False
                    if not has_red:
                        i += 1
                        continue

                prev_card_end = (cards[-1]["o"][4] + int(210 * h_sc)) if cards else top_floor
                cands = [wy for wy in wide_ys if prev_card_end - int(18 * h_sc) <= wy < o[0] - int(8 * h_sc)]
                card_top = cands[-1] if cands else prev_card_end
                inner_divs = [my for my in mid_ys if card_top + int(12 * h_sc) < my < o[0] - int(8 * h_sc)]
                cards.append({
                    "card_top": card_top,
                    "prev_end": prev_card_end,
                    "o": o,
                    "inner_divs": inner_divs,
                    "correct_idx": ans_idx,
                    "borderless": False,
                    "mark_ys": None,
                })
                i += 5
                continue
        i += 1

    # Detect borderless cards whose green/red option mark clusters are not covered by bordered cards
    mark_y1_frac = max(0.955, bot_frac)
    for x_m0, x_m1 in ((0.082, 0.124), (0.110, 0.148), (0.135, 0.172)):
        for ys, yboxes, gidx, mark_x0 in _detect_mark_clusters(img_rgb, x0_frac=x_m0, x1_frac=x_m1, y1_frac=mark_y1_frac):
            if any(c["o"][0] - int(12 * h_sc) <= ys[1] and ys[2] <= c["o"][4] + int(12 * h_sc) for c in cards):
                continue
            prior_o4 = [c["o"][4] for c in cards if c["o"][4] < ys[0] - int(12 * h_sc)]
            prev_end = (max(prior_o4) + int(205 * h_sc)) if prior_o4 else top_floor
            prev_end = min(prev_end, max(top_floor, ys[0] - int(26 * h_sc)))
            o = _borderless_card_bounds(mn_img, ys, prev_end, mark_x0=mark_x0, bot_frac=bot_frac, img_rgb=img_rgb)
            cands = [wy for wy in wide_ys if prev_end - int(18 * h_sc) <= wy < o[0] - int(8 * h_sc)]
            card_top = cands[-1] if cands else prev_end
            cards.append({
                "card_top": card_top,
                "prev_end": prev_end,
                "o": o,
                "inner_divs": [],
                "correct_idx": gidx,
                "borderless": True,
                "mark_ys": yboxes,
                "mark_x0": mark_x0,
            })

    if not cards:
        # Fallback for centered narrow TCS cards (e.g. x=198..993 on w=1190, ~75% frame width)
        px_mn = mn_img.load()
        y_lo_v, y_hi_v = int(h * 0.15), int(h * 0.88)
        v_req = int((y_hi_v - y_lo_v) / 3 * 0.45)
        fl = next((x for x in range(int(w * 0.10), int(w * 0.35)) if sum(1 for y in range(y_lo_v, y_hi_v, 3) if px_mn[x, y] < 245) > v_req), None)
        fr = next((x for x in range(int(w * 0.90), int(w * 0.65), -1) if sum(1 for y in range(y_lo_v, y_hi_v, 3) if px_mn[x, y] < 245) > v_req), None)
        if fl is not None and fr is not None and fr - fl >= int(w * 0.45):
            nw_raw = _detect_h_lines(mn_img, (fl + int(18 * w_sc)) / float(w), (fr - int(18 * w_sc)) / float(w), min_ratio=0.90, thresh=246, y0_frac=top_frac, y1_frac=bot_frac)
            for wy in nw_raw:
                if not any(abs(wy - w0) <= max(5, int(5 * h_sc)) for w0 in wide_ys):
                    wide_ys.append(wy)
            wide_ys.sort()
            sc_nf = max(0.55, min(1.0, (fr - fl) / (w * 0.882)))
            mx_lo = (fl + int((fr - fl) * 0.055)) / float(w)
            mx_hi = (fl + int((fr - fl) * 0.112)) / float(w)
            for ys, yboxes, gidx, mark_x0 in _detect_mark_clusters(img_rgb, x0_frac=mx_lo, x1_frac=mx_hi, y1_frac=mark_y1_frac):
                if any(c["o"][0] - int(12 * h_sc) <= ys[1] and ys[2] <= c["o"][4] + int(12 * h_sc) for c in cards):
                    continue
                prior_o4 = [c["o"][4] for c in cards if c["o"][4] < ys[0] - int(12 * h_sc)]
                prev_end = (max(prior_o4) + int(205 * sc_nf * h_sc)) if prior_o4 else top_floor
                prev_end = min(prev_end, max(top_floor, ys[0] - int(26 * h_sc)))
                o = _borderless_card_bounds(mn_img, ys, prev_end, mark_x0=mark_x0, x_frame=(fl, fr), bot_frac=bot_frac, img_rgb=img_rgb)
                cands = [wy for wy in wide_ys if prev_end - int(18 * h_sc) <= wy < o[0] - int(8 * h_sc)]
                card_top = cands[-1] if cands else prev_end
                cards.append({
                    "card_top": card_top,
                    "prev_end": prev_end,
                    "o": o,
                    "inner_divs": [],
                    "correct_idx": gidx,
                    "borderless": True,
                    "mark_ys": yboxes,
                    "mark_x0": mark_x0,
                    "frame": (fl, fr),
                })

    # Fallback for discrepancy / full-marks black-text cards (no colored tick/cross icons inside wide_ys card box)
    if wide_ys:
        px_mn2 = mn_img.load()
        cand_boxes = []
        min_box_h = int(165 * h_sc)
        if wide_ys[0] - top_floor >= min_box_h:
            cand_boxes.append((top_floor, wide_ys[0]))
        for ji in range(len(wide_ys) - 1):
            if wide_ys[ji + 1] - wide_ys[ji] >= min_box_h:
                cand_boxes.append((wide_ys[ji], wide_ys[ji + 1]))
        if int(h * bot_frac) - wide_ys[-1] >= min_box_h:
            cand_boxes.append((wide_ys[-1], int(h * bot_frac)))
        for ya, yb in cand_boxes:
            if any(ya - int(15 * h_sc) <= c["o"][0] <= yb for c in cards):
                continue
            y_v0, y_v1 = ya + int(12 * h_sc), yb - int(12 * h_sc)
            v_spans = max(1, (y_v1 - y_v0) // 4)
            if any(sum(1 for yy in range(y_v0, y_v1, 4) if px_mn2[xx, yy] < 220) >= int(v_spans * 0.55) for xx in range(int(w * 0.18), int(w * 0.30), 2)):
                continue
            for c_lo_f, c_hi_f, g_lo_f, g_hi_f in ((0.105, 0.123, 0.123, 0.128), (0.115, 0.128, 0.128, 0.132), (0.132, 0.146, 0.146, 0.151)):
                c_lo, c_hi = int(w * c_lo_f), int(w * c_hi_f)
                g_lo, g_hi = int(w * g_lo_f), int(w * g_hi_f)
                raw_sp = []
                for yy in range(ya + int(32 * h_sc), yb - int(55 * h_sc)):
                    if any(px_mn2[xx, yy] < 195 for xx in range(c_lo, c_hi)):
                        if raw_sp and yy - raw_sp[-1][1] <= max(3, int(3 * h_sc)):
                            raw_sp[-1][1] = yy
                        else:
                            raw_sp.append([yy, yy])
                filt_sp = []
                for s0, s1 in raw_sp:
                    if not (int(8 * h_sc) <= s1 - s0 <= int(28 * h_sc)):
                        continue
                    if sum(1 for yy in range(s0, s1 + 1) for xx in range(g_lo, g_hi + 1) if px_mn2[xx, yy] < 200) > int(2 * h_sc):
                        continue
                    if sum(1 for yy in range(s0, s1 + 1) for xx in range(max(0, c_lo - int(7 * w_sc)), c_lo - 1) if px_mn2[xx, yy] < 185) > int(2 * h_sc):
                        continue
                    if any(px_mn2[xx, yy] < 200 for yy in range(s0, s1 + 1) for xx in range(g_hi + 2, int(w * 0.50), 2)):
                        filt_sp.append((s0, s1))
                found_ni = False
                for si in range(len(filt_sp) - 3):
                    g4 = filt_sp[si : si + 4]
                    ys4 = [(a + b) // 2 for a, b in g4]
                    if all(int(22 * h_sc) <= ys4[k + 1] - ys4[k] <= int(195 * h_sc) for k in range(3)):
                        o = _borderless_card_bounds(mn_img, ys4, ya, mark_x0=c_lo, bot_frac=bot_frac, img_rgb=img_rgb)
                        is_2023_col = c_lo_f < 0.112
                        cards.append({
                            "card_top": ya,
                            "prev_end": ya,
                            "o": o,
                            "inner_divs": [],
                            "correct_idx": 0,
                            "borderless": True,
                            "no_icon": True,
                            "opt_x0_px": g_hi - 1,
                            "q_x0_px": int(w * 0.075) if is_2023_col else (c_lo - int(4 * w_sc)),
                            "qnum_x0_px": int(w * 0.030) if is_2023_col else max(int(w * 0.065), c_lo - int(55 * w_sc)),
                            "qnum_x1_px": int(w * 0.074) if is_2023_col else (c_lo - int(8 * w_sc)),
                            "mark_ys": None,
                            "mark_x0": c_lo,
                        })
                        found_ni = True
                        break
                if found_ni:
                    break

    cards.sort(key=lambda c: c["o"][0])
    for idx, c in enumerate(cards):
        if idx == 0:
            prev_e = top_floor
        else:
            prev_c = cards[idx - 1]
            p_frame = prev_c.get("frame")
            p_sc = max(0.55, min(1.0, (p_frame[1] - p_frame[0]) / (w * 0.882))) if p_frame else 1.0
            prev_e = prev_c["o"][4] + (int(200 * p_sc * h_sc) if prev_c.get("borderless") else int(210 * h_sc))
            prev_e = min(prev_e, max(top_floor, c["o"][0] - int(20 * h_sc)))
        c["prev_end"] = prev_e
        if c.get("borderless"):
            cands = [wy for wy in wide_ys if prev_e - int(18 * h_sc) <= wy < c["o"][0] - int(8 * h_sc)]
            if cands:
                c["card_top"] = cands[-1]

    # Deduplicate overlapping / bar-chart phantom cards sharing identical card_top (e.g. p.119 Q.40 & p.1144 Q.47)
    if len(cards) > 1:
        def _card_rank(c_obj):
            mx0 = c_obj.get("mark_x0")
            bad_col = 0 if (mx0 is None or mx0 < int(w * 0.125)) else 1
            return (1 if c_obj.get("borderless") else 0, 1 if c_obj.get("no_icon") else 0, bad_col, -c_obj["o"][0])

        deduped = []
        for c in cards:
            merged = False
            for j, kept in enumerate(deduped):
                same_top = abs(c["card_top"] - kept["card_top"]) <= int(32 * h_sc)
                ovl_y = max(c["o"][0], kept["o"][0]) <= min(c["o"][4], kept["o"][4]) - int(10 * h_sc)
                if same_top or ovl_y:
                    if _card_rank(c) < _card_rank(kept):
                        deduped[j] = c
                    merged = True
                    break
            if not merged:
                deduped.append(c)
        cards = deduped

    return cards, wide_ys


def _recognize_punct_opt(mn_img, cleaned_ocr35, sbox_fn, tmp_crop, x0_frac, oy0, oy1, current_txt=""):
    """Recognize lone punctuation mark options (-, ., ,, !, :, ?, ;) when Tesseract drops/confuses small glyphs."""
    w, h = mn_img.size
    px = mn_img.load()
    x_lo, x_hi = int(w * x0_frac), int(w * 0.28)
    y_lo, y_hi = max(0, oy0), min(h, oy1)
    pts = [(x, y) for y in range(y_lo, y_hi) for x in range(x_lo, x_hi) if px[x, y] < 210]
    if not pts:
        return current_txt
    bx0 = min(p[0] for p in pts)
    bx1 = max(p[0] for p in pts)
    by0 = min(p[1] for p in pts)
    by1 = max(p[1] for p in pts)
    bw = bx1 - bx0 + 1
    bh = by1 - by0 + 1
    if bw > 14 or bh > 20:
        return current_txt

    # Split vertical ink rows into disconnected vertical components (e.g. '!' or ':' has 2 parts)
    vcomps = []
    for yy in range(by0, by1 + 1):
        if any(px[xx, yy] < 215 for xx in range(bx0, bx1 + 1)):
            if vcomps and vcomps[-1][1] == yy - 1:
                vcomps[-1][1] = yy
            else:
                vcomps.append([yy, yy])

    if len(vcomps) == 2 and bw <= 6:
        h_top = vcomps[0][1] - vcomps[0][0] + 1
        h_bot = vcomps[1][1] - vcomps[1][0] + 1
        if h_top >= max(5, h_bot * 2) and bh >= 8:
            return "!"

    crop35 = cleaned_ocr35.crop(sbox_fn(max(0, bx0 - 4), max(0, by0 - 4), min(w, bx1 + 4), min(h, by1 + 4)))
    p10 = _ocr_crop_text(crop35, tmp_crop, lang="eng", psm="10").strip()
    if len(vcomps) == 2 and bw <= 6:
        return ";" if p10 == ";" else ":"
    if len(vcomps) == 2 and bw >= 6 and bh <= 12:
        return "="
    if p10 in ("x", "X", "*"):
        return "×"
    if 4 <= bw <= 16 and 4 <= bh <= 14 and len(vcomps) == 1:
        mid_x, mid_y = (bx0 + bx1) // 2, (by0 + by1) // 2
        top_dark = sum(1 for xx in range(bx0, bx1 + 1) if any(px[xx, yy] < 210 for yy in range(by0, min(by1 + 1, by0 + 3))))
        bot_dark = sum(1 for xx in range(bx0, bx1 + 1) if any(px[xx, yy] < 210 for yy in range(max(by0, by1 - 2), by1 + 1)))
        mid_bright = sum(1 for xx in range(bx0, bx1 + 1) if px[xx, mid_y] >= 165)
        if top_dark >= int(bw * 0.65) and bot_dark >= int(bw * 0.65) and mid_bright >= int(bw * 0.65) and px[mid_x, mid_y] >= 165:
            return "="
        v_mid = sum(1 for yy in range(by0, by1 + 1) if any(px[xx, yy] < 205 for xx in range(max(bx0, mid_x - 1), min(bx1 + 1, mid_x + 2))))
        h_mid = sum(1 for xx in range(bx0, bx1 + 1) if any(px[xx, yy] < 205 for yy in range(max(by0, mid_y - 1), min(by1 + 1, mid_y + 2))))
        corner_dark = sum(
            1 for cx, cy in ((bx0, by0), (bx1, by0), (bx0, by1), (bx1, by1))
            if any(px[xx, yy] < 195 for xx in range(max(bx0, cx - 1), min(bx1 + 1, cx + 2)) for yy in range(max(by0, cy - 1), min(by1 + 1, cy + 2)))
        )
        if v_mid >= int(bh * 0.70) and h_mid >= int(bw * 0.70) and corner_dark <= 1:
            return "+"
        if corner_dark >= 3 and px[mid_x, by0] >= 180 and px[bx0, mid_y] >= 180:
            return "×"
    if bw >= bh + 2 and bh <= 4 and bw >= 4:
        return "-"
    if bw <= 4 and bh <= 3:
        return "."
    if bw <= 5 and 3 <= bh <= 7 and p10 not in ("!", "?", ":", ";"):
        return ","
    if p10 in ("?", "!", ":", ";", "-", ",", ".", "=", "+", "×", "÷", "√", "/"):
        return p10
    if bw <= 4 and bh >= 8 and not current_txt:
        return "।"
    return current_txt or p10


def _process_single_page(doc, pno, tmp_dir, upload_images, cloud_folder="ace_exams_v2/pp2025_part2"):
    page = doc[pno - 1]
    pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
    img_rgb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    if _is_dark_cover(img_rgb):
        return {"page": pno, "events": [], "cards": []}
    ocr_zoom = 4.0 if page.rect.width < 700 else 3.5
    pix35 = page.get_pixmap(matrix=fitz.Matrix(ocr_zoom, ocr_zoom), alpha=False)
    img_rgb35 = Image.frombytes("RGB", [pix35.width, pix35.height], pix35.samples)
    return _process_page_images(img_rgb, img_rgb35, pno, tmp_dir, upload_images, cloud_folder=cloud_folder)


def _process_page_images(img_rgb, img_rgb35, pno, tmp_dir, upload_images, cloud_folder="ace_exams_v2/pp2025_part2", bot_frac_override=None, scan_events=True):
    w, h = img_rgb.size
    if _is_dark_cover(img_rgb):
        return {"page": pno, "events": [], "cards": []}

    r0, g0, b0 = img_rgb.split()
    mn_raw = ImageChops.darker(r0, ImageChops.darker(g0, b0))
    top_edge = _has_top_edge_card(mn_raw)
    bot_frac = bot_frac_override if bot_frac_override is not None else (0.965 if top_edge else 0.945)
    top_frac = 0.0 if top_edge else 0.031

    mn_img, cleaned_rgb = _clean_page_images(img_rgb, top_edge=top_edge, bot_frac=bot_frac_override)
    cards, wide_ys = _segment_question_cards(img_rgb, mn_img, top_edge=top_edge, bot_frac_override=bot_frac_override)
    if cards and not top_edge and cards[0]["o"][0] < int(h * 0.115) and cards[0]["card_top"] <= int(h * 0.040):
        top_edge = True
        bot_frac = bot_frac_override if bot_frac_override is not None else 0.965
        top_frac = 0.0
        mn_img, cleaned_rgb = _clean_page_images(img_rgb, top_edge=True, bot_frac=bot_frac_override)
        cards, wide_ys = _segment_question_cards(img_rgb, mn_img, top_edge=True, bot_frac_override=bot_frac_override)

    w35, h35 = img_rgb35.size
    sx, sy = w35 / float(w), h35 / float(h)
    cleaned_ocr35, banner_bw35, boost_bw35, neutral_ocr35 = _clean_ocr_image35(img_rgb35, top_edge=top_edge, bot_frac=bot_frac_override)

    def _sbox(x0, y0, x1, y1):
        ax0 = max(0, min(w35 - 2, int(round(x0 * sx))))
        ay0 = max(0, min(h35 - 2, int(round(y0 * sy))))
        ax1 = max(ax0 + 2, min(w35, int(round(x1 * sx))))
        ay1 = max(ay0 + 2, min(h35, int(round(y1 * sy))))
        return (ax0, ay0, ax1, ay1)

    tmp_crop = os.path.join(tmp_dir, f"crop_{pno}.png")
    events = []
    out_cards = []

    # Check top profile box if page has Exam Date / Exam Shift (always above first card when first card starts low)
    first_card_top = cards[0]["card_top"] if cards else int(h * 0.90)
    if scan_events and first_card_top > int(h * 0.25):
        prof_box = _sbox(int(w * 0.06), int(h * 0.09), int(w * 0.78), min(first_card_top - 4, int(h * 0.66)))
        prof_clean = _strip_table_lines(neutral_ocr35.crop(prof_box))
        prof_txt = _ocr_crop_text(prof_clean, tmp_crop, lang="eng", psm="6")
        m_date = re.search(r"Exam\s*Date\s*[:\-]?\s*([0-9OlI/\-\.]{6,14})", prof_txt, re.I)
        m_shift = re.search(r"(?:^|\n|\|)\s*(?:Exam\s*)?Shift\s*[:\-]?\s*([^\n]+)", prof_txt, re.I)
        if not m_date or not m_shift:
            prof_txt2 = _ocr_crop_text(prof_clean, tmp_crop, lang="eng", psm="4")
            if not m_date:
                m_date = re.search(r"Exam\s*Date\s*[:\-]?\s*([0-9OlI/\-\.]{6,14})", prof_txt2, re.I)
            if not m_shift:
                m_shift = re.search(r"(?:^|\n|\|)\s*(?:Exam\s*)?Shift\s*[:\-]?\s*([^\n]+)", prof_txt2, re.I)
            prof_txt = prof_txt + "\n" + prof_txt2
        ex_date = m_date.group(1).strip() if m_date else ""
        ex_shift = m_shift.group(1).strip() if m_shift else ""
        if not ex_date or not ex_shift:
            # Column 2 direct scan for bare DD/MM/YYYY date and HH:MM AM - HH:MM PM shift window
            col2_clean = _strip_table_lines(neutral_ocr35.crop(_sbox(int(w * 0.244), int(h * 0.18), int(w * 0.78), min(first_card_top - 4, int(h * 0.42)))))
            col2_txt = _ocr_crop_text(col2_clean, tmp_crop, lang="eng", psm="6")
            if not ex_date:
                md2 = re.search(r"\b([0-9]{1,2}\s*[/\-\.]\s*[0-9]{1,2}\s*[/\-\.]\s*20[0-9]{2})\b", col2_txt) or re.search(r"\b([0-9]{1,2}\s*[/\-\.]\s*[0-9]{1,2}\s*[/\-\.]\s*20[0-9]{2})\b", prof_txt)
                if md2:
                    ex_date = md2.group(1).strip()
            if not ex_shift:
                ms2 = re.search(r"([0-9]{1,2}\s*[:\.]?\s*[0-9]{2}\s*(?:AM|PM)\s*[-–—=to ]+\s*[0-9]{1,2}\s*[:\.]?\s*[0-9]{2}\s*(?:AM|PM))", col2_txt + "\n" + prof_txt, re.I)
                if ms2:
                    ex_shift = ms2.group(1).strip()
        if ex_date or ex_shift:
            events.append({
                "type": "shift",
                "page": pno,
                "top": int(h * 0.15),
                "exam_date": ex_date,
                "exam_shift": ex_shift,
            })

    sec_re = re.compile(
        r"(?:Se[ct][a-z]*\s*[:\.\-]?\s*)?((?:General\s+Aware|Quant[ia]tative|Numerical\s+Skil|"
        r"Mental\s+Abil|Logical\s+Reas|English\s+Lang|Punjabi\s+Lang|Digital\s+Lit|"
        r"Qu[ao]l[il]fying\s+Pap)[^\n]*)",
        re.I,
    )

    w_sc, h_sc = w / 1190.0, h / 1684.0
    mn_px = mn_img.load()
    for c_idx, card in enumerate(cards):
        fl, fr = card.get("frame", (0, w))
        is_narrow = (fl > int(w * 0.08)) or (fr < int(w * 0.92))
        sc = (max(0.55, min(1.0, (fr - fl) / (w * 0.882))) if is_narrow else 1.0) * w_sc
        bl_mx0 = card.get("mark_x0")
        card_x1_px = (fr - int(16 * sc)) if is_narrow else int(w * 0.92)
        is_shifted_left = False
        if card.get("no_icon"):
            qnum_x0_px, qnum_x1_px = card["qnum_x0_px"], card["qnum_x1_px"]
            q_x0_px = card["q_x0_px"]
            mask_lo_frac, mask_hi_frac = 0.0, 0.0
            opt_x0_frac = card["opt_x0_px"] / float(w)
            opt_x1_frac = 0.900
            punct_x0_frac = opt_x0_frac
            opt_diag_x0_frac, opt_diag_x1_frac = opt_x0_frac, 0.56
        elif card.get("borderless") and bl_mx0 is not None:
            is_shifted_left = (not is_narrow) and bl_mx0 < int(w * 0.11)
            if is_shifted_left:
                # 2023 compact left column: Q.N at 0.037..0.068, q_text at 0.076+, icon at 0.087..0.110, 1. at 0.110..0.121, wrapped Line 2 at 0.076+
                qnum_x0_px = int(w * 0.030)
                qnum_x1_px = min(bl_mx0 - int(14 * sc), int(w * 0.073))
                q_x0_px = min(bl_mx0 - int(16 * sc), int(w * 0.073))
                mask_lo_frac = max(fl + int(8 * sc), bl_mx0 - int(5 * sc)) / float(w)
                mask_hi_frac = max(0.1248, (bl_mx0 + int(44 * sc)) / float(w))
                opt_x0_frac = max(fl + int(8 * sc), min(int(w * 0.074), bl_mx0 - int(20 * sc))) / float(w)
            else:
                qnum_x0_px = max(fl + int(12 * sc), bl_mx0 - int(58 * sc))
                qnum_x1_px = bl_mx0 - int(17 * sc)
                q_x0_px = bl_mx0 - int(16 * sc)
                mask_lo_frac = max(fl + int(8 * sc), bl_mx0 - int(4 * sc)) / float(w)
                mask_hi_frac = (bl_mx0 + int(40 * sc)) / float(w)
                opt_x0_frac = max(fl + int(10 * sc), bl_mx0 - int(18 * sc)) / float(w)
            opt_x1_frac = ((fr - int(16 * sc)) / float(w)) if is_narrow else 0.900
            punct_x0_frac = mask_hi_frac
            opt_diag_x0_frac = mask_hi_frac
            opt_diag_x1_frac = ((fl + int((fr - fl) * 0.56)) / float(w)) if is_narrow else 0.56
        else:
            qnum_x0_px, qnum_x1_px = int(w * 0.077), int(w * 0.1055)
            q_x0_px = int(w * 0.108)
            mask_lo_frac, mask_hi_frac = 0.118, 0.154
            opt_x0_frac, opt_x1_frac = 0.138, 0.658
            punct_x0_frac = 0.1525
            opt_diag_x0_frac, opt_diag_x1_frac = 0.153, 0.56
        q_x0_frac = q_x0_px / float(w)
        q_run_x1_frac = ((fl + int((fr - fl) * 0.68)) / float(w)) if is_narrow else 0.68
        q_diag_x1_frac = ((fl + int((fr - fl) * 0.64)) / float(w)) if is_narrow else 0.64
        comp_x0_px = q_x0_px if card.get("borderless") else int(w * 0.106)

        card_top = card["card_top"]
        gap_top = card["prev_end"]
        # Scan gap between previous card end (or profile box bottom) and card_top for Section banners!
        scan_banner_top = max(int(h * top_frac), gap_top)
        if c_idx == 0 and first_card_top > int(h * 0.25):
            below_prof = [wy for wy in wide_ys if int(h * 0.26) < wy <= card_top - int(24 * h_sc)]
            if below_prof:
                scan_banner_top = below_prof[-1]
            else:
                scan_banner_top = max(int(h * 0.26), card_top - int(75 * h_sc))

        if scan_events and card_top - scan_banner_top >= int(24 * h_sc):
            bx0_px = (fl + int(12 * w_sc)) if is_narrow else int(w * 0.06)
            bx1_px = (fr - int(12 * w_sc)) if is_narrow else int(w * 0.84)
            banner_crop = banner_bw35.crop(_sbox(bx0_px, scan_banner_top + 2, bx1_px, card_top - 2))
            b_txt = _ocr_crop_text(banner_crop, tmp_crop, lang="eng", psm="6")
            for bln in b_txt.splitlines():
                m_sec = sec_re.search(bln)
                if m_sec:
                    events.append({"type": "section", "page": pno, "top": scan_banner_top, "section": m_sec.group(1).strip()})

        o = card["o"]
        inner = card["inner_divs"]

        # Extract Comprehension passage + SubQuestion separator if present
        passage = ""
        q_y0 = card_top
        if len(inner) >= 2:
            comp_top = inner[0] if inner[0] - card_top < 45 else card_top
            subq_idx = None
            for di, dy in enumerate(inner):
                if 18 <= dy - (inner[di - 1] if di > 0 else card_top) <= 45:
                    probe_crop = cleaned_ocr35.crop(_sbox(int(w * 0.08), (inner[di - 1] if di > 0 else card_top) + 2, int(w * 0.45), dy - 2))
                    probe = _ocr_crop_text(probe_crop, tmp_crop, lang="eng", psm="7")
                    if "SubQuestion" in probe or "Sub" in probe:
                        subq_idx = di
                        break
            if subq_idx is not None and subq_idx > 0:
                comp_crop = neutral_ocr35.crop(_sbox(comp_x0_px, comp_top + 3, card_x1_px, inner[subq_idx - 1] - 3))
                passage, _, p_words = _ocr_crop_tsv_bottom(comp_crop, tmp_crop, lang="pan+eng", psm="6", return_words=True)
                if re.search(r"[\u0A66-\u0A6F॥><\[\]\{\}\|#\$]|[\(\[][^\)]*[\u0A00-\u0A7F][A-Za-z]", passage):
                    passage = _rescue_mixed_pan_eng(comp_crop, p_words, tmp_crop, is_option=False) or passage
                if len(re.findall(r"[\u0A00-\u0A7F]", passage)) >= 12 and re.search(r"[A-Za-z]", passage):
                    passage = _rescue_latin_words_in_pan(comp_crop, p_words, tmp_crop) or passage
                passage = re.sub(r"^Comprehension\s*[:\.]?\s*", "", passage.strip(), flags=re.I).strip()
                q_y0 = inner[subq_idx]
            elif len(inner) >= 1 and inner[0] - card_top > 55:
                comp_crop = neutral_ocr35.crop(_sbox(comp_x0_px, card_top + 3, card_x1_px, inner[0] - 3))
                passage, _, p_words = _ocr_crop_tsv_bottom(comp_crop, tmp_crop, lang="pan+eng", psm="6", return_words=True)
                if re.search(r"[\u0A66-\u0A6F॥><\[\]\{\}\|#\$]|[\(\[][^\)]*[\u0A00-\u0A7F][A-Za-z]", passage):
                    passage = _rescue_mixed_pan_eng(comp_crop, p_words, tmp_crop, is_option=False) or passage
                if len(re.findall(r"[\u0A00-\u0A7F]", passage)) >= 12 and re.search(r"[A-Za-z]", passage):
                    passage = _rescue_latin_words_in_pan(comp_crop, p_words, tmp_crop) or passage
                passage = re.sub(r"^Comprehension\s*[:\.]?\s*", "", passage.strip(), flags=re.I).strip()
                q_y0 = inner[-1] if inner[-1] < o[0] - 25 else inner[0]

        # Question number crop (strictly ASCII [0-9] + Q. prefix parser + digits-only whitelist fallback)
        def _parse_qn(s):
            m_q = re.search(r"[QO0q]\s*[\.,:\-\s]+\s*([0-9]{1,3})\b", s)
            if m_q:
                return m_q.group(1)
            return re.sub(r"[^0-9]", "", s)

        qnum_crop = neutral_ocr35.crop(_sbox(qnum_x0_px, q_y0 + 3, qnum_x1_px, min(o[0] - 2, q_y0 + int(75 * h_sc))))
        qnum_txt = _ocr_crop_text(qnum_crop, tmp_crop, lang="eng", psm="7")
        digits = _parse_qn(qnum_txt)
        if not digits or (digits.isdigit() and int(digits) > 100):
            qnum_txt2 = _ocr_crop_text(qnum_crop, tmp_crop, lang="eng", psm="6")
            d2 = _parse_qn(qnum_txt2)
            if d2 and int(d2) <= 100:
                digits = d2
        if not digits or (digits.isdigit() and int(digits) > 100):
            qnum_txt3 = _ocr_crop_text(_tight_crop(qnum_crop), tmp_crop, lang="eng", psm="8")
            d3 = _parse_qn(qnum_txt3)
            if d3 and int(d3) <= 100:
                digits = d3
        if is_shifted_left and (not digits or (digits.isdigit() and int(digits) > 100)):
            d_only_box = _sbox(int(w * 0.0515), q_y0 + 2, qnum_x1_px, min(o[0] - 2, q_y0 + int(65 * h_sc)))
            d_only = _ocr_crop_text(
                neutral_ocr35.crop(d_only_box),
                tmp_crop,
                lang="eng",
                psm="7",
                extra_args=["-c", "tessedit_char_whitelist=0123456789"],
            )
            d4 = re.sub(r"[^0-9]", "", d_only)
            if d4 and 1 <= int(d4) <= 100:
                digits = d4
        if digits and digits.isdigit() and int(digits) > 100:
            # Last resort strip leading phantom stroke digit ('2'/'3'/'17' from partial 'Q')
            mod100 = digits[-2:]
            digits = mod100 if int(mod100) >= 1 else ""
        q_num = digits or ""

        # Question text vs Diagram separation using vertical dark stroke run (>=55px = diagram)
        q_top_2x = q_y0 + 3
        q_bot_2x = max(q_top_2x + 8, o[0] - 4)
        q_run, diag_y0 = _max_vert_run_y0(mn_img, q_x0_frac, q_top_2x, q_run_x1_frac, q_bot_2x, min_run=int(55 * h_sc), thresh=175)
        q_ocr_bot_2x = q_bot_2x
        if diag_y0 is not None and diag_y0 >= q_top_2x + int(14 * h_sc):
            q_ocr_bot_2x = min(q_bot_2x, max(q_top_2x + int(10 * h_sc), diag_y0 - 4))

        q_box35 = _sbox(q_x0_px, q_top_2x, card_x1_px, q_ocr_bot_2x)
        q_crop = neutral_ocr35.crop(q_box35)
        q_words_img = q_crop
        q_text, max_bot35, q_words = _ocr_crop_tsv_bottom(q_crop, tmp_crop, lang="pan+eng", psm="6", return_words=True)
        if not q_text.strip():
            q_text, max_bot35, q_words = _ocr_crop_tsv_bottom(q_crop, tmp_crop, lang="pan+eng", psm="7", return_words=True)
        if not q_text.strip():
            q_text, max_bot35, q_words = _ocr_crop_tsv_bottom(q_crop, tmp_crop, lang="pan+eng", psm="4", return_words=True)
        if not q_text.strip():
            qt_top = min(q_ocr_bot_2x - 6, q_y0 + 6)
            qt_bot = max(qt_top + 6, q_ocr_bot_2x - 2)
            q_crop_tight = neutral_ocr35.crop(_sbox(q_x0_px, qt_top, card_x1_px, qt_bot))
            q_words_img = q_crop_tight
            q_text, max_bot35, q_words = _ocr_crop_tsv_bottom(q_crop_tight, tmp_crop, lang="pan+eng", psm="7", return_words=True)
            if not q_text.strip():
                q_text, max_bot35, q_words = _ocr_crop_tsv_bottom(q_crop_tight, tmp_crop, lang="eng", psm="7", return_words=True)

        # Rescue empty single-line or sparse questions via tight-crop --psm 13 / --psm 11 / boost / raw35
        if not q_text.strip():
            full_box35 = _sbox(q_x0_px, q_top_2x, card_x1_px, q_bot_2x)
            for cand_im, psm_c in (
                (_tight_crop(neutral_ocr35.crop(q_box35)), "13"),
                (_tight_crop(boost_bw35.crop(q_box35)), "13"),
                (_tight_crop(img_rgb35.crop(q_box35).convert("L")), "13"),
                (neutral_ocr35.crop(full_box35), "11"),
                (boost_bw35.crop(full_box35), "6"),
                (img_rgb35.crop(full_box35).convert("L"), "6"),
            ):
                t_try = _ocr_crop_text(cand_im, tmp_crop, lang="pan+eng", psm=psm_c)
                if t_try.strip():
                    q_text = re.sub(r"\s+", " ", t_try).strip()
                    max_bot35 = 0
                    q_words = []
                    break

        # Rescue dropped Line-1 (e.g. Page 12 Q26) when a >=34px box yields suspiciously short <36 char text
        if diag_y0 is None and (q_ocr_bot_2x - q_top_2x) >= int(34 * h_sc) and len(q_text.strip()) < 36:
            q_raw_im = img_rgb35.crop(q_box35).convert("L")
            q_raw_txt, raw_bot, raw_words = _ocr_crop_tsv_bottom(q_raw_im, tmp_crop, lang="pan+eng", psm="6", return_words=True)
            if len(q_raw_txt.strip()) >= max(len(q_text.strip()) + 15, 38):
                q_text, max_bot35, q_words, q_words_img = q_raw_txt, raw_bot, raw_words, q_raw_im

        # Rescue Gurmukhi-digit / parenthetical / mixed-script tokens BEFORE script branching
        latin = len(re.findall(r"[A-Za-z]", q_text))
        gurmukhi = len(re.findall(r"[\u0A00-\u0A7F]", q_text))
        is_eng_q = gurmukhi <= 1 and latin > 15
        if is_eng_q:
            q_en_try, bot_en_try = _ocr_crop_tsv_bottom(q_crop, tmp_crop, lang="eng", psm="6")
            if not q_en_try.strip():
                q_en_try, bot_en_try = _ocr_crop_tsv_bottom(q_crop, tmp_crop, lang="eng", psm="7")
            if q_en_try.strip():
                q_text, max_bot35 = q_en_try, bot_en_try
        else:
            if q_words and re.search(r"[\u0A66-\u0A6F॥><\[\]\{\}\|#\$]|[\(\[][^\)]*[\u0A00-\u0A7F][A-Za-z0-9]", q_text):
                q_text = _rescue_mixed_pan_eng(q_words_img, q_words, tmp_crop, is_option=False) or q_text
                latin = len(re.findall(r"[A-Za-z]", q_text))
                gurmukhi = len(re.findall(r"[\u0A00-\u0A7F]", q_text))
            if gurmukhi >= 3 and latin > 0 and q_words:
                q_text = _rescue_latin_words_in_pan(q_words_img, q_words, tmp_crop) or q_text
                if not re.search(r"[\(\[][A-Za-z]{4,}", q_text) and re.search(r"(?<![A-Za-z])(?:[a-z]{1,4}|[A-Z]{2,4})(?![A-Za-z])", q_text):
                    pan_q, pan_bot = _ocr_crop_tsv_bottom(q_words_img, tmp_crop, lang="pan", psm="6")
                    if len(re.findall(r"[\u0A00-\u0A7F]", pan_q)) > len(re.findall(r"[\u0A00-\u0A7F]", q_text)) + 1:
                        q_text, max_bot35 = pan_q, pan_bot
            elif gurmukhi <= 2 and latin <= 15:
                pan_q, pan_bot = _ocr_crop_tsv_bottom(q_words_img, tmp_crop, lang="pan", psm="6")
                if len(re.findall(r"[\u0A00-\u0A7F]", pan_q)) >= max(4, gurmukhi + 3):
                    q_text, max_bot35 = pan_q, pan_bot

        # Split Comprehension + SubQuestion No blocks when inner horizontal borders are absent or garbled
        is_tall_comp = (o[0] - q_top_2x) >= int(220 * h_sc)
        if not passage and (re.search(r"Sub\s*Question", q_text, re.I) or re.search(r"^\s*Comprehension\s*[:\.]", q_text, re.I)):
            m_sq = re.search(r"(.*?)\bSub\s*Question\s*(?:No\.?)?\s*[:\-]?\s*([0-9]+)?\b[^\n]*[\s\.:]*(.*)", q_text, re.S | re.I)
            if m_sq:
                raw_p, raw_qn, raw_q = m_sq.group(1), m_sq.group(2), m_sq.group(3)
                passage = re.sub(r"^Comprehension\s*[:\.]?\s*", "", raw_p or "", flags=re.I).strip()
                if (not q_num or int(q_num) > 100) and raw_qn and int(raw_qn) <= 100:
                    q_num = raw_qn.strip()
                q_text = re.sub(r"^\s*Q\.\s*[0-9]+\s*[\.:\-]?\s*", "", raw_q or "", flags=re.I).strip()

        def _clean_subq_txt(raw_s):
            lines = [ln.strip() for ln in raw_s.splitlines() if ln.strip()]
            kept = []
            for ln in lines:
                if re.match(r"^(?:[^\w\u0A00-\u0A7F]|\d)*Sub\s*Question\b", ln, re.I):
                    continue
                if re.match(r"^[^\u0A05-\u0A5CA-Za-z]*50{2,}", ln):
                    continue
                ln = re.sub(r"^[^\n]*?\bSub\s*Question\s*(?:No\.?)?\s*[:\-]?\s*[0-9]*\b[^\n]*", "", ln, flags=re.I).strip()
                ln = re.sub(r"^\s*Q\.\s*[0-9]+\s*[\.:\-]?\s*", "", ln, flags=re.I).strip()
                if ln:
                    kept.append(ln)
            return " ".join(kept).strip()

        is_garbled_subq = bool(re.search(r"^\s*50{2,}|\bSub\s*Question", q_text, re.I)) and len(re.findall(r"[\u0A05-\u0A5C]", q_text)) < 3 and len(re.findall(r"[A-Za-z]{4,}", q_text)) < 2
        if (passage or is_tall_comp) and (not q_text.strip() or is_garbled_subq):
            # Isolate final question line(s) directly above o[0], keeping thin ~13px SubQuestion header separate
            gap_thr = max(4, int(5 * h_sc))
            sp_q = []
            for yy in range(max(q_top_2x, o[0] - int(180 * h_sc)), o[0] - 2):
                if any(mn_px[xx, yy] < 185 for xx in range(q_x0_px, card_x1_px)):
                    if sp_q and yy - sp_q[-1][1] <= gap_thr:
                        sp_q[-1][1] = yy
                    else:
                        sp_q.append([yy, yy])

            cand_boxes = []
            if sp_q:
                ly0, ly1 = sp_q[-1]
                for idx_s in range(len(sp_q) - 2, -1, -1):
                    py0, py1 = sp_q[idx_s]
                    if ly0 - py1 <= int(14 * h_sc) and (py1 - py0) >= int(18 * h_sc):
                        ly0 = py0
                    else:
                        break
                cand_boxes.append(_sbox(q_x0_px, max(q_top_2x, ly0 - 6), card_x1_px, min(o[0] - 2, ly1 + 6)))
            cand_boxes.append(_sbox(q_x0_px, max(q_top_2x, o[0] - int(110 * h_sc)), card_x1_px, o[0] - 2))

            recovered = ""
            raw_gray35 = img_rgb35.convert("L")
            for c_box in cand_boxes:
                c_neut = neutral_ocr35.crop(c_box)
                c_boost = boost_bw35.crop(c_box)
                c_raw = raw_gray35.crop(c_box)
                for im_try, lang_try, psm_try in (
                    (c_neut, "pan+eng", "6"),
                    (c_neut, "pan+eng", "7"),
                    (c_neut, "pan", "7"),
                    (_tight_crop(c_neut), "pan+eng", "13"),
                    (_tight_crop(c_boost), "pan+eng", "13"),
                    (_tight_crop(c_boost), "pan", "13"),
                    (c_raw, "pan+eng", "6"),
                ):
                    raw_try = _ocr_crop_text(im_try, tmp_crop, lang=lang_try, psm=psm_try)
                    cleaned_try = _clean_subq_txt(raw_try)
                    if cleaned_try and not (re.search(r"^\s*50{2,}", cleaned_try) and len(re.findall(r"[\u0A05-\u0A5C]", cleaned_try)) < 3):
                        recovered = cleaned_try
                        break
                if recovered:
                    break
            if recovered:
                if is_tall_comp and not passage and q_text.strip() and not is_garbled_subq:
                    passage = re.sub(r"^Comprehension\s*[:\.]?\s*", "", q_text, flags=re.I).strip()
                q_text = recovered

        # Re-read is_eng_q after repairs
        latin = len(re.findall(r"[A-Za-z]", q_text))
        gurmukhi = len(re.findall(r"[\u0A00-\u0A7F]", q_text))
        is_eng_q = gurmukhi <= 1 and latin > 15

        text_bot_rel = max_bot35 / sy
        abs_text_bot = q_top_2x + text_bot_rel
        q_img_url = ""
        diag_y_lo = None
        if diag_y0 is not None and (diag_y0 >= q_top_2x + int(14 * h_sc) or q_run >= int(62 * h_sc)):
            diag_y_lo = max(q_top_2x, diag_y0 - 6)
        elif max_bot35 > 0 and (o[0] - abs_text_bot >= int(46 * h_sc)):
            diag_y_lo = abs_text_bot + 5

        if diag_y_lo is not None and o[0] - diag_y_lo >= int(36 * h_sc):
            q_diag_box = _tight_ink_box(mn_img, diag_y_lo, o[0] - 4, q_x0_frac, q_diag_x1_frac, min_w=int(36 * w_sc), min_h=int(36 * h_sc))
            if q_diag_box and upload_images and cloud_ready():
                q_img_url = upload_bytes(
                    _crop_png_bytes(cleaned_rgb, q_diag_box),
                    filename=f"p{pno}_c{c_idx+1}_q.png",
                    folder=cloud_folder,
                )
            if not q_text.strip() and (q_img_url or q_diag_box):
                full_q_txt = _ocr_crop_text(neutral_ocr35.crop(_sbox(q_x0_px, q_top_2x, card_x1_px, q_bot_2x)), tmp_crop, lang="pan+eng", psm="6")
                full_q_txt = re.sub(r"\s+", " ", full_q_txt).strip()
                q_text = full_q_txt if len(re.findall(r"[\u0A00-\u0A7FA-Za-z]", full_q_txt)) >= 6 else "ਹੱਲ ਕਰੋ / Evaluate the expression given in the image."

        # Extract 4 Options individually with Figure detector + Question-ID wall guard + mixed-script rescue
        is_punct_q = any(tok in q_text for tok in ("ਡੰਡੀ", "ਵਿਸ਼ਰਾਮ", "ਵਿਰਾਮ", "ਵਿਸਮਿਕ", "ਚਿੰਨ੍ਹ"))
        is_eng_opt_q = is_eng_q or bool(re.search(r"ਅੰਗਰੇ[ਜ਼ਜ]ੀ\s+ਅਨੁਵਾਦ|English\s+translation|Synonym|Antonym|correctly\s+spelt", q_text, re.I))
        opt_lang = "eng" if is_eng_opt_q else "pan+eng"
        opts = []
        opt_urls = ["", "", "", ""]
        for k in range(4):
            oy0, oy1 = o[k] + 3, o[k + 1] - 3
            row_h = max(4, oy1 - oy0)
            min_optr = int(32 * h_sc)
            opt_run, _ = _max_vert_run_y0(mn_img, opt_diag_x0_frac, oy0, opt_diag_x1_frac, oy1, min_run=min_optr, thresh=175)
            if opt_run >= min_optr:
                o_box = _tight_ink_box(mn_img, oy0, oy1, opt_diag_x0_frac, opt_diag_x1_frac, min_w=int(26 * w_sc), min_h=int(26 * h_sc))
                if o_box:
                    if upload_images and cloud_ready():
                        opt_urls[k] = upload_bytes(
                            _crop_png_bytes(cleaned_rgb, o_box),
                            filename=f"p{pno}_c{c_idx+1}_opt{k+1}.png",
                            folder=cloud_folder,
                        )
                    opts.append(f"Figure {k + 1}")
                    continue

            opt_x0 = opt_x0_frac
            opt_x1 = opt_x1_frac
            # Clamp right bound left of Question ID metadata box if its vertical border wall overlaps [oy0..oy1]
            if opt_x1 > 0.56 and not is_narrow:
                v_req_o = max(8, int(row_h * 0.45))
                for vx in range(int(w * 0.525), int(w * 0.585)):
                    if sum(1 for yy in range(oy0, oy1) if mn_px[vx, yy] < 195) >= v_req_o:
                        opt_x1 = min(opt_x1, (vx - 4) / float(w))
                        break
            o_box35 = _sbox(int(w * opt_x0), oy0, int(w * opt_x1), oy1)

            def _mask_mark(im_crop):
                if not card.get("borderless") or not card.get("mark_ys"):
                    return im_crop
                if opt_x0 >= mask_hi_frac - 1e-4:
                    return im_crop
                iy0, iy1 = card["mark_ys"][k]
                bx0, by0 = o_box35[0], o_box35[1]
                mask_lo = mask_lo_frac
                mask_hi = mask_hi_frac
                mx0 = max(0, int(round(w * mask_lo * sx)) - bx0)
                mx1 = min(im_crop.size[0], int(round(w * mask_hi * sx)) - bx0)
                my0 = max(0, int(round((iy0 - int(3 * h_sc)) * sy)) - by0)
                my1 = min(im_crop.size[1], int(round((iy1 + int(2 * h_sc)) * sy)) - by0)
                if mx1 > mx0 and my1 > my0:
                    out_im = im_crop.copy()
                    ImageDraw.Draw(out_im).rectangle((mx0, my0, mx1, my1), fill=255)
                    return out_im
                return im_crop

            def _strip_opt(raw_s):
                s1 = re.sub(r"^(?:[^\w\u0A00-\u0A7F]|[XxKk¢£«_])*\s*[1-4][\.\-\),]+\s*", "", raw_s).strip()
                s1 = re.sub(r"^(?:[^\w\u0A00-\u0A7F]|[XxKk¢£«_])+\s*[1-4]\s+(?=[\u0A00-\u0A7FA-Za-z])", "", s1).strip()
                if not is_punct_q and not re.match(r"^\.\d", s1) and len(s1) >= 4:
                    s1 = re.sub(r"^[.,\-`]+\s+", "", s1).strip()
                s1 = re.sub(r"\s*Note\s*:\s*For this question.*$", "", s1, flags=re.I | re.S).strip()
                if len(re.sub(r"[_\s]+", "", s1)) >= 1:
                    s1 = re.sub(r"^_+\s*", "", s1)
                return re.sub(r"\s+", " ", s1).strip()

            o_crop = _mask_mark(cleaned_ocr35.crop(o_box35))
            if opt_x1 > 0.55 and not is_narrow:
                o_crop = _strip_opt_qid_artifacts(o_crop)
            psm_mode = "7" if row_h <= int(48 * h_sc) else "6"
            alt_psm = "6" if psm_mode == "7" else "7"
            o_txt, _, o_words = _ocr_crop_tsv_bottom(o_crop, tmp_crop, lang=opt_lang, psm=psm_mode, return_words=True)
            if not o_txt.strip():
                o_txt, _, o_words = _ocr_crop_tsv_bottom(o_crop, tmp_crop, lang=opt_lang, psm=alt_psm, return_words=True)
            if opt_lang != "eng" and len(re.findall(r"[A-Za-z]", o_txt)) > max(8, len(re.findall(r"[\u0A00-\u0A7F]", o_txt)) * 2):
                o_txt_en, _, o_ws_en = _ocr_crop_tsv_bottom(o_crop, tmp_crop, lang="eng", psm=psm_mode, return_words=True)
                if o_txt_en.strip():
                    o_txt, o_words = o_txt_en, o_ws_en
            elif opt_lang != "eng" and o_words:
                rescued_o = _rescue_mixed_pan_eng(o_crop, o_words, tmp_crop, is_option=True)
                if rescued_o:
                    o_txt = rescued_o

            o_txt_clean = _strip_opt(o_txt)

            # Retry pale red/green or short numeric/wrapped option text using boost_bw35 and tight-crop PSM fallbacks
            if not re.search(r"[\u0A00-\u0A7F0-9A-Za-z?!,;:\-\u0964]", o_txt_clean):
                b_raw_crop = _mask_mark(boost_bw35.crop(o_box35))
                if opt_x1 > 0.55 and not is_narrow:
                    b_raw_crop = _strip_opt_qid_artifacts(b_raw_crop)
                b_tight = _tight_crop(b_raw_crop)
                o_tight = _tight_crop(o_crop)
                retry_specs = [
                    (b_raw_crop, opt_lang, psm_mode),
                    (b_tight, opt_lang, "13"),
                    (o_tight, opt_lang, "13"),
                    (b_tight, opt_lang, "7"),
                    (b_tight, opt_lang, "8"),
                ]
                if opt_lang != "eng":
                    retry_specs.extend([(b_tight, "pan", "7"), (b_tight, "pan", "8")])
                retry_specs.extend([(b_tight, "eng", "8"), (b_tight, "eng", "10")])
                for crop_try, lang_try, psm_try in retry_specs:
                    cand_txt = _ocr_crop_text(crop_try, tmp_crop, lang=lang_try, psm=psm_try)
                    if not cand_txt.strip():
                        continue
                    if opt_lang != "eng" and lang_try != "eng" and len(re.findall(r"[A-Za-z]", cand_txt)) > max(8, len(re.findall(r"[\u0A00-\u0A7F]", cand_txt)) * 2):
                        cand_txt = _ocr_crop_text(crop_try, tmp_crop, lang="eng", psm="13")
                    c_clean = _strip_opt(cand_txt)
                    if re.search(r"[\u0A00-\u0A7F0-9A-Za-z?!,;:\-\u0964]", c_clean):
                        o_txt_clean = c_clean
                        break

            # Rescue mixed/garbled Gurmukhi options (e.g. 'faa', 'WE', 'wf', 'Sac', or '5' for 'ੲ') via pure pan --psm 13
            _lat_toks = [t for t in re.findall(r"[A-Za-z]+", o_txt_clean) if t.lower() not in _KEEP_EN_TOKENS]
            _is_real_eng_phrase = len([t for t in _lat_toks if len(t) >= 4]) >= 2 and not re.search(r"[\u0A00-\u0A7F]", o_txt_clean)
            _is_fake_lat_opt = bool(_lat_toks) and not _is_real_eng_phrase and any(1 <= len(t) <= 6 for t in _lat_toks)
            _is_fake_digit_opt = (
                o_txt_clean in ("5", "3", "2", "1")
                and not re.search(r"[0-9]", q_text)
                and any(tok in q_text for tok in ("ਸਵਰ", "ਅੱਖਰ", "ਮੁਹਾਰਨੀ", "ਅਖਾਣ", "ਲਗ", "ਮਾਤਰਾ"))
            )
            if not is_eng_q and opt_lang != "eng" and (_is_fake_lat_opt or _is_fake_digit_opt) and "(" not in o_txt_clean:
                p13_crop = _mask_mark(boost_bw35.crop(o_box35))
                if opt_x1 > 0.55 and not is_narrow:
                    p13_crop = _strip_opt_qid_artifacts(p13_crop)
                p13_txt = _ocr_crop_text(_tight_crop(p13_crop), tmp_crop, lang="pan", psm="13")
                p13_clean = _strip_opt(p13_txt)
                if (
                    re.search(r"[\u0A00-\u0A7F]", p13_clean)
                    and not re.search(r"[A-Za-z]", p13_clean)
                    and (
                        not re.search(r"[\u0A00-\u0A7F]", o_txt_clean)
                        or len(re.findall(r"[\u0A00-\u0A7F]", p13_clean)) >= len(re.findall(r"[\u0A00-\u0A7F]", o_txt_clean))
                    )
                ):
                    o_txt_clean = p13_clean

            o_txt = o_txt_clean
            punct_x0 = punct_x0_frac
            # If option number k+1 leaked without dot (e.g. '1:', '3 ?', '1 ਸਾਈਕਲ', '4_ਨਾਕਾਫ਼ੀ'), re-OCR past label column; never wipe valid literal str(k+1)
            if re.match(rf"^{k+1}(?:\s+|_|$|[:\?!\-;,\.](?!\d))", o_txt):
                nn_box = _sbox(int(w * punct_x0), oy0, int(w * opt_x1), oy1)
                nn_crop = cleaned_ocr35.crop(nn_box)
                nn_txt = _ocr_crop_text(nn_crop, tmp_crop, lang=opt_lang, psm=psm_mode)
                if not nn_txt.strip():
                    nn_txt = _ocr_crop_text(_tight_crop(nn_crop), tmp_crop, lang="eng", psm="10")
                if not nn_txt.strip():
                    nn_txt = _ocr_crop_text(_tight_crop(boost_bw35.crop(nn_box)), tmp_crop, lang="eng", psm="10")
                if nn_txt.strip():
                    o_txt = re.sub(r"\s+", " ", nn_txt).strip()
                elif len(o_txt) <= 3 and o_txt.strip() != str(k + 1):
                    o_txt = ""

            if not o_txt or (is_punct_q and (o_txt in ("1", "l", "|", "।") or len(o_txt) <= 2)):
                o_txt = _recognize_punct_opt(mn_img, cleaned_ocr35, _sbox, tmp_crop, punct_x0, oy0, oy1, current_txt=o_txt)

            is_fig_q = any(tok in q_text.lower() for tok in ("ਚਿੱਤਰ", "figure", "placeholder", "icon", "image", "diagram"))
            alnum_only = re.sub(r"[\W_]+", "", o_txt)
            # Detect small UI icons on explicit figure questions (e.g. p.1433) or empty/symbol noise options
            if (is_fig_q and len(o_txt) <= 10) or (not alnum_only and not re.search(r"[\u0964?!,;:\-\.]", o_txt)):
                o_box = _tight_ink_box(mn_img, oy0, oy1, opt_diag_x0_frac, opt_diag_x1_frac, min_w=16, min_h=16)
                if o_box:
                    if upload_images and cloud_ready():
                        opt_urls[k] = upload_bytes(
                            _crop_png_bytes(cleaned_rgb, o_box),
                            filename=f"p{pno}_c{c_idx+1}_opt{k+1}.png",
                            folder=cloud_folder,
                        )
                    o_txt = f"Figure {k + 1}"
            opts.append(o_txt)

        final_opt_urls = opt_urls if any(opt_urls) else []
        out_cards.append({
            "page": pno,
            "top": card_top,
            "q_num": q_num,
            "q_text": re.sub(r"^\s*_+\s*", "", re.sub(r"\s+", " ", q_text).strip()),
            "passage": re.sub(r"\s+", " ", passage).strip(),
            "options": opts,
            "correct_idx": card["correct_idx"],
            "imageUrl": q_img_url,
            "optionImages": final_opt_urls,
        })

    # Scan trailing area below last card for next Section banner (e.g. Mental Ability banner at bottom of page!)
    tail_top = (cards[-1]["o"][4] + int((200 if cards[-1].get("borderless") else 205) * h_sc)) if cards else int(h * top_frac)
    tail_bot = int(h * bot_frac)
    if scan_events and tail_bot - tail_top >= int(24 * h_sc):
        tail_crop = banner_bw35.crop(_sbox(int(w * 0.06), tail_top, int(w * 0.84), tail_bot))
        t_txt = _ocr_crop_text(tail_crop, tmp_crop, lang="eng", psm="6")
        for bln in t_txt.splitlines():
            m_sec = sec_re.search(bln)
            if m_sec:
                events.append({"type": "section", "page": pno, "top": tail_top, "section": m_sec.group(1).strip()})

    try:
        if os.path.exists(tmp_crop):
            os.remove(tmp_crop)
    except Exception:
        pass
    return {"page": pno, "events": events, "cards": out_cards}


def _wipe_centered_red_footer(im, y_start):
    """Remove centered red 'Join Telegram' footer text near page seam without disturbing black option text."""
    w_i, h_i = im.size
    px = im.load()
    x0, x1 = int(w_i * 0.32), int(w_i * 0.68)
    for y in range(max(0, y_start), h_i):
        for x in range(x0, x1):
            r, g, b = px[x, y]
            if r > 135 and g < 110 and b < 110 and (r - max(g, b)) > 55:
                px[x, y] = (255, 255, 255)


def _try_process_split_pair(doc, pno, tmp_dir, upload_images, cloud_folder="ace_exams_v2/pp2025_part2"):
    """Stitch consecutive pages when a single question card's 4 options split across the page break."""
    if pno < 1 or pno >= len(doc):
        return None
    page_a, page_b = doc[pno - 1], doc[pno]

    def _render_rgb(pg, zoom):
        pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    img_a = _render_rgb(page_a, 2.0)
    img_b = _render_rgb(page_b, 2.0)
    if _is_dark_cover(img_a) or _is_dark_cover(img_b):
        return None
    if img_b.size[0] != img_a.size[0]:
        img_b = img_b.resize((img_a.size[0], int(round(img_b.size[1] * img_a.size[0] / img_b.size[0]))), Image.BICUBIC)

    bot_blobs = _detect_mark_blobs(img_a, x0_frac=0.055, x1_frac=0.148, y0_frac=0.72, y1_frac=0.985)
    top_blobs = _detect_mark_blobs(img_b, x0_frac=0.055, x1_frac=0.148, y0_frac=0.004, y1_frac=0.25)
    if not (1 <= len(bot_blobs) <= 3 and 1 <= len(top_blobs) <= 3 and len(bot_blobs) + len(top_blobs) >= 4):
        return None
    if sum(1 for m in bot_blobs + top_blobs if m[3] == "G") < 1:
        return None

    _, h_b = img_b.size
    mn_b, _ = _clean_page_images(img_b, top_edge=True, bot_frac=0.45)
    wy_b = _detect_h_lines(mn_b, 0.12, 0.92, min_ratio=0.80, thresh=235, y0_frac=0.02, y1_frac=0.45)
    min_cut_b = top_blobs[-1][1] + int(12 * h_b / 1684.0)
    next_wy = next((wy for wy in wy_b if wy >= min_cut_b), None)
    cut_a_frac = 0.991
    cut_b_frac = min(0.32, (next_wy + 8) / float(h_b)) if next_wy else 0.28
    cut_b_frac = max(cut_b_frac, (top_blobs[-1][1] + int(32 * h_b / 1684.0)) / float(h_b))

    def _stitch(im_a, im_b):
        if im_b.size[0] != im_a.size[0]:
            im_b = im_b.resize((im_a.size[0], int(round(im_b.size[1] * im_a.size[0] / im_b.size[0]))), Image.BICUBIC)
        w_i, h_ia = im_a.size
        _, h_ib = im_b.size
        ca = int(round(h_ia * cut_a_frac))
        cb = min(h_ib, int(round(h_ib * cut_b_frac)))
        top_part = im_a.crop((0, 0, w_i, ca))
        _wipe_centered_red_footer(top_part, int(round(h_ia * 0.980)))
        canvas = Image.new("RGB", (w_i, ca + cb), (255, 255, 255))
        canvas.paste(top_part, (0, 0))
        canvas.paste(im_b.crop((0, 0, w_i, cb)), (0, ca))
        return canvas

    stitched = _stitch(img_a, img_b)
    ocr_zoom = 4.0 if page_a.rect.width < 700 else 3.5
    stitched35 = _stitch(_render_rgb(page_a, ocr_zoom), _render_rgb(page_b, ocr_zoom))

    return _process_page_images(
        stitched,
        stitched35,
        pno,
        tmp_dir,
        upload_images,
        cloud_folder=cloud_folder,
        bot_frac_override=0.996,
        scan_events=False,
    )


def _worker_page_range(args_tuple):
    pdf_path, page_nums, tmp_dir, upload_images, cloud_folder = args_tuple
    doc = fitz.open(pdf_path)
    results = []
    for pno in page_nums:
        res = _process_single_page(doc, pno, tmp_dir, upload_images, cloud_folder=cloud_folder)
        if not res["cards"]:
            split_res = _try_process_split_pair(doc, pno, tmp_dir, upload_images, cloud_folder=cloud_folder)
            if split_res and split_res.get("cards"):
                res["cards"] = split_res["cards"]
        results.append(res)
        if pno % 20 == 0:
            print(f"[Worker] Page {pno}: cards={len(res['cards'])}, events={len(res['events'])}", flush=True)
    doc.close()
    return results


def main():
    ap = argparse.ArgumentParser(description="Geometric TCS Punjab Police 2025 Extractor")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--start-page", type=int, default=1)
    ap.add_argument("--end-page", type=int, default=0)
    ap.add_argument("--pages-list", default="")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--upload-images", action="store_true")
    ap.add_argument("--cloud-folder", default="ace_exams_v2/pp2025_part2")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    doc = fitz.open(args.pdf)
    total = len(doc)
    doc.close()

    if args.pages_list.strip():
        all_pages = sorted(set(int(x.strip()) for x in args.pages_list.split(",") if x.strip().isdigit() and 1 <= int(x.strip()) <= total))
        start_p = all_pages[0] if all_pages else 1
        end_p = all_pages[-1] if all_pages else total
    else:
        start_p = max(1, args.start_page)
        end_p = min(total, args.end_page) if args.end_page > 0 else total
        all_pages = list(range(start_p, end_p + 1))

    tmp_dir = tempfile.mkdtemp(prefix="pp2025_geo_")
    n_workers = max(1, min(args.workers, len(all_pages)))
    buckets = [all_pages[i::n_workers] for i in range(n_workers)]
    tasks = [(args.pdf, b, tmp_dir, args.upload_images, args.cloud_folder) for b in buckets if b]

    all_page_objs = []
    if len(tasks) == 1:
        all_page_objs = _worker_page_range(tasks[0])
    else:
        with ProcessPoolExecutor(max_workers=n_workers) as pool:
            for res_list in pool.map(_worker_page_range, tasks):
                all_page_objs.extend(res_list)

    all_page_objs.sort(key=lambda x: x["page"])
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"start_page": start_p, "end_page": end_p, "pages": all_page_objs}, f, ensure_ascii=False, indent=2)
    print(f"✅ Saved {len(all_page_objs)} pages ({start_p}..{end_p}) to {args.out}")


if __name__ == "__main__":
    main()
