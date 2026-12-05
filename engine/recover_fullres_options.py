#!/usr/bin/env python3
"""
Recovers full-resolution options and green-tick answers for any page in
punjab_police_raw_extracted.json that had < 4 options or missing tick.
Uses full 3533px RGB left-73% crop (no watermark thresholding that could erase red options),
while keeping the full-width question text from Stage 1!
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
RAW_JSON = sys.argv[2] if len(sys.argv) > 2 else os.path.join(DATA_DIR, "punjab_police_raw_extracted.json")
TMP_CROP = os.path.join(get_tmp_dir(), "recover_left_crop.jpg")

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
        if not curr or abs(pt[1] - curr[-1][1]) < 180:
            curr.append(pt)
        else:
            if len(curr) >= 15:
                clusters.append(curr)
            curr = [pt]
    if len(curr) >= 15:
        clusters.append(curr)
    return [sum(p[1] for p in c) / len(c) for c in clusters]

def run_tsv(img_path, lang):
    res = subprocess.run(
        ['tesseract', img_path, 'stdout', '-l', lang, '--psm', '6', 'tsv'],
        capture_output=True, text=True
    )
    reader = csv.DictReader(io.StringIO(res.stdout), delimiter='\t')
    return [row for row in reader if row.get('text') and row.get('text').strip()]

def parse_fullres_page(words, tick_ys):
    lines_dict = {}
    for row in words:
        k = (int(row['block_num']), int(row['par_num']), int(row['line_num']))
        left = int(row['left'])
        top = int(row['top'])
        txt = row['text'].strip()
        if k not in lines_dict:
            lines_dict[k] = {'top': top, 'words': []}
        lines_dict[k]['words'].append((left, txt))

    lines = []
    for k in sorted(lines_dict.keys(), key=lambda x: lines_dict[x]['top']):
        w_list = sorted(lines_dict[k]['words'], key=lambda x: x[0])
        line_str = ' '.join(w[1] for w in w_list).strip()
        lines.append((lines_dict[k]['top'], line_str))

    questions = []
    current_q = None
    in_options = False
    skip_pats = ['NARINDER', 'BRIGHT ACADEMY', 'Sector 15', 'Chandig', 'Bhawan']

    for top, line in lines:
        if any(sp.lower() in line.lower() for sp in skip_pats):
            continue

        m_q = re.match(r'^[^\w\u0A00-\u0A7F]*[Q&][\.\s,:]*(\d+)\b(.*)$', line)
        has_ans = bool(re.match(r'^[\|\s]*[A4][n1][s5]\b', line, re.I)) or ('Ans' in line[:12])

        # Match 1. / 2. / 3. / 4. OR X2 / X4
        m_opt = re.search(r'(?:^|[\sX✓✔✗x_#«<¢&£\-\|]+)\b([1-4])[\.\-\)]\s*(.+)$', line)
        if not m_opt and in_options:
            m_opt = re.match(r'^[^\w\u0A00-\u0A7F]*[X✓✔✗x_#«<¢&£\-\|]*\s*([1-4])[\.\-\)\s]+(.+)$', line)

        if m_q and not m_opt:
            if current_q:
                questions.append(current_q)
            current_q = {
                'q_num': m_q.group(1),
                'q_text': re.sub(r'^[\.\s:]+', '', m_q.group(2)).strip(),
                'options': [],
                'option_ys': [],
                'q_top': top
            }
            in_options = False
        elif m_opt and current_q:
            in_options = True
            opt_txt = re.sub(r'[\|\s]+$', '', m_opt.group(2)).strip()
            if len(current_q['options']) < 4:
                current_q['options'].append(opt_txt)
                current_q['option_ys'].append(top)
        elif current_q:
            if has_ans:
                in_options = True
                continue
            if not in_options and len(current_q['options']) == 0:
                current_q['q_text'] = (current_q['q_text'] + ' ' + line).strip()

    if current_q:
        questions.append(current_q)

    # Match green ticks
    for q in questions:
        best_opt = -1
        min_dist = 999999
        for opt_idx, opt_y in enumerate(q['option_ys']):
            for ty in tick_ys:
                dist = abs(opt_y - ty)
                if dist < min_dist:
                    min_dist = dist
                    best_opt = opt_idx
        if min_dist < 250 and best_opt >= 0:
            q['correct_idx'] = best_opt
            q['correct_letter'] = chr(65 + best_opt)
        else:
            q['correct_idx'] = -1
            q['correct_letter'] = '?'

    return questions

def main():
    with open(RAW_JSON, 'r', encoding='utf-8') as f:
        raw = json.load(f)

    # Group raw questions by page
    by_page = {}
    for idx, q in enumerate(raw):
        p = q['page']
        by_page.setdefault(p, []).append((idx, q))

    pages_to_fix = sorted([p for p, items in by_page.items() if any(len(q['options']) < 4 or q['correct_idx'] == -1 for _, q in items)])
    print(f"Pages to recover at full-res: {len(pages_to_fix)}")

    with open(PDF_PATH, 'rb') as f:
        pdf_data = f.read()
    matches = list(re.finditer(rb'<<([^>]*/Subtype\s*/Image[^>]*)>>\s*stream[\r\n]+([\s\S]*?)endstream', pdf_data))

    recovered_count = 0
    for count, page_num in enumerate(pages_to_fix):
        raw_bytes = matches[page_num - 1].group(2)
        img_rgb = Image.open(io.BytesIO(raw_bytes)).convert('RGB')
        w, h = img_rgb.size
        tick_ys = find_green_ticks(img_rgb)

        # Full-res left 73% RGB crop
        img_rgb.crop((0, 0, int(w * 0.73), h)).save(TMP_CROP, quality=92)
        words = run_tsv(TMP_CROP, 'pan+eng')
        fullres_qs = parse_fullres_page(words, tick_ys)

        # Update matching questions in raw
        orig_items = by_page[page_num]
        for i, (raw_idx, orig_q) in enumerate(orig_items):
            if i < len(fullres_qs):
                fq = fullres_qs[i]
                # Keep longer/cleaner q_text (prefer Stage 1 full-width q_text if it's longer!)
                if len(fq['q_text']) > len(orig_q['q_text']) + 10:
                    raw[raw_idx]['q_text'] = fq['q_text']
                if len(fq['options']) >= len(orig_q['options']):
                    raw[raw_idx]['options'] = fq['options']
                    recovered_count += 1
                if fq['correct_idx'] >= 0:
                    raw[raw_idx]['correct_idx'] = fq['correct_idx']
                    raw[raw_idx]['correct_letter'] = fq['correct_letter']

        if (count + 1) % 20 == 0 or (count + 1) == len(pages_to_fix):
            print(f"[{count+1}/{len(pages_to_fix)}] Recovered options on {recovered_count} questions...")

    with open(RAW_JSON, 'w', encoding='utf-8') as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)

    if os.path.exists(TMP_CROP):
        os.remove(TMP_CROP)
    try:
        subprocess.run(['termux-wake-unlock'], check=False)
    except Exception:
        pass
    print("Full-res option recovery complete!")

if __name__ == '__main__':
    main()
