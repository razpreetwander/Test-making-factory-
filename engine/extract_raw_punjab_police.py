#!/usr/bin/env python3
"""
Stage 1: High-Accuracy Raw Extractor for Punjab Police 2024 GK PDF (226 pages)
- Preserves full question width (no right-side truncation!)
- Uses Red-channel thresholding to erase red 'AAA BRIGHT ACADEMY' watermark
- Uses Green-pixel clustering on original RGB to deterministically find correct answers
- Saves cleaned page images to $TMPDIR/pp_clean_pages/ for AI visual verification
- Runs dual-pass Tesseract (pan+eng, plus eng for English-dominant pages)
"""

import os
import io
import re
import csv
import json
import subprocess
from PIL import Image

try:
    subprocess.run(['termux-wake-lock'], check=False)
except Exception:
    pass

import sys
KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from paths import DATA_DIR, get_tmp_dir

PDF_PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(KIT_ROOT, "inbox_pdfs", "punjab_police_2024.pdf")
TMP_DIR = os.path.join(get_tmp_dir(), "pp_clean_pages")
OUT_JSON = sys.argv[2] if len(sys.argv) > 2 else os.path.join(DATA_DIR, "punjab_police_raw_extracted.json")

os.makedirs(TMP_DIR, exist_ok=True)
os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)

def find_green_ticks(img_rgb):
    w, h = img_rgb.size
    pix = img_rgb.load()
    green_pts = []
    scan_w = int(w * 0.30)
    for y in range(0, h, 3):
        for x in range(0, scan_w, 3):
            r, g, b = pix[x, y]
            if g > 110 and r < 80 and b < 80:
                green_pts.append((x, y))

    clusters = []
    curr = []
    for pt in green_pts:
        if not curr or abs(pt[1] - curr[-1][1]) < 150:
            curr.append(pt)
        else:
            if len(curr) >= 15:
                clusters.append(curr)
            curr = [pt]
    if len(curr) >= 15:
        clusters.append(curr)

    return [sum(p[1] for p in c) / len(c) for c in clusters]

def run_tesseract_tsv(img_path, lang):
    res = subprocess.run(
        ['tesseract', img_path, 'stdout', '-l', lang, '--psm', '6', 'tsv'],
        capture_output=True, text=True
    )
    reader = csv.DictReader(io.StringIO(res.stdout), delimiter='\t')
    words = [row for row in reader if row.get('text') and row.get('text').strip()]
    return words

def group_words_to_lines(words, img_w, img_h):
    # Group by (block_num, par_num, line_num)
    lines_dict = {}
    for row in words:
        k = (int(row['block_num']), int(row['par_num']), int(row['line_num']))
        left = int(row['left'])
        top = int(row['top'])
        txt = row['text'].strip()
        # Ignore footer/watermark junk
        if k not in lines_dict:
            lines_dict[k] = {'top': top, 'words': []}
        lines_dict[k]['words'].append((left, txt))

    lines = []
    for k in sorted(lines_dict.keys(), key=lambda x: lines_dict[x]['top']):
        top = lines_dict[k]['top']
        # Sort words left to right
        w_list = sorted(lines_dict[k]['words'], key=lambda x: x[0])
        full_line = ' '.join(w[1] for w in w_list).strip()
        left_73_line = ' '.join(w[1] for w in w_list if w[0] < img_w * 0.73).strip()
        lines.append((top, full_line, left_73_line))
    return lines

def parse_lines_to_questions(lines, tick_ys_scaled, page_num):
    questions = []
    current_q = None
    in_options = False

    skip_patterns = [
        'NARINDER', 'BRIGHT ACADEMY', 'Sector 15', 'Chandig', 'Bhawan',
        'Question ID', 'Option 1', 'Option 2', 'Option 3', 'Option 4',
        'Chosen Option', 'Status :', 'Marked For'
    ]

    for top, full_line, left_line in lines:
        if any(sp.lower() in full_line.lower() for sp in skip_patterns):
            continue
        # Skip pure right-panel fragments
        if re.match(r'^(Opti|Ques|Chos|Stat|Mark)', full_line, re.I) and not left_line:
            continue

        # Check for Question header: Q.26, Q 26, &.22, etc.
        m_q = re.match(r'^[^\w\u0A00-\u0A7F]*[Q&][\.\s,:]*(\d+)\b(.*)$', full_line)
        # Also handle "Ans" line which marks transition from question text to options
        has_ans = bool(re.match(r'^[\|\s]*[A4][n1][s5]\b', left_line, re.I)) or ('Ans' in left_line[:12])

        # Option line check on left_line (options are always in left 73%)
        m_opt = re.search(r'(?:^|[\sX✓✔✗x_#«<¢&£\-\|]+)\b([1-4])[\.\-\)]\s*(.+)$', left_line)
        if not m_opt and has_ans:
            # Sometimes "Ans 1. Dankara" or "Ans X 1. ..."
            m_opt = re.search(r'\b([1-4])[\.\-\)]\s*(.+)$', left_line)

        if m_q and not m_opt:
            if current_q:
                questions.append(current_q)
            q_num = m_q.group(1)
            q_txt = m_q.group(2).strip()
            # Clean leading punctuation like ". " or ": "
            q_txt = re.sub(r'^[\.\s:]+', '', q_txt).strip()
            current_q = {
                'page': page_num,
                'q_num': q_num,
                'q_text': q_txt,
                'options': [],
                'option_ys': [],
                'q_top': top
            }
            in_options = False
        elif m_opt and current_q:
            in_options = True
            opt_num = int(m_opt.group(1))
            opt_txt = m_opt.group(2).strip()
            # Clean trailing pipe/watermark artifacts
            opt_txt = re.sub(r'[\|\s]+$', '', opt_txt).strip()
            if len(current_q['options']) < 4:
                current_q['options'].append(opt_txt)
                current_q['option_ys'].append(top)
        elif current_q:
            if has_ans:
                in_options = True
                continue
            if not in_options and len(current_q['options']) == 0:
                # Continuation of question text (use full_line!)
                # Ignore stray top box fragments like "Optior", "Chosen"
                if not re.match(r'^(Opti|Ques|Chos|Stat|Mark|000)', full_line, re.I):
                    current_q['q_text'] = (current_q['q_text'] + ' ' + full_line).strip()
            elif in_options and len(current_q['options']) > 0 and len(current_q['options']) < 4:
                # Multi-line option continuation? Only if it's in left_line and not empty
                if left_line and not re.match(r'^[X✓✔\W]+$', left_line):
                    current_q['options'][-1] = (current_q['options'][-1] + ' ' + left_line).strip()

    if current_q:
        questions.append(current_q)

    # Match green ticks
    for q in questions:
        best_opt = 0
        min_dist = 999999
        for opt_idx, opt_y in enumerate(q['option_ys']):
            for ty in tick_ys_scaled:
                dist = abs(opt_y - ty)
                if dist < min_dist:
                    min_dist = dist
                    best_opt = opt_idx
        q['correct_idx'] = best_opt if min_dist < 180 else -1
        q['correct_letter'] = chr(65 + best_opt) if q['correct_idx'] >= 0 else '?'

    return questions

def main():
    with open(PDF_PATH, 'rb') as f:
        pdf_data = f.read()

    matches = list(re.finditer(rb'<<([^>]*/Subtype\s*/Image[^>]*)>>\s*stream[\r\n]+([\s\S]*?)endstream', pdf_data))
    total_pages = len(matches)
    print(f"Total pages in PDF: {total_pages}")

    all_extracted = []

    for idx, match in enumerate(matches):
        page_num = idx + 1
        raw_bytes = match.group(2)
        try:
            img_rgb = Image.open(io.BytesIO(raw_bytes)).convert('RGB')
            orig_w, orig_h = img_rgb.size

            # 1. Green ticks on original RGB
            tick_ys_orig = find_green_ticks(img_rgb)

            # 2. Resize to 1600px wide for fast, clean OCR
            new_w = 1600
            scale = new_w / orig_w
            new_h = int(orig_h * scale)
            img_resized = img_rgb.resize((new_w, new_h), Image.Resampling.BILINEAR)
            tick_ys_scaled = [y * scale for y in tick_ys_orig]

            # 3. Red watermark removal via Red channel threshold
            r_band, _, _ = img_resized.split()
            clean_gray = r_band.point(lambda p: 255 if p > 155 else p)

            # Save cleaned image for potential visual inspection
            clean_path = os.path.join(TMP_DIR, f"page_{page_num:03d}.jpg")
            clean_gray.save(clean_path, quality=88)

            # 4. Run pan+eng OCR
            words_pan = run_tesseract_tsv(clean_path, 'pan+eng')
            lines_pan = group_words_to_lines(words_pan, new_w, new_h)
            qs_pan = parse_lines_to_questions(lines_pan, tick_ys_scaled, page_num)

            # 5. Check if any question on this page is primarily English -> also run pure eng OCR!
            has_english_q = False
            for q in qs_pan:
                latin = len(re.findall(r'[A-Za-z]', q['q_text']))
                gurmukhi = len(re.findall(r'[\u0A05-\u0A39]', q['q_text']))
                if latin > gurmukhi:
                    has_english_q = True
                    break
            if not qs_pan:
                has_english_q = True # fallback check with eng OCR

            qs_eng = []
            if has_english_q:
                words_eng = run_tesseract_tsv(clean_path, 'eng')
                lines_eng = group_words_to_lines(words_eng, new_w, new_h)
                qs_eng = parse_lines_to_questions(lines_eng, tick_ys_scaled, page_num)

            # Choose best representation per question
            if not qs_pan and qs_eng:
                chosen = qs_eng
                for q in chosen:
                    q['ocr_lang'] = 'eng'
            elif qs_pan:
                chosen = []
                for q_idx, qp in enumerate(qs_pan):
                    latin = len(re.findall(r'[A-Za-z]', qp['q_text']))
                    gurmukhi = len(re.findall(r'[\u0A05-\u0A39]', qp['q_text']))
                    if latin > gurmukhi and q_idx < len(qs_eng) and len(qs_eng[q_idx]['options']) >= len(qp['options']):
                        qe = qs_eng[q_idx]
                        qe['ocr_lang'] = 'eng'
                        chosen.append(qe)
                    else:
                        qp['ocr_lang'] = 'pan+eng'
                        chosen.append(qp)
            else:
                chosen = []

            all_extracted.extend(chosen)

            if page_num % 15 == 0 or page_num == total_pages:
                print(f"[Page {page_num}/{total_pages}] Total extracted questions: {len(all_extracted)}")

        except Exception as e:
            print(f"[Page {page_num}] Error: {e}")

    with open(OUT_JSON, 'w', encoding='utf-8') as f:
        json.dump(all_extracted, f, ensure_ascii=False, indent=2)

    print(f"\nDONE! Saved {len(all_extracted)} raw questions to {OUT_JSON}")
    try:
        subprocess.run(['termux-wake-unlock'], check=False)
    except Exception:
        pass

if __name__ == '__main__':
    main()
