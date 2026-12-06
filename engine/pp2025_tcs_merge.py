#!/usr/bin/env python3
"""
Merge, Shift/Paper-Split, Bilingual Format, Audit & Zip Packager for
Punjab Police Constable 2025 Part 2 (30 Shifts x Paper 1 & Paper 2).
"""

import argparse
import glob
import json
import os
import re
import sys
import zipfile

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))

from paths import ensure_dir, get_final_json_dir
from punjabi_translator import has_devanagari, save_cache, translate_bundle
from ai_verifier import verify_questions_with_ai
from audit_tests import audit_directory
from folder_manager import update_folder_guide

IDX_TO_LETTER = ["A", "B", "C", "D"]


def _clean_date(raw_date, exam_year="2025"):
    s = (raw_date or "").strip()
    # Fix common OCR letter-digit swaps inside dates
    s = s.replace("O", "0").replace("o", "0").replace("I", "1").replace("l", "1")
    m = re.search(r"(\d{1,2})\s*[/\-\.]\s*(\d{1,2})\s*[/\-\.]\s*(\d{2,4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        if len(y) == 2:
            y = "20" + y
        if exam_year and len(y) == 4 and y.startswith("20") and y != str(exam_year):
            y = str(exam_year)
        return f"{d:02d}-{mo:02d}-{y}"
    return re.sub(r"[^A-Za-z0-9-]+", "-", s).strip("-") or "Unknown-Date"


def _classify_shift(raw_shift):
    s = (raw_shift or "").strip()
    s_norm = s.replace("O", "0").replace("o", "0")
    m = re.search(r"(\d{1,2})\s*[:\.]?\s*(\d{2})?\s*(AM|PM)?", s_norm, re.I)
    slot = "Shift"
    time_tag = ""
    if m:
        hr = int(m.group(1))
        ampm = (m.group(3) or "").upper()
        if ampm == "PM" and hr < 12:
            hr_24 = hr + 12
        elif ampm == "AM" and hr == 12:
            hr_24 = 0
        else:
            hr_24 = hr
        if hr_24 < 12:
            slot = "Morning"
        elif hr_24 < 14:
            slot = "Afternoon"
        else:
            slot = "Evening"
    # Extract compact time range like 9AM-12PM or 2PM-5PM
    t_matches = re.findall(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)", s_norm, re.I)
    if len(t_matches) >= 2:
        t1 = f"{t_matches[0][0]}{':' + t_matches[0][1] if t_matches[0][1] and t_matches[0][1] != '00' else ''}{t_matches[0][2].upper()}"
        t2 = f"{t_matches[1][0]}{':' + t_matches[1][1] if t_matches[1][1] and t_matches[1][1] != '00' else ''}{t_matches[1][2].upper()}"
        time_tag = f"{t1}-{t2}"
    elif len(t_matches) == 1:
        t1 = f"{t_matches[0][0]}{t_matches[0][2].upper()}"
        time_tag = t1
    label = f"{slot}_{time_tag}" if time_tag else slot
    return slot, time_tag, label


def _canonical_section(raw_sec):
    low = (raw_sec or "").lower()
    if re.search(r"qu[aou]l+[ilf]*[vy]?i?n?g|paper\s+of\s+p[auo]", low) or ("punjabi" in low and "english" not in low and "paper" in low):
        return "Qualifying Paper of Punjabi Language"
    if "english" in low or "punjabi" in low:
        return "English & Punjabi Language Skills"
    if "quantitative" in low or "numerical" in low or "quant" in low:
        return "Quantitative Aptitude & Numerical Skills"
    if "mental" in low or "reason" in low or "reasan" in low:
        return "Mental Ability & Logical Reasoning"
    if "digital" in low or "computer" in low:
        return "Digital Literacy & Awareness"
    if "general" in low or "awareness" in low:
        return "General Awareness"
    return raw_sec.strip() or "General Awareness"


def _apply_canonical_150_sections(cards_150):
    """Assign exact Punjab Police Constable 2025 Paper 1 (100 Qs) & Paper 2 (50 Qs) sections when shift has 150 Qs."""
    # Determine whether Q76-85 is English and Q86-95 is Punjabi (standard TCS order) or vice versa
    def _script_balance(slice_cards):
        txt = " ".join((c.get("q_text", "") + " " + " ".join(c.get("options", []))) for c in slice_cards)
        return len(re.findall(r"[A-Za-z]", txt)) - len(re.findall(r"[\u0A00-\u0A7F]", txt))

    eng_first = _script_balance(cards_150[75:85]) >= _script_balance(cards_150[85:95])

    # Exact TCS Paper 1 blueprint: 1-35 GA, 36-55 Quant, 56-75 Mental Ability, 76-85 EN, 86-95 PA, 96-100 Digital Literacy
    p1 = []
    for idx, c in enumerate(cards_150[:100]):
        qc = dict(c)
        if idx < 35:
            qc["section"] = "General Awareness"
        elif idx < 55:
            qc["section"] = "Quantitative Aptitude & Numerical Skills"
        elif idx < 75:
            qc["section"] = "Mental Ability & Logical Reasoning"
        elif idx < 85:
            qc["section"] = "English Language Skills" if eng_first else "Punjabi Language Skills"
        elif idx < 95:
            qc["section"] = "Punjabi Language Skills" if eng_first else "English Language Skills"
        else:
            qc["section"] = "Digital Literacy & Awareness"
        p1.append(qc)

    p2 = []
    for c in cards_150[100:150]:
        qc = dict(c)
        qc["section"] = "Qualifying Paper of Punjabi Language"
        p2.append(qc)
    return p1, p2


def patch_raw_shifts(base_raw_shifts, patch_chunks_dir, out_raw_shifts):
    """Replace only specific pages inside an existing raw_shifts.json using freshly OCR'd patch chunks, then re-apply 100+50 split."""
    with open(base_raw_shifts, "r", encoding="utf-8") as f:
        base_data = json.load(f)

    patch_files = sorted(glob.glob(os.path.join(patch_chunks_dir, "**", "*.json"), recursive=True))
    patched_by_page = {}
    for pf in patch_files:
        with open(pf, "r", encoding="utf-8") as f:
            pdata = json.load(f)
        for pg in pdata.get("pages", []):
            patched_by_page[pg["page"]] = pg.get("cards", [])

    print(f"🩹 Loaded {len(patched_by_page)} patched page(s) from {len(patch_files)} file(s).")

    for sh in base_data.get("shifts", []):
        all_cards = sh.get("paper_1", []) + sh.get("paper_2", [])
        # Rebuild card stream preserving relative order when replacing cards on patched pages
        new_cards = []
        handled_pages = set()
        for c in all_cards:
            pno = c.get("page")
            if pno in patched_by_page:
                if pno not in handled_pages:
                    handled_pages.add(pno)
                    repl = patched_by_page[pno]
                    orig_on_page = [x for x in all_cards if x.get("page") == pno]
                    if len(repl) == len(orig_on_page):
                        # Preserve any existing working Cloudinary URLs if repl matches card count
                        for old_c, new_c in zip(orig_on_page, repl):
                            merged_c = dict(old_c)
                            if new_c.get("q_text", "").strip():
                                merged_c["q_text"] = new_c["q_text"]
                            if new_c.get("passage", "").strip() and not merged_c.get("passage", "").strip():
                                merged_c["passage"] = new_c["passage"]
                            # Only update individual options if old option was empty or figure icon needed
                            old_opts = list(merged_c.get("options", ["", "", "", ""]))
                            new_opts = list(new_c.get("options", ["", "", "", ""]))
                            old_urls = list(merged_c.get("optionImages", []) or [])
                            new_urls = list(new_c.get("optionImages", []) or [])
                            if len(new_urls) == 4 and len(old_urls) < 4:
                                merged_c["optionImages"] = new_urls
                                merged_c["options"] = new_opts
                            else:
                                for oi in range(4):
                                    if oi < len(old_opts) and not str(old_opts[oi]).strip() and oi < len(new_opts):
                                        old_opts[oi] = new_opts[oi]
                                        if oi < len(new_urls) and new_urls[oi]:
                                            while len(old_urls) < 4:
                                                old_urls.append("")
                                            old_urls[oi] = new_urls[oi]
                                merged_c["options"] = old_opts
                                if any(old_urls):
                                    merged_c["optionImages"] = old_urls
                            if not old_c.get("q_text", "").strip() and not old_c.get("passage", "").strip() and new_c.get("q_text", "").strip():
                                merged_c["imageUrl"] = new_c.get("imageUrl", "")
                            elif new_c.get("imageUrl") and not merged_c.get("imageUrl"):
                                merged_c["imageUrl"] = new_c["imageUrl"]
                            new_cards.append(merged_c)
                    else:
                        new_cards.extend(repl)
            else:
                new_cards.append(c)

        if len(new_cards) == 150:
            sh["paper_1"], sh["paper_2"] = _apply_canonical_150_sections(new_cards)

    os.makedirs(os.path.dirname(os.path.abspath(out_raw_shifts)), exist_ok=True)
    with open(out_raw_shifts, "w", encoding="utf-8") as f:
        json.dump(base_data, f, ensure_ascii=False, indent=2)
    print(f"✅ Repatched & cleanly split {len(base_data.get('shifts', []))} shift(s) -> {out_raw_shifts}")
    for sh in base_data.get("shifts", []):
        print(f"  {sh['folder_name']}: P1={len(sh['paper_1'])} | P2={len(sh['paper_2'])}")


def stage_split(chunks_dir, out_raw_shifts, exam_year="2025"):
    chunk_files = sorted(glob.glob(os.path.join(chunks_dir, "**", "*.json"), recursive=True))
    all_pages_map = {}
    for cf in chunk_files:
        with open(cf, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and "pages" in data:
            for pg in data["pages"]:
                all_pages_map[pg["page"]] = pg

    all_pages = [all_pages_map[k] for k in sorted(all_pages_map.keys())]
    print(f"📚 Loaded {len(all_pages)} unique pages from {len(chunk_files)} chunk file(s).")

    shifts = []
    current_shift = None
    current_paper = 1
    current_section = "General Awareness"

    def _start_shift(exam_date, exam_shift, page_no):
        nonlocal current_shift, current_paper, current_section
        d_str = _clean_date(exam_date, exam_year=exam_year)
        slot, time_tag, label = _classify_shift(exam_shift)
        idx = len(shifts) + 1
        folder_name = f"{idx:02d}_{d_str}_{label}"
        current_shift = {
            "shift_index": idx,
            "exam_date": d_str,
            "exam_shift_raw": exam_shift,
            "slot": slot,
            "time_tag": time_tag,
            "folder_name": folder_name,
            "start_page": page_no,
            "paper_1": [],
            "paper_2": [],
        }
        shifts.append(current_shift)
        current_paper = 1
        current_section = "General Awareness"

    for pg in all_pages:
        pno = pg["page"]
        events = sorted(pg.get("events", []), key=lambda e: e.get("top", 0))
        cards = sorted(pg.get("cards", []), key=lambda c: c.get("top", 0))

        # Merge events and cards by Y position on this page
        timeline = [("event", e.get("top", 0), e) for e in events] + [("card", c.get("top", 0), c) for c in cards]
        timeline.sort(key=lambda x: x[1])

        for kind, _, obj in timeline:
            if kind == "event":
                if obj["type"] == "shift":
                    _start_shift(obj.get("exam_date", ""), obj.get("exam_shift", ""), pno)
                elif obj["type"] == "section":
                    sec = _canonical_section(obj.get("section", ""))
                    current_section = sec
                    if "qualifying" in sec.lower():
                        current_paper = 2
            else:
                if current_shift is None:
                    continue

                q_item = dict(obj)
                q_item["section"] = current_section
                if current_paper == 1:
                    current_shift["paper_1"].append(q_item)
                else:
                    current_shift["paper_2"].append(q_item)

    # Repair compiler-misplaced trailing Paper 2 page (e.g. Shift 52 Q.49-50 appended after Shift 53 Q.50)
    if (
        len(shifts) >= 2
        and len(shifts[-2]["paper_2"]) == 48
        and len(shifts[-1]["paper_2"]) == 52
        and [str(c.get("q_num") or "").strip() for c in shifts[-1]["paper_2"][-2:]] == ["49", "50"]
    ):
        shifts[-2]["paper_2"].extend(shifts[-1]["paper_2"][-2:])
        shifts[-1]["paper_2"] = shifts[-1]["paper_2"][:-2]

    # Deterministically normalize any shift with 150 total questions to exact 100 (Paper 1) + 50 (Paper 2),
    # and split shifts missing the Qualifying Paper banner by q_num reset (Q95..100 -> Q1)
    for sh in shifts:
        combined = sh["paper_1"] + sh["paper_2"]
        if len(combined) == 150:
            sh["paper_1"], sh["paper_2"] = _apply_canonical_150_sections(combined)
        elif len(sh["paper_1"]) >= 130 and not sh["paper_2"]:
            p1_all = sh["paper_1"]
            split_idx = None
            for idx in range(max(85, len(p1_all) - 56), min(len(p1_all) - 40, 108)):
                cur_q = p1_all[idx].get("q_num", "")
                prev_q = p1_all[idx - 1].get("q_num", "")
                cur_n = int(cur_q) if str(cur_q).isdigit() else None
                prev_n = int(prev_q) if str(prev_q).isdigit() else None
                if cur_n == 1 and (prev_n is None or prev_n >= 80 or prev_q in ("1100", "2100", "1700")):
                    split_idx = idx
                    break
                if cur_n == 2 and prev_n is None and idx >= 2:
                    p2_q = p1_all[idx - 2].get("q_num", "")
                    p2_n = int(p2_q) if str(p2_q).isdigit() else None
                    if p2_n is not None and p2_n >= 80:
                        split_idx = idx - 1
                        break
                    split_idx = idx
                    break
            if split_idx is None:
                split_idx = max(90, len(p1_all) - 50)
            sh["paper_1"] = p1_all[:split_idx]
            sh["paper_2"] = [dict(c, section="Qualifying Paper of Punjabi Language") for c in p1_all[split_idx:]]

        if 90 <= len(sh["paper_1"]) <= 100 and len({c.get("section", "") for c in sh["paper_1"]}) < 6:
            # Interpolate missing Paper 1 section banners deterministically via card q_num
            prev_v = 0
            parsed = []
            for idx_c, c_obj in enumerate(sh["paper_1"]):
                s_digits = re.sub(r"\D", "", str(c_obj.get("q_num") or ""))
                val = None
                if s_digits and s_digits != "7":
                    if len(s_digits) >= 3 and s_digits.endswith("00") and idx_c >= 88:
                        val = 100
                    elif len(s_digits) >= 3:
                        val = int(s_digits[-2:]) or (100 if idx_c >= 88 else None)
                    else:
                        val = int(s_digits)
                    if val is not None and (not (1 <= val <= 100) or val < prev_v - 2 or val > prev_v + 12):
                        val = None
                if val is not None:
                    prev_v = val
                parsed.append(val)
            for idx_c in range(len(parsed)):
                if parsed[idx_c] is None:
                    pk = next(((j, parsed[j]) for j in range(idx_c - 1, -1, -1) if parsed[j] is not None), None)
                    nk = next(((j, parsed[j]) for j in range(idx_c + 1, len(parsed)) if parsed[j] is not None), None)
                    if pk and nk:
                        parsed[idx_c] = pk[1] + round((idx_c - pk[0]) * (nk[1] - pk[1]) / (nk[0] - pk[0]))
                    elif pk:
                        parsed[idx_c] = min(100, pk[1] + (idx_c - pk[0]))
                    elif nk:
                        parsed[idx_c] = max(1, nk[1] - (nk[0] - idx_c))
                    else:
                        parsed[idx_c] = idx_c + 1
            for c_obj, qv in zip(sh["paper_1"], parsed):
                if qv <= 35: c_obj["section"] = "General Awareness"
                elif qv <= 55: c_obj["section"] = "Quantitative Aptitude & Numerical Skills"
                elif qv <= 75: c_obj["section"] = "Mental Ability & Logical Reasoning"
                elif qv <= 85: c_obj["section"] = "English Language Skills"
                elif qv <= 95: c_obj["section"] = "Punjabi Language Skills"
                else: c_obj["section"] = "Digital Literacy & Awareness"

    os.makedirs(os.path.dirname(os.path.abspath(out_raw_shifts)), exist_ok=True)
    with open(out_raw_shifts, "w", encoding="utf-8") as f:
        json.dump({"total_shifts": len(shifts), "shifts": shifts}, f, ensure_ascii=False, indent=2)

    print(f"🗂️ Split into {len(shifts)} shift(s):")
    for sh in shifts:
        print(f"  {sh['folder_name']} (p.{sh['start_page']}): Paper 1 = {len(sh['paper_1'])} Qs | Paper 2 = {len(sh['paper_2'])} Qs")


def _format_paper(raw_cards, title, folder_path, is_paper_2=False):
    # Optional Gemini verification if API key configured
    if os.environ.get("GEMINI_API_KEY") and raw_cards:
        prepped = []
        for c in raw_cards:
            q_full = f"{c['passage']}\n\n{c['q_text']}" if c.get("passage") else c["q_text"]
            prepped.append({
                "section": c.get("section", ""),
                "q_text": q_full,
                "options": c.get("options", []),
                "correct_idx": c.get("correct_idx", -1),
                "explanation": "",
            })
        target_l = ("pa",) if is_paper_2 else ("pa", "en")
        verified, ai_ok = verify_questions_with_ai(prepped, target_langs=target_l)
        if ai_ok:
            for c, v in zip(raw_cards, verified):
                c["_ai"] = v

    # Batch translate pa -> en for Paper 1 general sections
    to_translate_indices = []
    to_translate_texts = []
    classified = []

    for idx, c in enumerate(raw_cards):
        q_full = f"{c['passage']}\n\n{c['q_text']}" if c.get("passage") else c["q_text"]
        opts = list(c.get("options", []))
        while len(opts) < 4:
            opts.append("")
        opts = opts[:4]
        sec = c.get("section", "General Awareness")

        latin = len(re.findall(r"[A-Za-z]", q_full))
        gurmukhi = len(re.findall(r"[\u0A00-\u0A7F]", q_full))
        opt_lat = sum(len(re.findall(r"[A-Za-z]", oo)) for oo in opts)
        opt_pa = sum(len(re.findall(r"[\u0A00-\u0A7F]", oo)) for oo in opts)

        if is_paper_2 or "qualifying" in sec.lower():
            lang_mode = "pa_only"
            sec_out = "Punjabi Language (Qualifying)"
        elif "english" in sec.lower() and "punjabi" in sec.lower():
            if (latin + opt_lat) > (gurmukhi + opt_pa):
                lang_mode = "en_only"
                sec_out = "English Language Skills"
            else:
                lang_mode = "pa_only"
                sec_out = "Punjabi Language Skills"
        elif "english" in sec.lower():
            lang_mode = "en_only"
            sec_out = "English Language Skills"
        elif "punjabi" in sec.lower():
            lang_mode = "pa_only"
            sec_out = "Punjabi Language Skills"
        else:
            lang_mode = "bilingual"
            sec_out = sec

        entry = {"raw": c, "q_full": q_full, "opts": opts, "lang_mode": lang_mode, "sec": sec_out}
        classified.append(entry)

        if lang_mode == "bilingual" and not c.get("_ai"):
            to_translate_indices.append(idx)
            to_translate_texts.extend([q_full] + opts)

    if to_translate_texts:
        en_results = translate_bundle(to_translate_texts, target_lang="en", source_lang="pa")
        cursor = 0
        for idx in to_translate_indices:
            blk = en_results[cursor:cursor + 5]
            cursor += 5
            classified[idx]["q_en"] = blk[0]
            classified[idx]["opts_en"] = blk[1:5]
        save_cache()

    formatted_qs = []
    flagged = []
    for num, item in enumerate(classified, start=1):
        c = item["raw"]
        opts_orig = item["opts"]
        q_orig = item["q_full"]
        c_idx = c.get("correct_idx", -1)
        c_letter = IDX_TO_LETTER[c_idx] if isinstance(c_idx, int) and 0 <= c_idx <= 3 else "?"

        if not str(q_orig).strip() and not c.get("imageUrl"):
            flagged.append({"q": num, "page": c.get("page"), "reason": "empty_question", "text": f"p.{c.get('page')} Q.{c.get('q_num')}"})
        if not isinstance(c_idx, int) or c_idx < 0 or c_idx > 3:
            flagged.append({"q": num, "page": c.get("page"), "reason": "missing_tick", "text": q_orig[:120]})
        if any(not str(o).strip() for o in opts_orig):
            flagged.append({"q": num, "page": c.get("page"), "reason": "empty_option", "text": q_orig[:120]})

        ai = c.get("_ai") or {}
        if item["lang_mode"] == "en_only":
            q_en = ai.get("q_en") or q_orig
            opts_en = ai.get("opts_en") or opts_orig
            q_final = q_en
            opts_final = opts_en
            text_by_lang = {"en": q_en}
            opts_by_lang = {"en": opts_en}
            expl_by_lang = {"en": ""}
        elif item["lang_mode"] == "pa_only":
            q_pa = ai.get("q_pa") or q_orig
            opts_pa = ai.get("opts_pa") or opts_orig
            q_final = q_pa
            opts_final = opts_pa
            text_by_lang = {"pa": q_pa}
            opts_by_lang = {"pa": opts_pa}
            expl_by_lang = {"pa": ""}
        else:
            q_pa = ai.get("q_pa") or q_orig
            opts_pa = ai.get("opts_pa") or opts_orig
            q_en = ai.get("q_en") or item.get("q_en") or q_orig
            opts_en = ai.get("opts_en") or item.get("opts_en") or opts_orig
            if has_devanagari(q_pa):
                q_pa = translate_bundle([q_en], target_lang="pa", source_lang="en")[0]
            q_final = f"{q_pa} / {q_en}" if q_pa != q_en else q_pa
            opts_final = [f"{pa} / {en}" if pa != en else pa for pa, en in zip(opts_pa, opts_en)]
            text_by_lang = {"pa": q_pa, "en": q_en}
            opts_by_lang = {"pa": opts_pa, "en": opts_en}
            expl_by_lang = {"pa": "", "en": ""}

        formatted_qs.append({
            "questionNumber": num,
            "questionText": q_final,
            "textByLang": text_by_lang,
            "options": opts_final,
            "optionsByLang": opts_by_lang,
            "correctAnswerIndex": c_idx,
            "correctAnswerLetter": c_letter,
            "explanation": "",
            "explanationByLang": expl_by_lang,
            "section": item["sec"],
            "subject": item["sec"],
            "positiveMarks": 1.0,
            "negativeMarks": 0.0,
            "imageUrl": c.get("imageUrl", ""),
            "optionImages": c.get("optionImages", []),
            "explanationImageUrl": "",
        })

    # Compute languages list from formatted_qs
    langs = []
    for l_code in ("pa", "en"):
        if any(l_code in q["textByLang"] for q in formatted_qs):
            langs.append(l_code)
    if not langs:
        langs = ["pa"]

    test_json = {
        "title": title,
        "testType": "Previous Year Paper",
        "folderPath": folder_path,
        "totalQuestions": len(formatted_qs),
        "durationMinutes": 120 if not is_paper_2 else 60,
        "totalMarks": len(formatted_qs),
        "positiveMarks": 1.0,
        "negativeMarks": 0.0,
        "languages": langs,
        "questions": formatted_qs,
    }
    return test_json, flagged


def stage_format(raw_shifts_path, out_root, shift_start=1, shift_end=999, part_name="Part 2", exam_year="2025"):
    with open(raw_shifts_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    shifts = data.get("shifts", [])
    part_root = ensure_dir(os.path.join(out_root, part_name))
    review_items = []

    for sh in shifts:
        s_idx = sh["shift_index"]
        if not (shift_start <= s_idx <= shift_end):
            continue
        sh_dir = ensure_dir(os.path.join(part_root, sh["folder_name"]))
        human_label = f"Punjab Police Constable {exam_year} ({sh['exam_date']} {sh['slot']} {sh['time_tag']})".strip()

        for p_num, key, is_p2 in ((1, "paper_1", False), (2, "paper_2", True)):
            cards = sh.get(key, [])
            if not cards:
                continue
            title = f"{human_label} - Paper {p_num}"
            fpath = f"Competitive / Government & Competitive Exams / Punjab / Punjab Police / Constable {exam_year} / {part_name} / {sh['folder_name']}"
            t_json, flagged = _format_paper(cards, title, fpath, is_paper_2=is_p2)
            out_file = os.path.join(sh_dir, f"Paper {p_num}.json")
            with open(out_file, "w", encoding="utf-8") as f:
                json.dump(t_json, f, indent=2, ensure_ascii=False)
            for fl in flagged:
                fl["shift"] = sh["folder_name"]
                fl["paper"] = f"Paper {p_num}.json"
                review_items.append(fl)
            print(f"  ✅ {sh['folder_name']}/Paper {p_num}.json -> {len(t_json['questions'])} Qs (flagged={len(flagged)})", flush=True)

    rev_path = os.path.join(out_root, f"needs_review_s{shift_start}_{shift_end}.json")
    with open(rev_path, "w", encoding="utf-8") as f:
        json.dump({"flagged": len(review_items), "items": review_items}, f, indent=2, ensure_ascii=False)


def stage_package(out_root, zip_path, part_name="Part 2"):
    # Combine partial needs_review files at out_root (keep <part_name>/ strictly shift folders only)
    all_flagged = []
    for rf in sorted(glob.glob(os.path.join(out_root, "needs_review_s*.json"))):
        with open(rf, "r", encoding="utf-8") as f:
            all_flagged.extend(json.load(f).get("items", []))
        try:
            os.remove(rf)
        except Exception:
            pass
    with open(os.path.join(out_root, "needs_review.json"), "w", encoding="utf-8") as f:
        json.dump({"total_flagged": len(all_flagged), "items": all_flagged}, f, indent=2, ensure_ascii=False)

    audit_directory(out_root, min_questions=10, enforce_min_questions=True)
    update_folder_guide(out_root)

    ensure_dir(os.path.dirname(os.path.abspath(zip_path)))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(out_root):
            dirs.sort()
            for fname in sorted(files):
                full_p = os.path.join(root, fname)
                if os.path.abspath(full_p) == os.path.abspath(zip_path):
                    continue
                if fname.startswith("raw_shifts") or fname.endswith(".zip"):
                    continue
                arc_p = os.path.relpath(full_p, out_root)
                zf.write(full_p, arc_p)
    print(f"📦 Created final ZIP ({part_name}): {zip_path} ({os.path.getsize(zip_path)} bytes)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=["split", "repatch", "format", "package", "all"])
    ap.add_argument("--chunks-dir", default="chunks")
    ap.add_argument("--base-raw-shifts", default="base_raw_shifts.json")
    ap.add_argument("--raw-shifts", default="raw_shifts.json")
    ap.add_argument("--out-root", default=None)
    ap.add_argument("--shift-start", type=int, default=1)
    ap.add_argument("--shift-end", type=int, default=999)
    ap.add_argument("--part-name", default="Part 2")
    ap.add_argument("--exam-year", default="2025")
    ap.add_argument("--zip-path", default="Punjab_Police_2025_Part2_Tests.zip")
    args = ap.parse_args()

    out_root = args.out_root or get_final_json_dir()
    if args.stage == "repatch":
        patch_raw_shifts(args.base_raw_shifts, args.chunks_dir, args.raw_shifts)
    if args.stage in ("split", "all"):
        stage_split(args.chunks_dir, args.raw_shifts, exam_year=args.exam_year)
    if args.stage in ("format", "all"):
        stage_format(args.raw_shifts, out_root, args.shift_start, args.shift_end, part_name=args.part_name, exam_year=args.exam_year)
    if args.stage in ("package", "all"):
        stage_package(out_root, args.zip_path, part_name=args.part_name)
