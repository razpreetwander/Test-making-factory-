#!/usr/bin/env python3
"""
High-Accuracy Scanned TCS Response-Sheet Extractor for Punjab Police 2025 PDFs.
Features:
- Pink/red watermark removal via min(R,G,B) preserving both red and green options
- Green-checkmark answer detection on original RGB tick column
- Left-column wrapped question number rejoining (e.g. Q.7 + 5 -> Q.75, Q.1 + 00 -> Q.100)
- Right-side Question ID / Chosen Option metadata filtering
- Dual-pass OCR (pan+eng + eng for English-dominant questions)
- Automatic tight diagram & option-figure cropping with Cloudinary upload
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
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import fitz
from PIL import Image, ImageChops, ImageDraw

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))

from cloudinary_uploader import is_configured as cloud_ready, upload_bytes


def _find_green_ticks_tcs(img_rgb):
    w, h = img_rgb.size
    px = img_rgb.load()
    x0, x1 = int(w * 0.102), int(w * 0.160)
    y0, y1 = int(h * 0.045), int(h * 0.945)
    hits = []
    for y in range(y0, y1, 2):
        cnt = 0
        for x in range(x0, x1, 2):
            r, g, b = px[x, y]
            if g > 110 and (g - max(r, b)) > 26:
                cnt += 1
        if cnt >= 3:
            hits.append(y)

    clusters = []
    for y in hits:
        if not clusters or y - clusters[-1][-1] > 28:
            clusters.append([y, y])
        else:
            clusters[-1][-1] = y
    return [sum(c) / 2.0 for c in clusters]


def _clean_page_for_ocr(img_rgb):
    """
    Remove pale pink watermark while preserving dark black text, red wrong options,
    green right options, and gray Section banners.
    Returns (cleaned_gray_L, mn_gray_L, cleaned_rgb).
    """
    w, h = img_rgb.size
    r, g, b = img_rgb.split()
    mn = ImageChops.darker(r, ImageChops.darker(g, b))

    # Crisp dark contrast for Tesseract OCR
    cleaned_ocr = mn.point(lambda p: 255 if p > 195 else (0 if p < 120 else int((p - 90) * 1.1)))
    draw = ImageDraw.Draw(cleaned_ocr)
    draw.rectangle((0, 0, w, int(h * 0.045)), fill=255)
    draw.rectangle((0, int(h * 0.945), w, h), fill=255)

    # Clean RGB copy for figure crops (white out pixels where min(RGB) > 195)
    mask = mn.point(lambda p: 255 if p > 195 else 0)
    white_bg = Image.new("RGB", (w, h), (255, 255, 255))
    cleaned_rgb = Image.composite(white_bg, img_rgb, mask)
    draw_rgb = ImageDraw.Draw(cleaned_rgb)
    draw_rgb.rectangle((0, 0, w, int(h * 0.045)), fill=(255, 255, 255))
    draw_rgb.rectangle((0, int(h * 0.945), w, h), fill=(255, 255, 255))

    return cleaned_ocr, mn, cleaned_rgb


def _run_tsv(img_path, lang):
    res = subprocess.run(
        ["tesseract", img_path, "stdout", "-l", lang, "--psm", "6", "tsv"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 and "+" in lang:
        res = subprocess.run(
            ["tesseract", img_path, "stdout", "-l", "eng", "--psm", "6", "tsv"],
            capture_output=True,
            text=True,
        )
    reader = csv.DictReader(io.StringIO(res.stdout), delimiter="\t")
    return [row for row in reader if row.get("text") and row.get("text").strip()]


def _words_to_lines(words, w, h):
    """Group TSV words into lines, stripping right-side TCS Question ID metadata and merging wrapped Q numbers."""
    by_line = {}
    for row in words:
        k = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
        left = int(row["left"])
        top = int(row["top"])
        width = int(row["width"])
        height = int(row["height"])
        txt = row["text"].strip()
        if top < h * 0.045 or top > h * 0.945:
            continue
        by_line.setdefault(k, []).append({
            "left": left,
            "right": left + width,
            "top": top,
            "bottom": top + height,
            "text": txt,
        })

    # Identify vertical zones of right-side Question ID boxes (left > 53% containing ID/Status/Chosen)
    qid_zones = []
    raw_lines = []
    for k in sorted(by_line.keys(), key=lambda key: min(x["top"] for x in by_line[key])):
        ws = sorted(by_line[k], key=lambda x: x["left"])
        full = " ".join(x["text"] for x in ws).strip()
        min_l = min(x["left"] for x in ws)
        top = min(x["top"] for x in ws)
        bot = max(x["bottom"] for x in ws)
        if min_l > w * 0.50 and re.search(r"(?:Question\s*ID|Option\s*[1-4]\s*ID|Status\s*:|Chosen\s*Option|^\d{8,}$)", full, re.I):
            qid_zones.append((top - 12, bot + 12))
            continue
        raw_lines.append({"ws": ws, "top": top, "bottom": bot, "text": full})

    # Filter stray words inside right-side QID boxes and split Q-column vs body-column
    clean_lines = []
    for ln in raw_lines:
        ws = [
            x for x in ln["ws"]
            if not (x["left"] > w * 0.53 and any(z0 <= x["top"] <= z1 for z0, z1 in qid_zones))
        ]
        if not ws:
            continue
        q_col = [x for x in ws if x["left"] < w * 0.114]
        body_col = [x for x in ws if x["left"] >= w * 0.114]
        q_str = " ".join(x["text"] for x in q_col).strip()
        body_str = " ".join(x["text"] for x in body_col).strip()
        full_str = " ".join(x["text"] for x in ws).strip()
        clean_lines.append({
            "top": ln["top"],
            "bottom": ln["bottom"],
            "q_col": q_str,
            "body": body_str,
            "text": full_str,
            "min_left": min(x["left"] for x in ws),
        })

    # Merge wrapped Q numbers like 'Q.7' + '5' -> 'Q.75' or 'Q.1' + '00' -> 'Q.100'
    merged = []
    for ln in clean_lines:
        if merged and ln["q_col"] and re.match(r"^[\|\[\]\s]*\d{1,2}$", ln["q_col"]):
            prev = merged[-1]
            digits = re.sub(r"\D", "", ln["q_col"])
            m_pq = re.match(r"^[^\w\u0A00-\u0A7F]*([Q0O&][\.\s,:]*\d+)$", prev["q_col"], re.I)
            if m_pq and abs(ln["top"] - prev["bottom"]) < 42:
                prev_num = re.sub(r"\D", "", m_pq.group(1))
                combined_num = prev_num + digits
                if 1 <= int(combined_num) <= 150:
                    prev["q_col"] = f"Q.{combined_num}"
                    prev["text"] = f"Q.{combined_num} {prev['body']}".strip()
                    ln["q_col"] = ""
                    ln["text"] = ln["body"]
        if ln["text"]:
            merged.append(ln)
    return merged


def _detect_h_borders(mn_img, w, h):
    """Find horizontal gray table border Y positions spanning 10%..63% width."""
    px = mn_img.load()
    x0, x1 = int(w * 0.10), int(w * 0.63)
    min_cnt = int(w * 0.34)
    borders = []
    for y in range(int(h * 0.05), int(h * 0.94)):
        cnt = 0
        for x in range(x0, x1, 2):
            if px[x, y] < 228:
                cnt += 1
        if cnt * 2 > min_cnt:
            if not borders or y - borders[-1][-1] > 6:
                borders.append([y, y])
            else:
                borders[-1][-1] = y
    return [sum(b) // 2 for b in borders]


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
    bw = max(xs) - min(xs)
    bh = max(ys) - min(ys)
    if bw < min_w or bh < min_h:
        return None
    return (max(0, min(xs) - 8), max(0, min(ys) - 8), min(w, max(xs) + 8), min(h, max(ys) + 8))


def _crop_png_bytes(img_rgb, box):
    buf = io.BytesIO()
    img_rgb.crop(box).save(buf, format="PNG")
    return buf.getvalue()


def _parse_page_cards(lines, tick_ys, mn_img, cleaned_rgb, cleaned_ocr_path, w, h, page_num):
    """Parse lines on a single TCS page into header events + atomic question cards (with diagram bytes)."""
    events = []
    cards = []
    current = None
    in_options = False
    in_comp = False
    comp_buf = []
    pending_exam_date = None
    pending_exam_shift = None
    pending_subject = None

    h_borders = _detect_h_borders(mn_img, w, h)

    def _finish_card(card_bottom_y):
        nonlocal current
        if not current:
            return
        # Check if question is English-dominant -> re-OCR card bbox with pure 'eng' for higher Latin accuracy
        full_q = current["q_text"]
        latin = len(re.findall(r"[A-Za-z]", full_q))
        gurmukhi = len(re.findall(r"[\u0A00-\u0A7F]", full_q))
        if latin > max(15, gurmukhi * 2):
            # Re-OCR cropped card with eng
            with Image.open(cleaned_ocr_path) as ocr_im:
                c_y0 = max(0, int(current["q_top"] - 10))
                c_y1 = min(h, int(card_bottom_y))
                if c_y1 - c_y0 > 40:
                    tmp_card = f"{cleaned_ocr_path}_eng_{current['q_num']}.jpg"
                    ocr_im.crop((0, c_y0, int(w * 0.90), c_y1)).save(tmp_card, quality=90)
                    eng_words = _run_tsv(tmp_card, "eng")
                    try:
                        os.remove(tmp_card)
                    except Exception:
                        pass
                    eng_lines = _words_to_lines(eng_words, int(w * 0.90), h)
                    # Offset y back to full page
                    for el in eng_lines:
                        el["top"] += c_y0
                        el["bottom"] += c_y0
                    reparsed_q, reparsed_opts, reparsed_opt_ys = _reparse_eng_card(eng_lines)
                    if reparsed_q and len(reparsed_opts) >= len(current["options"]):
                        current["q_text"] = reparsed_q
                        current["options"] = reparsed_opts
                        if reparsed_opt_ys:
                            current["option_ys"] = reparsed_opt_ys

        # Green tick matching
        best_opt = -1
        min_dist = 999999
        for oi, oy in enumerate(current["option_ys"]):
            for ty in tick_ys:
                d = abs(oy - ty)
                if d < min_dist:
                    min_dist = d
                    best_opt = oi
        if best_opt >= 0 and min_dist < 85:
            current["correct_idx"] = best_opt
        else:
            current["correct_idx"] = -1

        # Detect visual question diagram & visual option figures!
        q_diag_bytes = None
        opt_diag_bytes = [None, None, None, None]

        # Question diagram: space between last q_text line bottom and ans_y / first option border
        first_opt_y = current["option_ys"][0] if current["option_ys"] else card_bottom_y
        ans_limit = current.get("ans_y") or (first_opt_y - 12)
        # Snap ans_limit to nearest border above first option if present
        for hb in h_borders:
            if current["q_text_bottom"] + 25 < hb <= first_opt_y + 6:
                ans_limit = hb - 4
                break
        if ans_limit - current["q_text_bottom"] >= 46:
            q_box = _tight_ink_box(mn_img, current["q_text_bottom"] + 6, ans_limit, 0.108, 0.64, min_w=36, min_h=36)
            if q_box:
                q_diag_bytes = _crop_png_bytes(cleaned_rgb, q_box)

        # Option figures: check whenever an option text is empty or short OCR noise (<= 2 non-space chars)
        for oi in range(min(4, len(current["options"]))):
            opt_txt_clean = re.sub(r"[\W_]+", "", current["options"][oi])
            if len(opt_txt_clean) <= 1 or len(current["options"][oi].strip()) <= 2:
                oy = current["option_ys"][oi]
                # Find border pair bracketing oy
                b_top = oy - 24
                b_bot = oy + 65
                for bi in range(len(h_borders) - 1):
                    if h_borders[bi] - 18 <= oy <= h_borders[bi + 1] + 8:
                        b_top = h_borders[bi] + 4
                        b_bot = h_borders[bi + 1] - 4
                        break
                if oi + 1 < len(current["option_ys"]):
                    b_bot = min(b_bot, current["option_ys"][oi + 1] - 10)
                o_box = _tight_ink_box(mn_img, b_top, b_bot, 0.150, 0.56, min_w=28, min_h=28)
                if o_box:
                    opt_diag_bytes[oi] = _crop_png_bytes(cleaned_rgb, o_box)
                    if not current["options"][oi].strip():
                        current["options"][oi] = f"Figure {oi + 1}"

        current["q_diag_bytes"] = q_diag_bytes
        current["opt_diag_bytes"] = opt_diag_bytes
        cards.append(current)
        current = None

    for idx, ln in enumerate(lines):
        txt = ln["text"].strip()
        q_col = ln["q_col"].strip()
        body = ln["body"].strip()

        # Header metadata (Shift / Date / Subject / Section)
        if re.match(r"^Exam\s+Date\b", txt, re.I):
            val = re.sub(r"^Exam\s+Date\s*[:\-]?\s*", "", txt, flags=re.I).strip()
            if val:
                pending_exam_date = val
            continue
        if re.match(r"^Exam\s+Shift\b", txt, re.I):
            val = re.sub(r"^Exam\s+Shift\s*[:\-]?\s*", "", txt, flags=re.I).strip()
            pending_exam_shift = val
            if pending_exam_date or pending_exam_shift:
                events.append({
                    "type": "shift",
                    "page": page_num,
                    "top": ln["top"],
                    "exam_date": pending_exam_date or "",
                    "exam_shift": pending_exam_shift or "",
                })
                pending_exam_date = None
                pending_exam_shift = None
            continue
        if re.match(r"^Subject\s*[:\-]?", txt, re.I) and ln["top"] < h * 0.45:
            pending_subject = re.sub(r"^Subject\s*[:\-]?\s*", "", txt, flags=re.I).strip()
            continue

        # Ignore candidate profile table labels on first page of each shift
        if ln["top"] < h * 0.65 and re.match(
            r"^(?:Exam\s+Name|Registration\s+Number|Roll\s+No|Applicant\s+Name|Candidate|PUNJAB\s+POLICE|Police\s+to\s+its|Cadre\s+4th|CONSTABLE\s+IN\s+DISTRICT|CADRE\s+OF\s+PUNJAB|PAPER\s+II?$)",
            txt, re.I
        ):
            continue

        # Section banner
        m_sec = re.match(r"^(?:Section|Part)\s*[:\.\-]\s*(.+)$", txt, re.I)
        if m_sec and len(txt) < 110:
            _finish_card(ln["top"])
            sec_name = m_sec.group(1).strip()
            events.append({"type": "section", "page": page_num, "top": ln["top"], "section": sec_name})
            continue
        # Fallback if 'Section :' prefix was faint & clipped leaving exact section name
        if len(txt) < 75 and re.match(
            r"^(?:General\s+Awareness|Quantitative\s+Aptitude|Mental\s+Ability|English\s+Language\s+Skills|Digital\s+Literacy|Qualifying\s+Paper\s+of\s+Punjabi)",
            txt, re.I
        ):
            _finish_card(ln["top"])
            events.append({"type": "section", "page": page_num, "top": ln["top"], "section": txt.strip()})
            continue

        # Comprehension / Passage box
        if re.match(r"^Comprehension\s*[:\.]?$", txt, re.I):
            _finish_card(ln["top"])
            in_comp = True
            comp_buf = []
            continue
        m_subq = re.match(r"^SubQuestion\s+No\s*[:\.\-]?\s*(\d+)", txt, re.I)
        if m_subq:
            in_comp = False
            continue
        if in_comp:
            comp_buf.append(txt)
            continue

        # Question header: Q.1, Q.75, Q.100 (or OCR misread '0.75', '&.12')
        m_q = None
        if q_col:
            m_q_col = re.match(r"^[^\w\u0A00-\u0A7F]*[Q0O&][\.\s,:]*(\d{1,3})\b", q_col, re.I)
            if m_q_col:
                m_q = (m_q_col.group(1), body)
        if not m_q:
            m_q_full = re.match(r"^[^\w\u0A00-\u0A7F]*Q[\.\s,:]*(\d{1,3})\b[\.\:\-\s]*(.*)$", txt, re.I)
            if m_q_full:
                m_q = (m_q_full.group(1), m_q_full.group(2).strip())

        # Option line check (supports '1. text', 'X 1. text', and bare '1' when option is an image)
        m_opt = None
        if current:
            opt_src = body or txt
            m_opt = re.match(r"^(?:[X✓✔✗x_#«<¢&£\|\-\s]*)?([1-4])[\.\-\)]\s*(.*)$", opt_src)
            if not m_opt and in_options:
                m_opt = re.match(r"^(?:[X✓✔✗x_#«<¢&£\|\-\s]*)?([1-4])(?:\s+(.*))?$", opt_src)
            if m_opt and len(current["options"]) >= 4:
                m_opt = None

        if m_q and not m_opt:
            _finish_card(ln["top"])
            q_num_str, q_rest = m_q
            current = {
                "page": page_num,
                "q_top": ln["top"],
                "q_text_bottom": ln["bottom"],
                "ans_y": None,
                "q_num": q_num_str,
                "q_text": q_rest,
                "passage": " ".join(comp_buf).strip(),
                "options": [],
                "option_ys": [],
            }
            comp_buf = []
            in_options = False
            continue

        if current:
            if re.match(r"^(?:[A4][n1][s5]|Ans)\b", q_col or txt, re.I):
                in_options = True
                current["ans_y"] = current["ans_y"] or ln["top"]
                # Sometimes option 1 is on the SAME line as Ans!
                m_same = re.search(r"[X✓✔✗x_#«<¢&£\|\-\s]+([1-4])[\.\-\)]\s*(.*)$", body)
                if m_same and len(current["options"]) < 4:
                    current["options"].append((m_same.group(2) or "").strip())
                    current["option_ys"].append(ln["top"])
                continue

            if m_opt:
                in_options = True
                current["options"].append((m_opt.group(2) or "").strip())
                current["option_ys"].append(ln["top"])
                continue

            if not in_options and not current["options"]:
                current["q_text"] = (current["q_text"] + " " + (body or txt)).strip()
                current["q_text_bottom"] = max(current["q_text_bottom"], ln["bottom"])
            elif in_options and current["options"] and len(current["options"]) <= 4:
                add_txt = (body or txt).strip()
                if add_txt and not re.match(r"^[X✓✔✗\W]+$", add_txt):
                    current["options"][-1] = (current["options"][-1] + " " + add_txt).strip()

    _finish_card(int(h * 0.94))
    return events, cards


def _reparse_eng_card(lines):
    """Reparse an English-dominant question card after pure 'eng' OCR pass."""
    q_parts = []
    opts = []
    opt_ys = []
    in_opts = False
    for ln in lines:
        txt = ln["body"] or ln["text"]
        q_col = ln["q_col"]
        if re.match(r"^(?:[A4][n1][s5]|Ans)\b", q_col or txt, re.I):
            in_opts = True
            m_same = re.search(r"[X✓✔✗x_#«<¢&£\|\-\s]+([1-4])[\.\-\)]\s*(.*)$", txt)
            if m_same and len(opts) < 4:
                opts.append(m_same.group(2).strip())
                opt_ys.append(ln["top"])
            continue
        m_opt = re.match(r"^(?:[X✓✔✗x_#«<¢&£\|\-\s]*)?([1-4])[\.\-\)]\s*(.*)$", txt)
        if m_opt and len(opts) < 4:
            in_opts = True
            opts.append(m_opt.group(2).strip())
            opt_ys.append(ln["top"])
            continue
        if not in_opts:
            cleaned_head = re.sub(r"^Q[\.\s,:]*\d{1,3}\b[\.\:\-\s]*", "", txt, flags=re.I).strip()
            if cleaned_head:
                q_parts.append(cleaned_head)
        elif opts and len(opts) <= 4:
            if txt and not re.match(r"^[X✓✔✗\W]+$", txt):
                opts[-1] = (opts[-1] + " " + txt).strip()
    return " ".join(q_parts).strip(), opts[:4], opt_ys[:4]


def _worker_page_range(args_tuple):
    pdf_path, page_nums, tmp_dir, upload_images = args_tuple
    doc = fitz.open(pdf_path)
    page_results = []

    for pno in page_nums:
        page = doc[pno - 1]
        pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
        img_rgb = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        w, h = img_rgb.size

        tick_ys = _find_green_ticks_tcs(img_rgb)
        cleaned_ocr, mn_img, cleaned_rgb = _clean_page_for_ocr(img_rgb)

        ocr_path = os.path.join(tmp_dir, f"ocr_p{pno:04d}.jpg")
        cleaned_ocr.save(ocr_path, quality=90)

        words = _run_tsv(ocr_path, "pan+eng")
        lines = _words_to_lines(words, w, h)
        events, cards = _parse_page_cards(lines, tick_ys, mn_img, cleaned_rgb, ocr_path, w, h, pno)

        try:
            os.remove(ocr_path)
        except Exception:
            pass

        # Upload extracted diagrams to Cloudinary if enabled
        serialized_cards = []
        for c_idx, card in enumerate(cards):
            q_url = ""
            opt_urls = ["", "", "", ""]
            if upload_images and cloud_ready():
                if card["q_diag_bytes"]:
                    q_url = upload_bytes(
                        card["q_diag_bytes"],
                        filename=f"p{pno}_c{c_idx+1}_q.png",
                        folder="ace_exams_v2/pp2025_part2",
                    )
                for oi, ob in enumerate(card["opt_diag_bytes"]):
                    if ob:
                        opt_urls[oi] = upload_bytes(
                            ob,
                            filename=f"p{pno}_c{c_idx+1}_opt{oi+1}.png",
                            folder="ace_exams_v2/pp2025_part2",
                        )
            final_opt_urls = opt_urls if any(opt_urls) else []
            serialized_cards.append({
                "page": pno,
                "top": card["q_top"],
                "q_num": card["q_num"],
                "q_text": card["q_text"],
                "passage": card["passage"],
                "options": card["options"][:4],
                "correct_idx": card["correct_idx"],
                "imageUrl": q_url,
                "optionImages": final_opt_urls,
            })

        page_results.append({"page": pno, "events": events, "cards": serialized_cards})
        if pno % 25 == 0:
            print(f"[Worker] Processed page {pno} (cards={len(serialized_cards)}, events={len(events)})", flush=True)

    doc.close()
    return page_results


def main():
    ap = argparse.ArgumentParser(description="Parallel TCS Punjab Police 2025 Page Extractor")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--start-page", type=int, default=1)
    ap.add_argument("--end-page", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--upload-images", action="store_true")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    doc = fitz.open(args.pdf)
    total = len(doc)
    doc.close()

    start_p = max(1, args.start_page)
    end_p = min(total, args.end_page) if args.end_page > 0 else total
    all_pages = list(range(start_p, end_p + 1))

    tmp_dir = tempfile.mkdtemp(prefix="pp2025_w_")
    # Split pages into worker batches
    n_workers = max(1, min(args.workers, len(all_pages)))
    buckets = [all_pages[i::n_workers] for i in range(n_workers)]
    tasks = [(args.pdf, b, tmp_dir, args.upload_images) for b in buckets if b]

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
