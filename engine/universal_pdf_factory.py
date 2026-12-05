#!/usr/bin/env python3
"""
Universal PDF-to-Maker-X Test Factory Pipeline.
Handles Digital eBooks, Shift-Wise PYQ Compilations, and Scanned TCS Response Sheets:
  1. Inspects & extracts pages (digital layout-aware OR scanned OCR + green-tick detection)
  2. Parses Questions, Options (inline or multiline), Passages/Directions, Answer Keys & Shifts/Exams
  3. Groups into Exam-Wise / Shift-Wise tests OR fixed chunks, enforcing the >= 10 Qs merge rule
  4. Runs optional Parallel AI Verification (if GEMINI_API_KEY set) + Cached Gurmukhi/English translation
  5. Exports Maker-X JSONs, updates test_ledger.json & README_FOLDER_GUIDE.txt, writes needs_review.json
"""

import argparse
import json
import os
import re
import subprocess
import sys

from concurrent.futures import ThreadPoolExecutor

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))

from paths import DATA_DIR, ensure_dir, get_final_json_dir
from pdf_extractor import extract_pdf_pages
from cloudinary_uploader import is_configured as cloud_ready, upload_bytes
from punjabi_translator import (
    has_devanagari,
    is_english_section,
    is_hindi_section,
    is_punjabi_section,
    save_cache,
    translate_bundle,
)
from ai_verifier import verify_questions_with_ai
from folder_manager import load_ledger, save_ledger, update_folder_guide
from audit_tests import audit_directory


LETTER_TO_IDX = {"A": 0, "B": 1, "C": 2, "D": 3, "1": 0, "2": 1, "3": 2, "4": 3}
IDX_TO_LETTER = ["A", "B", "C", "D"]

SECTION_KEYWORDS = [
    ("English Language", ("english language", "english language skills", "english comprehension", "english grammar", "general english", "english")),
    ("Punjabi Language & Grammar", ("punjabi grammar", "punjabi language", "punjabi language skills", "ਪੰਜਾਬੀ ਵਿਆਕਰਣ", "ਪੰਜਾਬੀ ਭਾਸ਼ਾ")),
    ("Punjab General Knowledge", ("punjab gk", "punjab general knowledge", "punjab history", "punjab geography")),
    ("General Intelligence & Reasoning", ("reasoning", "general intelligence", "mental ability", "logical reasoning")),
    ("Quantitative Aptitude", ("quantitative aptitude", "mathematics", "maths", "numerical ability", "numerical skills", "arithmetic")),
    ("Computer Knowledge", ("computer", "information technology", "it knowledge", "digital literacy")),
    ("General Science", ("general science", "physics", "chemistry", "biology", "science & tech")),
    ("General Awareness", ("general awareness", "general knowledge", "general studies", "static gk", "current affairs", "polity", "history", "geography", "economy")),
]

EXAM_TAG_RE = re.compile(
    r"[\[\(]\s*((?:Punjab\s+Police|PSSSB|PPSC|SSC\s+(?:CGL|CHSL|MTS|GD|CPO|JE)|RRB\s+(?:NTPC|Group\s*D|ALP)|IBPS|SBI|UPSC|NDA|CDS|CTET|PSTET|Patwari|Naib\s+Tehsildar|Constable|Sub[- ]?Inspector|Excise|Clerk|Jail\s+Warder)[^\]\)]{2,60})\s*[\]\)]",
    re.I,
)

SHIFT_HEADER_RE = re.compile(
    r"(?:shift\s*[-:]?\s*(?:[1-4]|I{1,3}|IV|morning|afternoon|evening|first|second|third)"
    r"|(?:1st|2nd|3rd|4th)\s+shift"
    r"|(?:exam|test)\s+date\s*[:\-]?\s*\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{2,4}"
    r"|(?:tier|paper|set)\s*[-:]?\s*[I1-9]+.*?(?:\d{4}|shift)"
    r"|^(?:Punjab\s+Police|PSSSB|PPSC|SSC|RRB)[^\n]{4,70}(?:20\d{2}|Shift|Paper|Exam|Cadre))",
    re.I,
)

DIRECTION_RE = re.compile(
    r"^(?:Directions?|Instruction|Read\s+the\s+(?:following\s+)?passage|Comprehension)\s*(?:\(?\s*(?:Q\.?\s*)?(\d+)\s*(?:[-–to]+)\s*(\d+)\s*\)?)?\s*[:\.\-]?\s*(.*)$",
    re.I,
)


def _slugify(text):
    s = re.sub(r"[^A-Za-z0-9]+", "_", str(text)).strip("_")
    return s or "Test_Set"


def _detect_section(text, current_section):
    low = text.strip().lower()
    if len(low) > 85:
        return current_section
    for canonical, kws in SECTION_KEYWORDS:
        for kw in kws:
            if re.match(rf"^(?:section|part|subject)?\s*[:\-–\d\.]*\s*{re.escape(kw)}\b", low):
                return canonical
    return current_section


def _detect_shift_or_exam(line, current_group):
    if len(line) > 120:
        return None
    m = SHIFT_HEADER_RE.search(line)
    if not m:
        return None
    cleaned = re.sub(r"^(?:section|exam|paper|test)\s*[:\-]\s*", "", line.strip(), flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -:|")
    if len(cleaned) < 4:
        return None
    return cleaned[:90]


def _extract_inline_options(text):
    """Split same-line options like '(a) Foo (b) Bar (c) Baz (d) Qux' or '1. A 2. B 3. C 4. D'."""
    patterns = [
        (r"(?:^|\s)\(([a-dA-D])\)\s*", 2),
        (r"(?:^|\s)\(([1-4])\)\s*", 2),
        (r"(?:^|\s)([A-D])[\.\)]\s+", 2),
        (r"(?:^|\s)([1-4])[\.\)]\s+", 3),
    ]
    for pat, min_hits in patterns:
        matches = list(re.finditer(pat, text))
        if len(matches) >= min_hits:
            labels = [m.group(1).upper() for m in matches]
            expected_sets = (["A", "B", "C", "D"], ["1", "2", "3", "4"])
            if any(labels == exp[:len(labels)] for exp in expected_sets):
                prefix = text[:matches[0].start()].strip()
                opts = []
                for idx, m in enumerate(matches):
                    end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
                    val = text[m.end():end].strip()
                    if val:
                        opts.append(val)
                if len(opts) >= min_hits:
                    return prefix, opts
    return None, None


def _parse_answer_key_table(lines):
    """Find standalone Answer Key lookup mappings like '1.(b) 2.(a)' or '1-C 2-D'."""
    ans_map = {}
    in_key_block = False
    for ln in lines:
        txt = ln["text"]
        if re.search(r"\b(?:answer\s*key|answers?|key)\b", txt, re.I) and len(txt) < 45:
            in_key_block = True
            continue
        pairs = re.findall(r"\b(\d{1,4})\s*[\.\-\):]\s*\(?([a-dA-D1-4])\)?(?=\s|$|,|;)", txt)
        if len(pairs) >= 3 or (in_key_block and pairs):
            for qn, ans in pairs:
                idx = LETTER_TO_IDX.get(ans.upper())
                if idx is not None:
                    ans_map[qn] = idx
        elif in_key_block and len(txt) > 60 and not pairs:
            in_key_block = False
    return ans_map


def parse_pages_to_questions(pages_data):
    """Convert extracted page lines + optional TCS tick_ys into structured question dicts."""
    all_lines = []
    for pg in pages_data:
        for ln in pg["lines"]:
            all_lines.append({
                "page": pg["page"],
                "mode": pg["mode"],
                "top": ln["top"],
                "text": ln["text"],
                "left_text": ln.get("left_text", ln["text"]),
                "tick_ys": pg.get("tick_ys", []),
            })

    global_ans_map = _parse_answer_key_table(all_lines)

    questions = []
    current_q = None
    in_options = False
    in_explanation = False
    current_section = "General Studies"
    current_group = None
    pending_exam_date = None
    active_passage = None  # {"start": int|None, "end": int|None, "text": str}

    def _finalize_current():
        nonlocal current_q
        if not current_q:
            return
        # Match green ticks on OCR TCS pages
        if current_q.get("correct_idx", -1) == -1 and current_q.get("option_ys") and current_q.get("tick_ys"):
            best_opt = -1
            min_dist = 999999
            for opt_idx, opt_y in enumerate(current_q["option_ys"]):
                for ty in current_q["tick_ys"]:
                    dist = abs(opt_y - ty)
                    if dist < min_dist:
                        min_dist = dist
                        best_opt = opt_idx
            if min_dist < 180 and best_opt >= 0:
                current_q["correct_idx"] = best_opt

        # Fallback to global Answer Key table
        if current_q.get("correct_idx", -1) == -1 and current_q["q_num"] in global_ans_map:
            current_q["correct_idx"] = global_ans_map[current_q["q_num"]]

        # Extract inline exam tag if present inside question text
        m_tag = EXAM_TAG_RE.search(current_q["q_text"])
        if m_tag:
            current_q["sub_exam"] = m_tag.group(1).strip()
            current_q["q_text"] = EXAM_TAG_RE.sub("", current_q["q_text"]).strip()

        # Attach active passage/directions if question falls in range
        if active_passage:
            try:
                qn_int = int(current_q["q_num"])
                s_q, e_q = active_passage["start"], active_passage["end"]
                if s_q is None or e_q is None or (s_q <= qn_int <= e_q):
                    p_txt = active_passage["text"].strip()
                    if p_txt and p_txt not in current_q["q_text"]:
                        current_q["q_text"] = f"{p_txt}\n\n{current_q['q_text']}"
            except Exception:
                pass

        # Clean whitespace
        current_q["q_text"] = re.sub(r"[ \t]+", " ", current_q["q_text"]).strip()
        current_q["options"] = [re.sub(r"[ \t]+", " ", o).strip() for o in current_q["options"]][:4]
        current_q["explanation"] = re.sub(r"[ \t]+", " ", current_q["explanation"]).strip()

        if current_q["q_text"] and len(current_q["options"]) >= 2:
            questions.append(current_q)
        current_q = None

    for item in all_lines:
        line = item["text"].strip()
        left_line = item["left_text"].strip()
        if not line:
            continue

        # Skip pure answer-key grid lines
        if len(re.findall(r"\b\d{1,4}\s*[\.\-\):]\s*\(?[a-dA-D1-4]\)?", line)) >= 4:
            continue

        # Update section if line is a section header
        new_sec = _detect_section(line, current_section)
        if new_sec != current_section:
            current_section = new_sec
            continue

        # Detect exam/shift header lines
        if re.match(r"^(?:Exam\s+Date|Test\s+Date)\s*[:\-]?\s*\S+", line, re.I):
            pending_exam_date = re.sub(r"^(?:Exam\s+Date|Test\s+Date)\s*[:\-]?\s*", "", line, flags=re.I).strip()
            continue
        if re.match(r"^(?:Exam\s+Time|Test\s+Time|Shift)\s*[:\-]?\s*\S+", line, re.I):
            shift_part = re.sub(r"^(?:Exam\s+Time|Test\s+Time)\s*[:\-]?\s*", "", line, flags=re.I).strip()
            current_group = f"{pending_exam_date} {shift_part}".strip() if pending_exam_date else shift_part
            pending_exam_date = None
            continue
        if re.match(r"^Subject\s*[:\-]\s*(.+)$", line, re.I) and len(line) < 95:
            subj = re.sub(r"^Subject\s*[:\-]\s*", "", line, flags=re.I).strip()
            if subj and not current_group:
                current_group = subj
            continue
        grp_hit = _detect_shift_or_exam(line, current_group)
        if grp_hit and not re.match(r"^(?:Q\.?\s*\d+|\d+[\.\)])", line):
            current_group = grp_hit
            continue

        # Detect Directions / Comprehension passage block
        m_dir = DIRECTION_RE.match(line)
        if m_dir and (not current_q or len(current_q["options"]) >= 4):
            _finalize_current()
            s_q = int(m_dir.group(1)) if m_dir.group(1) else None
            e_q = int(m_dir.group(2)) if m_dir.group(2) else None
            active_passage = {"start": s_q, "end": e_q, "text": line}
            continue

        # Accumulate multi-line passage text before the first question of that passage starts
        if active_passage and current_q is None:
            m_q_probe = re.match(r"^(?:Q\.?\s*(?:No\.?)?\s*|Ques\.?\s*|Question\s*|ਪ੍ਰਸ਼ਨ\s*|प्रश्न\s*)?(\d{1,4})[\.\)\:]\s*(.+)$", line, re.I)
            if not m_q_probe:
                active_passage["text"] += " " + line
                continue

        # Inline Answer / Solution markers
        m_ans = re.match(r"^(?:Ans(?:wer)?|Correct\s+Answer|उत्तर|ਉੱਤਰ)\s*[:\.\-]?\s*\(?([a-dA-D1-4])\)?(?:\b|$|\.)", line, re.I)
        if m_ans and current_q:
            idx = LETTER_TO_IDX.get(m_ans.group(1).upper(), -1)
            if idx >= 0:
                current_q["correct_idx"] = idx
            in_options = True
            continue

        m_sol = re.match(r"^(?:Sol(?:ution)?|Exp(?:lanation)?|ਵਿਆਖਿਆ|व्याख्या)\s*[:\.\-]\s*(.*)$", line, re.I)
        if m_sol and current_q:
            in_explanation = True
            in_options = False
            current_q["explanation"] = (current_q["explanation"] + " " + m_sol.group(1)).strip()
            continue

        # Option matching (supports (a)-(d), (A)-(D), (1)-(4), a)-d), 1.-4., and TCS OCR noise)
        m_opt = None
        if current_q and not in_explanation:
            # First check inline multiple options on same line
            prefix_txt, multi_opts = _extract_inline_options(left_line)
            if multi_opts:
                if prefix_txt and not in_options:
                    current_q["q_text"] = (current_q["q_text"] + " " + prefix_txt).strip()
                in_options = True
                for opt_val in multi_opts:
                    if len(current_q["options"]) < 4:
                        current_q["options"].append(opt_val)
                        current_q["option_ys"].append(item["top"])
                continue

            m_opt = re.match(r"^(?:[X✓✔✗x_#«<¢&£\|\-\s]*)?\(([a-dA-D])\)[\.\:\-\s]*(.+)$", left_line)
            if not m_opt:
                m_opt = re.match(r"^(?:[X✓✔✗x_#«<¢&£\|\-\s]*)?([a-dA-D])[\.\)]\s+(.+)$", left_line)
            if not m_opt:
                m_opt = re.match(r"^(?:[X✓✔✗x_#«<¢&£\|\-\s]*)?\(([1-4])\)[\.\-\:\s]*(.+)$", left_line)
            if not m_opt:
                m_opt = re.match(r"^(?:[X✓✔✗x_#«<¢&£\|\-\s]*)?([1-4])[\.\-\)]\s+(.+)$", left_line)
            # Guard: if 4 options already collected, numbered line starts the next question
            if m_opt and len(current_q["options"]) >= 4:
                m_opt = None

        # Question header matching
        m_q = re.match(r"^(?:[^\w\u0A00-\u0A7F]*(?:Q\.?\s*(?:No\.?)?|Ques\.?|Question|ਪ੍ਰਸ਼ਨ|प्रश्न|[Q&]))[\.\s,:]*(\d{1,4})\b[\.\)\:\-\s]*(.*)$", line, re.I)
        if not m_q and (not current_q or len(current_q["options"]) >= 4 or in_explanation):
            m_q = re.match(r"^(\d{1,4})[\.\)]\s+(.+)$", line)

        if m_q and not m_opt:
            _finalize_current()
            q_num = m_q.group(1)
            q_txt = re.sub(r"^[\.\:\-\s]+", "", m_q.group(2)).strip()

            # Check if same line already contains inline options!
            pre, multi = _extract_inline_options(q_txt)
            opts = []
            opt_ys = []
            if multi:
                q_txt = pre
                opts = multi[:4]
                opt_ys = [item["top"]] * len(opts)

            # Reset passage if question passed its end range
            if active_passage and active_passage["end"] is not None:
                try:
                    if int(q_num) > active_passage["end"]:
                        active_passage = None
                except Exception:
                    pass

            current_q = {
                "page": item["page"],
                "q_top": item["top"],
                "q_num": q_num,
                "q_text": q_txt,
                "options": opts,
                "option_ys": opt_ys,
                "tick_ys": item["tick_ys"],
                "correct_idx": -1,
                "explanation": "",
                "section": current_section,
                "sub_exam": current_group,
                "_raw_q_figs": [],
                "_raw_opt_figs": [],
            }
            in_options = bool(opts)
            in_explanation = False
            continue

        if m_opt and current_q:
            in_options = True
            in_explanation = False
            opt_txt = re.sub(r"[\|\s]+$", "", m_opt.group(2)).strip()
            if len(current_q["options"]) < 4:
                current_q["options"].append(opt_txt)
                current_q["option_ys"].append(item["top"])
            continue

        # Continuation lines
        if current_q:
            if re.match(r"^[\|\s]*[A4][n1][s5]\b", left_line, re.I):
                in_options = True
                continue
            if in_explanation:
                current_q["explanation"] = (current_q["explanation"] + " " + line).strip()
            elif not in_options and not current_q["options"]:
                if not re.match(r"^(Opti|Ques|Chos|Stat|Mark|000)", line, re.I):
                    current_q["q_text"] = (current_q["q_text"] + " " + line).strip()
            elif in_options and current_q["options"] and len(current_q["options"]) <= 4:
                if left_line and not re.match(r"^[X✓✔\W]+$", left_line):
                    current_q["options"][-1] = (current_q["options"][-1] + " " + left_line).strip()

    _finalize_current()

    # Map extracted PDF figures by page and vertical position onto questions/options
    figs_by_page = {pg["page"]: pg.get("figures", []) for pg in pages_data if pg.get("figures")}
    if figs_by_page and questions:
        qs_by_page = {}
        for q in questions:
            qs_by_page.setdefault(q["page"], []).append(q)
        for p_num, figs in figs_by_page.items():
            p_qs = qs_by_page.get(p_num, [])
            if not p_qs:
                continue
            for fig in figs:
                fy = fig["y0"]
                owner = p_qs[0]
                for i, q in enumerate(p_qs):
                    next_y = p_qs[i + 1]["q_top"] if i + 1 < len(p_qs) else 999999
                    if q["q_top"] - 15 <= fy < next_y - 5:
                        owner = q
                        break
                first_opt_y = owner["option_ys"][0] if owner.get("option_ys") else 999999
                if fy >= first_opt_y - 8 and len(owner["_raw_opt_figs"]) < 4:
                    owner["_raw_opt_figs"].append(fig)
                elif not owner["_raw_q_figs"]:
                    owner["_raw_q_figs"].append(fig)

    return questions


def group_questions(questions, base_title, mode="auto", chunk_size=50, min_questions=10):
    """
    Group questions by Shift/Exam or fixed Chunks, enforcing the >= min_questions merge rule.
    Returns list of (group_title, question_list).
    """
    if not questions:
        return []

    distinct_groups = []
    seen = set()
    for q in questions:
        g = q.get("sub_exam")
        if g and g not in seen:
            seen.add(g)
            distinct_groups.append(g)

    resolved_mode = mode
    if mode == "auto":
        if len(distinct_groups) >= 2:
            resolved_mode = "exam_wise"
        elif len(questions) > chunk_size:
            resolved_mode = "chunk"
        else:
            resolved_mode = "single"

    if resolved_mode == "single":
        return [(base_title, questions)]

    if resolved_mode == "chunk":
        groups = []
        for idx, start in enumerate(range(0, len(questions), chunk_size), start=1):
            chunk = questions[start:start + chunk_size]
            if groups and len(chunk) < min_questions:
                # Merge tiny trailing chunk into previous chunk
                groups[-1][1].extend(chunk)
            else:
                groups.append((f"{base_title} Set {idx:02d}", chunk))
        return groups

    # exam_wise / shift_wise grouping
    buckets = {}
    order = []
    for q in questions:
        g_name = q.get("sub_exam") or f"{base_title} General"
        if g_name not in buckets:
            buckets[g_name] = []
            order.append(g_name)
        buckets[g_name].append(q)

    main_groups = []
    combined_pool = []
    for g_name in order:
        qs = buckets[g_name]
        if len(qs) < min_questions and len(questions) >= min_questions:
            combined_pool.extend(qs)
        else:
            main_groups.append((g_name, qs))

    if combined_pool:
        if len(combined_pool) < min_questions and main_groups:
            main_groups[-1][1].extend(combined_pool)
        else:
            main_groups.append((f"{base_title} Combined Papers", combined_pool))

    return main_groups


def _translate_and_format_questions(raw_qs, languages_mode, pos_marks, neg_marks):
    """Apply language rules, cached translation, and Maker-X formatting."""
    target_langs = [x.strip() for x in languages_mode.split("+") if x.strip()]
    want_pa = "pa" in target_langs
    want_en = "en" in target_langs
    want_hi = "hi" in target_langs

    # Pre-split items needing translation for bulk speed
    need_en_to_pa_indices = []
    need_en_to_pa_texts = []
    need_pa_to_en_indices = []
    need_pa_to_en_texts = []

    prepared = []
    for q in raw_qs:
        item = dict(q)
        q_txt = item.get("q_text", "")
        opts = list(item.get("options", []))
        while len(opts) < 4:
            opts.append("")
        opts = opts[:4]
        expl = item.get("explanation", "")
        sec = item.get("section", "General Studies")

        gurmukhi_cnt = len(re.findall(r"[\u0A00-\u0A7F]", q_txt))
        latin_cnt = len(re.findall(r"[A-Za-z]", q_txt))
        is_src_pa = gurmukhi_cnt > latin_cnt
        is_src_hi = has_devanagari(q_txt) and not is_src_pa

        item["_opts4"] = opts
        item["_is_eng_sec"] = is_english_section(sec, q_txt)
        item["_is_pa_sec"] = is_punjabi_section(sec, q_txt)
        item["_is_hi_sec"] = is_hindi_section(sec, q_txt)
        item["_is_src_pa"] = is_src_pa
        item["_is_src_hi"] = is_src_hi
        prepared.append(item)

        if item.get("ai_verified"):
            continue
        if item["_is_eng_sec"] or item["_is_pa_sec"]:
            continue

        if want_pa and not is_src_pa:
            need_en_to_pa_indices.append(len(prepared) - 1)
            need_en_to_pa_texts.extend([q_txt] + opts + [expl])
        if want_en and is_src_pa:
            need_pa_to_en_indices.append(len(prepared) - 1)
            need_pa_to_en_texts.extend([q_txt] + opts + [expl])

    pa_translations = translate_bundle(need_en_to_pa_texts, target_lang="pa", source_lang="auto") if need_en_to_pa_texts else []
    en_translations = translate_bundle(need_pa_to_en_texts, target_lang="en", source_lang="pa") if need_pa_to_en_texts else []

    pa_cursor = 0
    en_cursor = 0
    if need_en_to_pa_texts:
        for idx in need_en_to_pa_indices:
            blk = pa_translations[pa_cursor:pa_cursor + 6]
            pa_cursor += 6
            prepared[idx]["q_pa"] = blk[0]
            prepared[idx]["opts_pa"] = blk[1:5]
            prepared[idx]["expl_pa"] = blk[5] if len(blk) > 5 else ""

    if need_pa_to_en_texts:
        for idx in need_pa_to_en_indices:
            blk = en_translations[en_cursor:en_cursor + 6]
            en_cursor += 6
            prepared[idx]["q_en"] = blk[0]
            prepared[idx]["opts_en"] = blk[1:5]
            prepared[idx]["expl_en"] = blk[5] if len(blk) > 5 else ""

    save_cache()

    formatted = []
    flagged = []
    for num, item in enumerate(prepared, start=1):
        opts_orig = item["_opts4"]
        q_orig = item.get("q_text", "")
        expl_orig = item.get("explanation", "")
        sec = item.get("section", "General Studies")

        c_idx = item.get("correct_idx", -1)
        if not isinstance(c_idx, int) or c_idx < 0 or c_idx > 3:
            flagged.append({
                "questionNumber": num,
                "page": item.get("page"),
                "reason": "missing_or_invalid_answer_key",
                "q_text": q_orig[:160],
            })
        if any(not str(o).strip() for o in opts_orig):
            flagged.append({
                "questionNumber": num,
                "page": item.get("page"),
                "reason": "fewer_than_4_options",
                "q_text": q_orig[:160],
            })

        c_letter = IDX_TO_LETTER[c_idx] if 0 <= c_idx <= 3 else "?"

        if item["_is_eng_sec"]:
            q_en = item.get("q_en") or q_orig
            opts_en = item.get("opts_en") or opts_orig
            expl_en = item.get("expl_en") or expl_orig
            q_final = q_en
            opts_final = opts_en
            text_by_lang = {"en": q_en}
            opts_by_lang = {"en": opts_en}
            expl_by_lang = {"en": expl_en}
            expl_final = expl_en
        elif item["_is_pa_sec"] or languages_mode == "pa":
            q_pa = item.get("q_pa") or q_orig
            opts_pa = item.get("opts_pa") or opts_orig
            expl_pa = item.get("expl_pa") or expl_orig
            q_final = q_pa
            opts_final = opts_pa
            text_by_lang = {"pa": q_pa}
            opts_by_lang = {"pa": opts_pa}
            expl_by_lang = {"pa": expl_pa}
            expl_final = expl_pa
        elif want_pa and want_en:
            q_en = item.get("q_en") or ("" if item["_is_src_pa"] else q_orig) or q_orig
            q_pa = item.get("q_pa") or (q_orig if item["_is_src_pa"] else q_en)
            opts_en = item.get("opts_en") or opts_orig
            opts_pa = item.get("opts_pa") or opts_orig
            expl_en = item.get("expl_en") or expl_orig
            expl_pa = item.get("expl_pa") or expl_orig

            # Guard zero Devanagari in Punjabi fields
            if has_devanagari(q_pa):
                q_pa = translate_bundle([q_en], target_lang="pa", source_lang="en")[0]
            if any(has_devanagari(o) for o in opts_pa):
                opts_pa = translate_bundle(opts_en, target_lang="pa", source_lang="en")

            if q_pa == q_en and len(re.findall(r"[A-Za-z]", q_en)) >= 15 and not re.search(r"[\u0A00-\u0A7F]", q_pa):
                flagged.append({
                    "questionNumber": num,
                    "page": item.get("page"),
                    "reason": "untranslated_punjabi_fallback",
                    "q_text": q_orig[:160],
                })

            q_final = f"{q_pa} / {q_en}" if q_pa != q_en else q_en
            opts_final = [f"{pa} / {en}" if pa != en else en for pa, en in zip(opts_pa, opts_en)]
            expl_final = f"{expl_pa} / {expl_en}".strip(" /") if (expl_pa and expl_en and expl_pa != expl_en) else (expl_en or expl_pa)
            text_by_lang = {"pa": q_pa, "en": q_en}
            opts_by_lang = {"pa": opts_pa, "en": opts_en}
            expl_by_lang = {"pa": expl_pa, "en": expl_en}
        elif want_hi and want_en:
            q_en = item.get("q_en") or q_orig
            q_hi = item.get("q_hi") or (q_orig if item["_is_src_hi"] else q_en)
            opts_en = item.get("opts_en") or opts_orig
            opts_hi = item.get("opts_hi") or opts_orig
            q_final = q_en
            opts_final = opts_en
            expl_final = expl_orig
            text_by_lang = {"en": q_en, "hi": q_hi}
            opts_by_lang = {"en": opts_en, "hi": opts_hi}
            expl_by_lang = {"en": expl_orig, "hi": expl_orig}
        else:
            q_en = item.get("q_en") or q_orig
            opts_en = item.get("opts_en") or opts_orig
            q_final = q_en
            opts_final = opts_en
            expl_final = expl_orig
            text_by_lang = {"en": q_en}
            opts_by_lang = {"en": opts_en}
            expl_by_lang = {"en": expl_orig}

        formatted.append({
            "questionNumber": num,
            "questionText": q_final,
            "textByLang": text_by_lang,
            "options": opts_final,
            "optionsByLang": opts_by_lang,
            "correctAnswerIndex": c_idx,
            "correctAnswerLetter": c_letter,
            "explanation": expl_final,
            "explanationByLang": expl_by_lang,
            "section": sec,
            "subject": sec,
            "positiveMarks": pos_marks,
            "negativeMarks": neg_marks,
            "imageUrl": item.get("imageUrl", ""),
            "optionImages": item.get("optionImages", []),
            "explanationImageUrl": item.get("explanationImageUrl", ""),
        })

    return formatted, flagged


def _upload_question_figures(raw_questions, folder_slug, upload_mode="auto"):
    """Upload genuine extracted question/option figures to Cloudinary in parallel."""
    if upload_mode == "none" or not cloud_ready():
        return 0

    jobs = []
    for q_idx, q in enumerate(raw_questions):
        q_figs = q.get("_raw_q_figs") or []
        opt_figs = q.get("_raw_opt_figs") or []
        if q_figs:
            jobs.append((q_idx, "q", 0, q_figs[0]))
        if opt_figs:
            for oi, fig in enumerate(opt_figs[:4]):
                jobs.append((q_idx, "opt", oi, fig))

    if not jobs:
        return 0

    print(f"☁️ Uploading {len(jobs)} extracted diagram(s) to Cloudinary...", flush=True)
    uploaded_count = 0

    def _do_upload(job):
        q_idx, kind, oi, fig = job
        ext = fig.get("ext", "png")
        fname = f"{folder_slug}_q{q_idx+1}_{kind}{oi}.{ext}"
        url = upload_bytes(fig["bytes"], filename=fname, folder=f"ace_exams_v2/{folder_slug}")
        return q_idx, kind, oi, url

    with ThreadPoolExecutor(max_workers=6) as pool:
        for q_idx, kind, oi, url in pool.map(_do_upload, jobs):
            if not url:
                continue
            uploaded_count += 1
            if kind == "q":
                raw_questions[q_idx]["imageUrl"] = url
            elif kind == "opt":
                cur = raw_questions[q_idx].setdefault("optionImages", ["", "", "", ""])
                while len(cur) < 4:
                    cur.append("")
                cur[oi] = url

    # Normalize optionImages: [] if all empty
    for q in raw_questions:
        o_imgs = q.get("optionImages")
        if o_imgs and not any(o_imgs):
            q["optionImages"] = []

    print(f"✅ Hosted {uploaded_count}/{len(jobs)} diagram(s) on Cloudinary.", flush=True)
    return uploaded_count


def run_factory(args):
    try:
        subprocess.run(["termux-wake-lock"], check=False)
    except Exception:
        pass

    pdf_path = os.path.abspath(args.pdf)
    if not os.path.isfile(pdf_path):
        print(f"❌ PDF not found: {pdf_path}")
        sys.exit(1)

    pdf_stem = os.path.splitext(os.path.basename(pdf_path))[0]
    clean_stem = re.sub(r"\s+", " ", pdf_stem).strip()
    out_root = args.out_dir or get_final_json_dir()
    pdf_folder_name = args.folder_name or _slugify(clean_stem)
    dest_dir = ensure_dir(os.path.join(out_root, pdf_folder_name))

    print(f"📄 Inspecting & extracting: {pdf_path}")
    pages_data, extract_stats = extract_pdf_pages(
        pdf_path,
        ocr_lang=args.ocr_lang,
        force_ocr=args.force_ocr,
        max_pages=args.max_pages,
        extract_figures=(args.upload_images != "none"),
    )
    print(f"📊 Extraction summary: {extract_stats}")

    raw_questions = parse_pages_to_questions(pages_data)
    print(f"🧩 Parsed {len(raw_questions)} raw questions")
    if not raw_questions:
        print("⚠️ Zero questions could be parsed from PDF.")
        sys.exit(2)

    _upload_question_figures(raw_questions, pdf_folder_name, upload_mode=args.upload_images)

    langs_list = [x.strip() for x in args.languages.split("+") if x.strip()]
    if args.verify_ai or os.environ.get("GEMINI_API_KEY"):
        raw_questions, ai_used = verify_questions_with_ai(raw_questions, target_langs=langs_list)
        if ai_used:
            print("✅ Parallel Gemini AI Verification completed.")

    groups = group_questions(
        raw_questions,
        base_title=clean_stem,
        mode=args.mode,
        chunk_size=args.chunk_size,
        min_questions=args.min_questions,
    )
    print(f"🗂️ Grouped into {len(groups)} test(s) (mode={args.mode}, min_questions={args.min_questions})")

    ledger = load_ledger()
    review_items = []
    created_files = []

    for idx, (grp_title, grp_qs) in enumerate(groups, start=1):
        formatted_qs, flagged = _translate_and_format_questions(
            grp_qs,
            languages_mode=args.languages,
            pos_marks=args.pos_marks,
            neg_marks=args.neg_marks,
        )
        fname = f"{idx:02d}_{_slugify(grp_title)[:60]}.json"
        out_path = os.path.join(dest_dir, fname)
        folder_path = args.folder_path or f"Competitive / Government & Competitive Exams / {pdf_folder_name}"

        actual_langs = []
        for l_code in langs_list:
            if any(l_code in (fq.get("textByLang") or {}) for fq in formatted_qs):
                actual_langs.append(l_code)
        if not actual_langs:
            actual_langs = langs_list

        test_json = {
            "title": grp_title,
            "testType": args.test_type,
            "folderPath": folder_path,
            "totalQuestions": len(formatted_qs),
            "durationMinutes": max(15, round(len(formatted_qs) * 1.0)),
            "totalMarks": round(len(formatted_qs) * args.pos_marks, 2),
            "positiveMarks": args.pos_marks,
            "negativeMarks": args.neg_marks,
            "languages": actual_langs,
            "questions": formatted_qs,
        }
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(test_json, f, indent=2, ensure_ascii=False)

        created_files.append(out_path)
        for fl in flagged:
            fl["file"] = fname
            review_items.append(fl)

        ledger.setdefault("tests", {})[f"{pdf_folder_name}/{fname}"] = {
            "title": grp_title,
            "category": pdf_folder_name,
            "test_type": args.test_type,
            "folder_path": folder_path,
            "total_questions": len(formatted_qs),
            "output_json": out_path,
            "status": "NEEDS_REVIEW" if flagged else "READY_FOR_UPLOAD",
        }
        print(f"  ✅ Saved {fname} ({len(formatted_qs)} Qs, flagged={len(flagged)})")

    save_ledger(ledger)
    update_folder_guide(out_root)

    review_path = os.path.join(dest_dir, "needs_review.json")
    with open(review_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "pdf": os.path.basename(pdf_path),
                "total_flagged": len(review_items),
                "items": review_items,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )

    audit_directory(dest_dir, min_questions=args.min_questions, enforce_min_questions=(args.mode != "single"))

    try:
        subprocess.run(["termux-wake-unlock"], check=False)
    except Exception:
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Universal PDF-to-Test Maker-X Factory")
    ap.add_argument("--pdf", required=True, help="Path to input PDF")
    ap.add_argument("--mode", default="auto", choices=["auto", "shift_wise", "exam_wise", "chunk", "single"])
    ap.add_argument("--chunk-size", type=int, default=50)
    ap.add_argument("--min-questions", type=int, default=10)
    ap.add_argument("--languages", default="pa+en", help="e.g. pa+en, en, en+hi, pa")
    ap.add_argument("--ocr-lang", default="auto", help="Tesseract lang: auto, pan+eng, eng, hin+eng")
    ap.add_argument("--force-ocr", action="store_true")
    ap.add_argument("--max-pages", type=int, default=None)
    ap.add_argument("--test-type", default="Previous Year Paper")
    ap.add_argument("--folder-name", default=None)
    ap.add_argument("--folder-path", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--pos-marks", type=float, default=1.0)
    ap.add_argument("--neg-marks", type=float, default=0.25)
    ap.add_argument("--upload-images", default="auto", choices=["auto", "none"], help="Upload extracted diagrams to Cloudinary (auto or none)")
    ap.add_argument("--verify-ai", action="store_true")
    run_factory(ap.parse_args())
