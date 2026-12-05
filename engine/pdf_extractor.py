#!/usr/bin/env python3
"""
Universal PDF Page Extractor supporting:
1. Digital text PDFs (single-column & 2-column layout-aware via PyMuPDF, pdftotext, or zlib stream lexer)
2. Scanned image PDFs & TCS response sheets (PyMuPDF/pdftoppm render + Green-Tick Answer Detection + Red-Watermark removal + Tesseract TSV OCR)
3. Hybrid PDFs (auto-OCR fallback per page when a page has 0 selectable text)
"""

import csv
import io
import os
import re
import shutil
import subprocess
from PIL import Image

from paths import get_tmp_dir, ensure_dir
from pdf_stream_lexer import extract_text_from_pdf_stream

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None


SKIP_WATERMARKS = (
    "NARINDER", "BRIGHT ACADEMY", "Sector 15", "Chandig", "Bhawan",
    "Question ID", "Option 1 ID", "Option 2 ID", "Option 3 ID", "Option 4 ID",
    "Chosen Option", "Status :", "Marked For Review",
)


def find_green_ticks(img_rgb):
    """Detect green checkmarks / green-filled answer icons on left 35% of RGB image."""
    w, h = img_rgb.size
    pix = img_rgb.load()
    green_pts = []
    scan_w = int(w * 0.35)
    step = 2 if w < 2200 else 3
    for y in range(0, h, step):
        for x in range(0, scan_w, step):
            r, g, b = pix[x, y]
            if g > 110 and r < 85 and b < 85 and (g - max(r, b)) > 35:
                green_pts.append((x, y))

    clusters = []
    curr = []
    y_gap = max(60, int(h * 0.04))
    for pt in green_pts:
        if not curr or abs(pt[1] - curr[-1][1]) < y_gap:
            curr.append(pt)
        else:
            if len(curr) >= 10:
                clusters.append(curr)
            curr = [pt]
    if len(curr) >= 10:
        clusters.append(curr)

    return [sum(p[1] for p in c) / len(c) for c in clusters]


def _run_tesseract_tsv(img_path, lang):
    res = subprocess.run(
        ["tesseract", img_path, "stdout", "-l", lang, "--psm", "6", "tsv"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 and "+" in lang:
        # Fallback to eng if requested traineddata missing
        res = subprocess.run(
            ["tesseract", img_path, "stdout", "-l", "eng", "--psm", "6", "tsv"],
            capture_output=True,
            text=True,
        )
    reader = csv.DictReader(io.StringIO(res.stdout), delimiter="\t")
    return [row for row in reader if row.get("text") and row.get("text").strip()]


def _group_tsv_words(words, img_w, is_tcs_sheet=False):
    lines_dict = {}
    for row in words:
        k = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
        left = int(row["left"])
        top = int(row["top"])
        txt = row["text"].strip()
        if k not in lines_dict:
            lines_dict[k] = {"top": top, "words": []}
        lines_dict[k]["words"].append((left, txt))

    lines = []
    for k in sorted(lines_dict.keys(), key=lambda key: lines_dict[key]["top"]):
        top = lines_dict[k]["top"]
        w_list = sorted(lines_dict[k]["words"], key=lambda w: w[0])
        full_line = " ".join(w[1] for w in w_list).strip()
        if is_tcs_sheet:
            left_line = " ".join(w[1] for w in w_list if w[0] < img_w * 0.74).strip()
        else:
            left_line = full_line
        if full_line:
            lines.append({"top": top, "text": full_line, "left_text": left_line or full_line})
    return lines


def _extract_digital_blocks_fitz(page):
    """Extract text lines cleanly, separating 2-column layouts when detected."""
    rect = page.rect
    page_w = rect.width or 600.0
    blocks = page.get_text("blocks")
    text_blocks = [b for b in blocks if len(b) >= 5 and b[6] == 0 and str(b[4]).strip()]
    if not text_blocks:
        return []

    mid = page_w * 0.50
    left_blocks = [b for b in text_blocks if b[2] <= mid + page_w * 0.04]
    right_blocks = [b for b in text_blocks if b[0] >= mid - page_w * 0.04]
    # True 2-column only if both columns carry meaningful content and don't span full width
    wide_blocks = [b for b in text_blocks if (b[2] - b[0]) > page_w * 0.60 and b[1] > rect.height * 0.08 and b[3] < rect.height * 0.92]
    is_two_col = len(left_blocks) >= 3 and len(right_blocks) >= 3 and len(wide_blocks) <= 2

    if is_two_col:
        # Keep top header blocks (spanning top 10%) first, then left col, then right col
        header = sorted([b for b in text_blocks if b not in left_blocks and b not in right_blocks and b[1] < rect.height * 0.15], key=lambda b: (b[1], b[0]))
        left_sorted = sorted([b for b in left_blocks if b not in header], key=lambda b: (b[1], b[0]))
        right_sorted = sorted([b for b in right_blocks if b not in header], key=lambda b: (b[1], b[0]))
        footer = sorted([b for b in text_blocks if b not in header and b not in left_sorted and b not in right_sorted], key=lambda b: (b[1], b[0]))
        ordered = header + left_sorted + right_sorted + footer
    else:
        ordered = sorted(text_blocks, key=lambda b: (round(b[1], 1), b[0]))

    lines = []
    for b in ordered:
        y_top = b[1]
        for raw_ln in str(b[4]).splitlines():
            ln = re.sub(r"[ \t]+", " ", raw_ln).strip()
            if ln:
                lines.append({"top": y_top, "text": ln, "left_text": ln})
                y_top += 12
    return lines


def _render_page_image(doc_fitz, page_idx, pdf_path, dpi=220):
    """Render a PDF page to PIL RGB image using PyMuPDF or pdftoppm fallback."""
    if doc_fitz is not None:
        page = doc_fitz[page_idx]
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        return Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    if shutil.which("pdftoppm"):
        tmp_dir = ensure_dir(os.path.join(get_tmp_dir(), "pdf_render_tmp"))
        prefix = os.path.join(tmp_dir, f"pg_{os.getpid()}_{page_idx + 1}")
        subprocess.run(
            ["pdftoppm", "-png", "-r", str(dpi), "-f", str(page_idx + 1), "-l", str(page_idx + 1), pdf_path, prefix],
            capture_output=True,
            check=False,
        )
        for fname in sorted(os.listdir(tmp_dir)):
            if fname.startswith(os.path.basename(prefix)) and fname.endswith(".png"):
                fpath = os.path.join(tmp_dir, fname)
                img = Image.open(fpath).convert("RGB")
                os.remove(fpath)
                return img
    return None


def _ocr_pil_image(img_rgb, ocr_lang="auto", tmp_dir=None, page_num=1):
    """Run green-tick detection, watermark cleanup, and Tesseract OCR on a page image."""
    orig_w, orig_h = img_rgb.size
    tick_ys_orig = find_green_ticks(img_rgb)

    target_w = 1650 if orig_w > 1650 else orig_w
    scale = target_w / orig_w
    target_h = max(1, int(orig_h * scale))
    img_resized = img_rgb.resize((target_w, target_h), Image.Resampling.BILINEAR) if scale != 1.0 else img_rgb
    tick_ys_scaled = [y * scale for y in tick_ys_orig]

    # Watermark removal via red channel threshold
    r_band, _, _ = img_resized.split()
    clean_gray = r_band.point(lambda p: 255 if p > 158 else p)

    tmp_dir = ensure_dir(tmp_dir or os.path.join(get_tmp_dir(), "ocr_pages"))
    clean_path = os.path.join(tmp_dir, f"page_{page_num:04d}.jpg")
    clean_gray.save(clean_path, quality=90)

    if ocr_lang == "auto":
        # Probe with pan+eng if available, else eng
        words_primary = _run_tesseract_tsv(clean_path, "pan+eng")
        full_probe = " ".join(w["text"] for w in words_primary)
        is_tcs = any(k in full_probe for k in ("Question ID", "Chosen Option", "Option 1"))
        lines_primary = _group_tsv_words(words_primary, target_w, is_tcs_sheet=is_tcs)

        latin = len(re.findall(r"[A-Za-z]", full_probe))
        gurmukhi = len(re.findall(r"[\u0A00-\u0A7F]", full_probe))
        devanagari = len(re.findall(r"[\u0900-\u097F]", full_probe))

        if devanagari > 20 and devanagari > gurmukhi:
            words_hi = _run_tesseract_tsv(clean_path, "hin+eng")
            lines = _group_tsv_words(words_hi, target_w, is_tcs_sheet=is_tcs)
        elif latin > max(40, gurmukhi * 3) and gurmukhi < 15:
            words_eng = _run_tesseract_tsv(clean_path, "eng")
            lines = _group_tsv_words(words_eng, target_w, is_tcs_sheet=is_tcs)
        else:
            lines = lines_primary
    else:
        words = _run_tesseract_tsv(clean_path, ocr_lang)
        full_probe = " ".join(w["text"] for w in words)
        is_tcs = any(k in full_probe for k in ("Question ID", "Chosen Option", "Option 1"))
        lines = _group_tsv_words(words, target_w, is_tcs_sheet=is_tcs)

    # Filter common coaching watermarks / TCS panel junk
    filtered = []
    for ln in lines:
        txt = ln["text"]
        if any(sp.lower() in txt.lower() for sp in SKIP_WATERMARKS):
            continue
        if re.match(r"^(Opti|Ques|Chos|Stat|Mark)\b", txt, re.I) and not ln["left_text"]:
            continue
        filtered.append(ln)

    try:
        os.remove(clean_path)
    except Exception:
        pass

    return filtered, tick_ys_scaled, target_h


def _fallback_extract_streams_or_pdftotext(pdf_path):
    """Fallback digital extractor when PyMuPDF is unavailable."""
    if shutil.which("pdftotext"):
        res = subprocess.run(["pdftotext", "-layout", pdf_path, "-"], capture_output=True, text=True)
        if res.returncode == 0 and len(res.stdout.strip()) > 50:
            raw_pages = res.stdout.split("\x0c")
            pages = []
            for p_idx, p_txt in enumerate(raw_pages, start=1):
                lns = []
                for idx, raw_ln in enumerate(p_txt.splitlines()):
                    ln = re.sub(r"[ \t]+", " ", raw_ln).strip()
                    if ln:
                        lns.append({"top": idx * 14, "text": ln, "left_text": ln})
                if lns:
                    pages.append({"page": p_idx, "mode": "digital", "lines": lns, "tick_ys": []})
            if pages:
                return pages

    # Pure-Python zlib stream lexer fallback
    import zlib
    with open(pdf_path, "rb") as f:
        data = f.read()
    pages = []
    p_num = 0
    for m in re.finditer(rb"stream[\r\n]+([\s\S]*?)endstream", data):
        raw = m.group(1).strip()
        try:
            dec = zlib.decompress(raw)
            if b"TJ" in dec or b"Tj" in dec:
                txt = extract_text_from_pdf_stream(dec)
                if len(txt.strip()) > 20:
                    p_num += 1
                    lns = [{"top": i * 14, "text": ln, "left_text": ln} for i, ln in enumerate(txt.splitlines()) if ln.strip()]
                    pages.append({"page": p_num, "mode": "digital", "lines": lns, "tick_ys": []})
        except Exception:
            pass
    return pages


def extract_pdf_pages(pdf_path, ocr_lang="auto", force_ocr=False, max_pages=None):
    """
    Inspect and extract pages cleanly from ANY digital, scanned, or hybrid PDF.
    Returns (pages_data, stats).
    """
    has_tesseract = bool(shutil.which("tesseract"))
    pages_data = []
    stats = {"total_pages": 0, "digital_pages": 0, "ocr_pages": 0, "skipped_pages": 0}

    if fitz is not None:
        doc = fitz.open(pdf_path)
        total = len(doc)
        if max_pages:
            total = min(total, max_pages)
        stats["total_pages"] = total

        tmp_ocr_dir = ensure_dir(os.path.join(get_tmp_dir(), f"ocr_{os.getpid()}"))
        for idx in range(total):
            page = doc[idx]
            page_num = idx + 1
            digital_lines = [] if force_ocr else _extract_digital_blocks_fitz(page)
            char_count = sum(len(x["text"]) for x in digital_lines)

            if char_count >= 60 and not force_ocr:
                stats["digital_pages"] += 1
                pages_data.append({
                    "page": page_num,
                    "mode": "digital",
                    "lines": digital_lines,
                    "tick_ys": [],
                })
            elif has_tesseract:
                img_rgb = _render_page_image(doc, idx, pdf_path, dpi=220)
                if img_rgb is not None:
                    ocr_lines, tick_ys, _ = _ocr_pil_image(img_rgb, ocr_lang=ocr_lang, tmp_dir=tmp_ocr_dir, page_num=page_num)
                    stats["ocr_pages"] += 1
                    pages_data.append({
                        "page": page_num,
                        "mode": "ocr",
                        "lines": ocr_lines,
                        "tick_ys": tick_ys,
                    })
                else:
                    stats["skipped_pages"] += 1
            else:
                if digital_lines:
                    stats["digital_pages"] += 1
                    pages_data.append({"page": page_num, "mode": "digital", "lines": digital_lines, "tick_ys": []})
                else:
                    stats["skipped_pages"] += 1

            if page_num % 20 == 0 or page_num == total:
                print(f"[Extractor] Page {page_num}/{total} (digital={stats['digital_pages']}, ocr={stats['ocr_pages']})", flush=True)

        doc.close()
        shutil.rmtree(tmp_ocr_dir, ignore_errors=True)
        return pages_data, stats

    # Fallback path without PyMuPDF
    pages_data = _fallback_extract_streams_or_pdftotext(pdf_path)
    stats["total_pages"] = len(pages_data)
    stats["digital_pages"] = len(pages_data)

    # Check if raw JPEG scanned pages exist without text
    if not pages_data and has_tesseract:
        with open(pdf_path, "rb") as f:
            raw_pdf = f.read()
        matches = list(re.finditer(rb"<<([^>]*/Subtype\s*/Image[^>]*)>>\s*stream[\r\n]+([\s\S]*?)endstream", raw_pdf))
        stats["total_pages"] = len(matches)
        tmp_ocr_dir = ensure_dir(os.path.join(get_tmp_dir(), f"ocr_{os.getpid()}"))
        for idx, m in enumerate(matches):
            if max_pages and idx >= max_pages:
                break
            page_num = idx + 1
            try:
                img_rgb = Image.open(io.BytesIO(m.group(2))).convert("RGB")
                ocr_lines, tick_ys, _ = _ocr_pil_image(img_rgb, ocr_lang=ocr_lang, tmp_dir=tmp_ocr_dir, page_num=page_num)
                stats["ocr_pages"] += 1
                pages_data.append({"page": page_num, "mode": "ocr", "lines": ocr_lines, "tick_ys": tick_ys})
            except Exception:
                stats["skipped_pages"] += 1
        shutil.rmtree(tmp_ocr_dir, ignore_errors=True)

    return pages_data, stats
