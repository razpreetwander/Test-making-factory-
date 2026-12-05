#!/usr/bin/env python3
import json
import re
import html
import os
import sys

# Add parent directory for imports
sys.path.insert(0, os.path.dirname(__file__))
from cloudinary_uploader import batch_upload, get_cached_url
from punjabi_translator import translate_bundle, is_english_section, is_hindi_section, save_cache as save_pa_cache

def convert_sup_and_sub(text):
    if not text:
        return ""
    sup_map = {
        "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
        "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
        "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽", ")": "⁾",
        "/": "/", "n": "ⁿ", "i": "ⁱ", "x": "ˣ", "y": "ʸ",
        "m": "ᵐ", "a": "ᵃ", "b": "ᵇ"
    }
    sub_map = {
        "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄",
        "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉",
        "+": "₊", "-": "₋", "=": "₌", "(": "₍", ")": "₎",
        "a": "ₐ", "e": "ₑ", "i": "ᵢ", "o": "ₒ", "x": "ₓ"
    }

    def rep_sup(m):
        inner = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        return "".join(sup_map.get(ch, ch) for ch in inner)

    def rep_sub(m):
        inner = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        return "".join(sub_map.get(ch, ch) for ch in inner)

    text = re.sub(r"<sup[^>]*>([\s\S]*?)</sup>", rep_sup, text, flags=re.I)
    text = re.sub(r"<sub[^>]*>([\s\S]*?)</sub>", rep_sub, text, flags=re.I)
    return text

def convert_tables_to_text(text):
    if not text or "<table" not in text.lower():
        return text

    def rep_table(m):
        table_html = m.group(0)
        rows = re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", table_html, re.I)
        grid = []
        for r in rows:
            cells = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", r, re.I)
            clean_cells = [re.sub(r"<[^>]+>", "", c).strip() for c in cells]
            if any(clean_cells):
                grid.append(clean_cells)

        if not grid:
            return ""

        max_cols = max(len(r) for r in grid)
        for r in grid:
            while len(r) < max_cols:
                r.append("")

        col_widths = [0] * max_cols
        for row in grid:
            for i, val in enumerate(row):
                col_widths[i] = max(col_widths[i], len(val))

        lines = ["\n"]
        for row in grid:
            padded = [val.ljust(col_widths[i]) for i, val in enumerate(row)]
            lines.append("| " + " | ".join(padded) + " |")
        lines.append("\n")
        return "\n".join(lines)

    return re.sub(r"<table[^>]*>[\s\S]*?</table>", rep_table, text, flags=re.I)

def clean_and_format_text(raw_text):
    if not raw_text:
        return ""
    t = str(raw_text)

    # 1. Convert tables to clean formatted text before stripping tags
    t = convert_tables_to_text(t)

    # 2. Convert <sup> and <sub> to unicode superscripts/subscripts
    t = convert_sup_and_sub(t)

    # 3. Replace tiny degree symbol images with actual '°'
    t = re.sub(r"""<img[^>]+src=\\?[\x27\x22][^\\\x27\x22]*65129b8454d17d9f\.gif\\?[\x27\x22][^>]*>""", "°", t, flags=re.I)

    # 4. Replace blurry formula/number GIF with clean text
    t = re.sub(r"""<img[^>]+src=\\?[\x27\x22][^\\\x27\x22]*f6bac62cde25c9d3\.gif\\?[\x27\x22][^>]*>""", "(cot θ + tan θ = m) and (1/cos θ – cos θ = n)", t, flags=re.I)
    t = re.sub(r"""<img[^>]+src=\\?[\x27\x22][^\\\x27\x22]*1082cad2462f1151\.gif\\?[\x27\x22][^>]*>""", "1¼,  2½,  5½,  3¼,  2½", t, flags=re.I)

    # 5. Strip <style> tags and their contents
    t = re.sub(r"<style[^>]*>[\s\S]*?</style>", "", t, flags=re.I)

    # 6. Break line tags
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</p>", "\n", t, flags=re.I)
    t = re.sub(r"</div>", "\n", t, flags=re.I)

    # 7. Strip any remaining HTML tags except <img>
    t = re.sub(r"<(?!\/?img\b)[^>]+>", "", t)

    # 8. Unescape HTML entities
    t = html.unescape(t)

    # 9. Strip <img> tags from text string
    t = re.sub(r"<img[^>]*>", "", t, flags=re.I)

    # 10. Decode double/triple escaped \r, \n, \\r, \\n
    t = re.sub(r"\\+[rn]", "\n", t)
    t = t.replace("\r\n", "\n").replace("\r", "\n")

    # 11. Decode escaped quotes (\', \", \‘, \’)
    t = re.sub(r"\\+([\x27\x22\u2018\u2019\u201C\u201D])", r"\1", t)

    # 12. Decode escaped math operators (\+, \-, \÷, \*, \/, \<, \>)
    t = re.sub(r"\\+([+\-÷x*<>=/])", r"\1", t)

    # 13. Strip any remaining stray backslashes
    t = re.sub(r"\\+", "", t)

    # 14. Clean excessive whitespace and leading numbering
    t = re.sub(r"^\s*(?:Q\s*)?\d+[\.\)\-:]\s*", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n\n", t)
    return t.strip()

def pick_diagram_image(raw_text):
    if not raw_text:
        return ""
    all_imgs = re.findall(r"<img[^>]+src=\\?[\x27\x22]([^\\\x27\x22]+)\\?[\x27\x22][^>]*>", raw_text, flags=re.I)
    valid_diagrams = []
    for u in all_imgs:
        clean_u = u.strip()
        # Skip inline symbol GIFs like degree
        if "65129b8454d17d9f.gif" in clean_u:
            continue
        # Skip small formula GIFs
        if "f6bac62cde25c9d3.gif" in clean_u or "1082cad2462f1151.gif" in clean_u:
            continue
        valid_diagrams.append(clean_u)

    if valid_diagrams:
        for u in valid_diagrams:
            if u.lower().endswith(".png") or u.lower().endswith(".jpg") or u.lower().endswith(".jpeg"):
                return get_cached_url(u)
        return get_cached_url(valid_diagrams[0])
    return ""

def detect_category(title, content, filename, caption=""):
    combined = f"{title} {filename} {caption} {content[:1000]}".lower()
    if "ssc gd" in combined or "gd constable" in combined or "_gd_" in combined:
        return "SSC_GD_Constable"
    if "ssc chsl" in combined or "chsl" in combined:
        return "SSC_CHSL"
    if "ssc cgl" in combined or "cgl mains" in combined or "mains" in combined:
        return "SSC_CGL_Mains"
    if "ssc mts" in combined or "mts" in combined:
        return "SSC_MTS"
    if "ssc cpo" in combined or "cpo" in combined:
        return "SSC_CPO"
    if "railway" in combined or "rrb" in combined or "ntpc" in combined or "group d" in combined or "alp" in combined:
        return "Railway_RRB"
    if "delhi police" in combined or "police" in combined or "up police" in combined:
        return "Police_Exams"
    if "sbipopre" in combined or "sbi po" in combined or "ibps" in combined or "banking" in combined or "clerk" in combined:
        return "Banking_SBI_PO"
    if "super olive" in combined or "maths" in combined or "arithmetic" in combined or "quant" in combined:
        return "Subject_Wise_Maths"
    if "reasoning" in combined or "mental ability" in combined:
        return "Reasoning_Sectional"
    if "ssc" in combined:
        return "SSC_CGL_Mains"
    return "General"

def extract_title_from_caption(caption, filename):
    if caption:
        m_test = re.search(r"Test:\s*([^\n\r]+)", caption)
        m_cat = re.search(r"Category:\s*([^\n\r]+)", caption)
        if m_cat and m_test:
            cat_str = re.sub(r"Mock Test Series.*", "", m_cat.group(1)).strip()
            return f"{cat_str} - {m_test.group(1).strip()}"
        if m_test:
            return m_test.group(1).strip()
        if m_cat:
            return m_cat.group(1).strip()
    return filename.replace(".html", "").replace("@", "").replace("_", " ").strip()

def get_question_section(category, q_num, total_qs, filename="", html_sections=None):
    # 1. If HTML explicitly specifies sections with start and end ranges
    if html_sections:
        idx_0 = q_num - 1
        for s in html_sections:
            if isinstance(s, dict):
                start = s.get("start", -1)
                end = s.get("end", -1)
                name = s.get("name") or s.get("sectionName") or s.get("title")
                if name and start <= idx_0 <= end:
                    return name.title()

    fn = filename.lower()
    cat = (category or "").lower()

    if "computer" in fn or "computer" in cat:
        return "Computer Knowledge"
    if "maths" in fn or "quant" in fn:
        return "Quantitative Aptitude"
    if "reasoning" in fn or "mental" in fn:
        return "General Intelligence & Reasoning"
    if "hindi" in fn and ("sectional" in fn or "mock" in fn):
        return "General Hindi"
    if "english" in fn and ("sectional" in fn or "mock" in fn):
        return "English Language"
    if any(k in fn for k in ["gk", "general awareness", "current affairs", "general knowledge"]):
        return "General Awareness"

    # SSC CGL Tier 2 (130 Questions Pattern)
    if total_qs == 130 or (total_qs >= 120 and ("tier 2" in fn or "t-2" in fn)):
        if q_num <= 30:
            return "Mathematical Abilities"
        elif q_num <= 60:
            return "Reasoning & General Intelligence"
        elif q_num <= 105:
            return "English Language & Comprehension" if "-en" in fn else "English Language"
        else:
            return "General Awareness"

    # SSC CGL Tier 2 with Computer (150 Questions Pattern)
    if total_qs == 150:
        if q_num <= 30:
            return "Mathematical Abilities"
        elif q_num <= 60:
            return "Reasoning & General Intelligence"
        elif q_num <= 105:
            return "English Language & Comprehension"
        elif q_num <= 130:
            return "General Awareness"
        else:
            return "Computer Knowledge"

    # Banking 100 Qs (SBI PO / IBPS)
    if total_qs == 100 and ("banking" in cat or "sbi" in fn or "ibps" in fn):
        if q_num <= 30:
            return "English Language"
        elif q_num <= 65:
            return "Quantitative Aptitude"
        else:
            return "Reasoning Ability"

    # SSC 100 Qs (CGL / CHSL / Full Mock)
    if total_qs == 100:
        if q_num <= 25:
            return "General Intelligence & Reasoning"
        elif q_num <= 50:
            return "General Awareness"
        elif q_num <= 75:
            return "Quantitative Aptitude"
        else:
            return "English Comprehension" if "-en" in fn else "General Hindi"

    # SSC GD 80 Qs (New 2024 Pattern)
    if total_qs == 80:
        if q_num <= 20:
            return "General Intelligence & Reasoning"
        elif q_num <= 40:
            return "General Knowledge & General Awareness"
        elif q_num <= 60:
            return "Elementary Mathematics"
        else:
            return "English Language" if "-en" in fn else "General Hindi"

    # SSC Mains 30 Qs Sectionals
    if total_qs <= 35 and "reasoning" in cat:
        return "General Intelligence & Reasoning"
    if total_qs <= 35 and ("math" in cat or "quant" in fn):
        return "Quantitative Aptitude"

    return "General Knowledge"

def is_photo_only_test(file_path):
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as fp:
            c = fp.read()
        if "d2bps9p1kiy4ka.cloudfront.net" in c:
            return True
        m_img_qs = re.findall(r'"question":\s*"<img[^>]+>', c)
        if len(m_img_qs) >= 5:
            return True
    except Exception:
        pass
    return False

def parse_html_test(file_path, caption="", add_punjabi=True):
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    filename = os.path.basename(file_path)
    title_match = re.search(r"<title>(.*?)</title>", content, re.I)
    page_title = title_match.group(1).strip() if title_match else filename.replace(".html", "")

    category = detect_category(page_title, content, filename, caption)
    test_title = extract_title_from_caption(caption, filename)

    # Extract explicit sections if defined in HTML
    html_sections = []
    m_sec = re.search(r"this\.sections\s*=\s*(\[[\s\S]*?\]);", content)
    if m_sec:
        try:
            s_clean = re.sub(r",\s*([\]}])", r"\1", m_sec.group(1).strip())
            html_sections = json.loads(s_clean)
        except Exception:
            pass

    # Gather only real diagrams for batch upload
    all_imgs = re.findall(r"<img[^>]+src=\\?[\x27\x22]([^\\\x27\x22]+)\\?[\x27\x22]", content)
    diagram_imgs = [u for u in all_imgs if not "65129b8454d17d9f.gif" in u and not "f6bac62cde25c9d3.gif" in u and not "1082cad2462f1151.gif" in u]
    batch_upload(diagram_imgs)

    parsed_questions = []
    duration_mins = 60 if ("SBI" in category or "SSC_GD" in category) else 30
    pos_marks = 2.0
    neg_marks = 0.5

    # Pattern A: questions.push(...)
    push_blocks = re.findall(r"questions\.push\((\{[\s\S]*?\n\s*\})\);", content)
    if push_blocks:
        total_qs = len(push_blocks)
        if not test_title or test_title == filename.replace(".html", ""):
            test_title = filename.replace(".html", "").replace("@", "").replace("_", " ").strip()
            if "reasoning" in content.lower():
                test_title = "Reasoning Mock Test - Practice Set"

        for idx, block in enumerate(push_blocks, start=1):
            m_en = re.search(r"question_en:\s*[\x27\x22]([\s\S]*?)[\x27\x22],\s*question_hi:", block)
            m_hi = re.search(r"question_hi:\s*[\x27\x22]([\s\S]*?)[\x27\x22],\s*options_en:", block)
            m_opt_en = re.search(r"options_en:\s*(\[[\s\S]*?\]),\s*options_hi:", block)
            m_opt_hi = re.search(r"options_hi:\s*(\[[\s\S]*?\]),\s*solution_en:", block)
            m_sol_en = re.search(r"solution_en:\s*[\x27\x22]([\s\S]*?)[\x27\x22],\s*solution_hi:", block)
            m_sol_hi = re.search(r"solution_hi:\s*[\x27\x22]([\s\S]*?)[\x27\x22],\s*correct:", block)
            m_corr = re.search(r"correct:\s*[\x27\x22]([a-dA-D1-4])[\x27\x22]", block)
            m_pos = re.search(r"pos_marks:\s*([0-9\.]+)", block)
            m_neg = re.search(r"neg_marks:\s*([0-9\.]+)", block)

            raw_q_en = m_en.group(1) if m_en else ""
            raw_q_hi = m_hi.group(1) if m_hi else ""
            raw_sol_en = m_sol_en.group(1) if m_sol_en else ""
            raw_sol_hi = m_sol_hi.group(1) if m_sol_hi else ""

            q_img = pick_diagram_image(raw_q_en) or pick_diagram_image(raw_q_hi)
            sol_img = pick_diagram_image(raw_sol_en) or pick_diagram_image(raw_sol_hi)

            def parse_opts(opts_str):
                if not opts_str:
                    return []
                opts_clean = re.sub(r",\s*([\]])", r"\1", opts_str)
                try:
                    return json.loads(opts_clean)
                except Exception:
                    return re.findall(r"[\x27\x22]([\s\S]*?)[\x27\x22]", opts_str)

            list_en = parse_opts(m_opt_en.group(1)) if m_opt_en else []
            list_hi = parse_opts(m_opt_hi.group(1)) if m_opt_hi else []

            # Extract option diagrams if options are figures
            opt_imgs_en = [pick_diagram_image(o) for o in list_en]
            opt_imgs_hi = [pick_diagram_image(o) for o in list_hi]
            final_opt_images = opt_imgs_en if any(opt_imgs_en) else opt_imgs_hi

            clean_opts_en = []
            for i, o in enumerate(list_en):
                txt = clean_and_format_text(o)
                if not txt:
                    txt = f"({chr(65+i)})"
                clean_opts_en.append(txt)

            clean_opts_hi = []
            for i, o in enumerate(list_hi):
                txt = clean_and_format_text(o)
                if not txt:
                    txt = f"({chr(65+i)})"
                clean_opts_hi.append(txt)

            corr_char = (m_corr.group(1) if m_corr else "a").strip().upper()
            letter_to_idx = {"A": 0, "B": 1, "C": 2, "D": 3, "1": 0, "2": 1, "3": 2, "4": 3}
            ans_idx = letter_to_idx.get(corr_char, 0)
            ans_letter = ["A", "B", "C", "D"][ans_idx]

            if m_pos:
                pos_marks = float(m_pos.group(1))
            if m_neg:
                neg_marks = float(m_neg.group(1))

            clean_en_text = clean_and_format_text(raw_q_en)
            clean_hi_text = clean_and_format_text(raw_q_hi)

            if not clean_en_text and q_img:
                clean_en_text = f"Question {idx}"
            if not clean_hi_text and q_img:
                clean_hi_text = f"प्रश्न {idx}"

            final_q_text = clean_hi_text if clean_hi_text else clean_en_text
            final_opts = clean_opts_hi if any(clean_opts_hi) else clean_opts_en
            while len(final_opts) < 4:
                final_opts.append(f"({chr(65+len(final_opts))})")

            clean_en_sol = clean_and_format_text(raw_sol_en)
            clean_hi_sol = clean_and_format_text(raw_sol_hi)

            sec = get_question_section(category, idx, total_qs, filename, html_sections=html_sections)

            # Punjabi translation
            pa_q = ""
            pa_opts = []
            pa_sol = ""
            if add_punjabi:
                if is_english_section(sec, clean_en_text):
                    pa_q = clean_en_text
                    pa_opts = clean_opts_en[:4]
                    pa_sol = clean_en_sol
                elif is_hindi_section(sec, clean_hi_text):
                    pa_q = clean_hi_text
                    pa_opts = clean_opts_hi[:4]
                    pa_sol = clean_hi_sol
                else:
                    src_q = clean_hi_text if clean_hi_text else clean_en_text
                    src_l = "hi" if clean_hi_text else "en"
                    to_bundle = [src_q] + final_opts[:4] + [clean_hi_sol if clean_hi_sol else clean_en_sol]
                    trans = translate_bundle(to_bundle, target_lang="pa", source_lang=src_l)
                    pa_q = trans[0]
                    pa_opts = trans[1:5]
                    pa_sol = trans[5] if len(trans) > 5 else ""

            text_by_lang = {}
            if clean_en_text: text_by_lang["en"] = clean_en_text
            if clean_hi_text: text_by_lang["hi"] = clean_hi_text
            if pa_q: text_by_lang["pa"] = pa_q

            opts_by_lang = {}
            if clean_opts_en: opts_by_lang["en"] = clean_opts_en[:4]
            if clean_opts_hi: opts_by_lang["hi"] = clean_opts_hi[:4]
            if pa_opts: opts_by_lang["pa"] = pa_opts[:4]

            exp_by_lang = {}
            if clean_en_sol: exp_by_lang["en"] = clean_en_sol
            if clean_hi_sol: exp_by_lang["hi"] = clean_hi_sol
            if pa_sol: exp_by_lang["pa"] = pa_sol

            parsed_questions.append({
                "questionNumber": idx,
                "questionText": final_q_text,
                "textByLang": text_by_lang,
                "options": final_opts[:4],
                "optionsByLang": opts_by_lang,
                "correctAnswerIndex": ans_idx,
                "correctAnswerLetter": ans_letter,
                "explanation": clean_hi_sol if clean_hi_sol else clean_en_sol,
                "explanationByLang": exp_by_lang,
                "section": sec,
                "subject": sec,
                "positiveMarks": pos_marks,
                "negativeMarks": neg_marks,
                "imageUrl": q_img,
                "optionImages": final_opt_images[:4] if any(final_opt_images) else [],
                "explanationImageUrl": sol_img
            })

    # Pattern B: this.qs = [...]
    else:
        m_qs = re.search(r"this\.qs\s*=\s*(\[)", content)
        if m_qs:
            start_idx = m_qs.start(1)
            raw_qs = []
            try:
                decoder = json.JSONDecoder()
                raw_qs, _ = decoder.raw_decode(content[start_idx:])
            except Exception:
                m_fallback = re.search(r"this\.qs\s*=\s*(\[[\s\S]*?\]);", content)
                if m_fallback:
                    s = re.sub(r",\s*([\]}])", r"\1", m_fallback.group(1).strip())
                    raw_qs = json.loads(s)

            total_qs = len(raw_qs)
            for idx, q in enumerate(raw_qs, start=1):
                raw_q = q.get("question", "")
                raw_sol = q.get("solution", "")
                raw_opts = q.get("options", [])
                ans_idx = int(q.get("correct_option_id", 0))
                ans_idx = max(0, min(3, ans_idx))
                ans_letter = ["A", "B", "C", "D"][ans_idx]

                q_img = pick_diagram_image(raw_q)
                sol_img = pick_diagram_image(raw_sol)

                # Option images
                opt_images = [pick_diagram_image(o) for o in raw_opts]

                # Check for bilingual spans (eqt and hqt)
                has_bilingual = 'class="eqt"' in raw_q or "class='eqt'" in raw_q
                clean_en_q = ""
                clean_hi_q = ""
                clean_opts_en = []
                clean_opts_hi = []

                if has_bilingual:
                    m_eqt = re.search(r'<span class=[\x27"]eqt[\x27"]>([\s\S]*?)</span>', raw_q)
                    m_hqt = re.search(r'<span class=[\x27"]hqt[\x27"][^>]*>([\s\S]*?)</span>', raw_q)
                    clean_en_q = clean_and_format_text(m_eqt.group(1)) if m_eqt else ""
                    clean_hi_q = clean_and_format_text(m_hqt.group(1)) if m_hqt else ""
                    clean_q = clean_hi_q if clean_hi_q else clean_en_q

                    for i, o in enumerate(raw_opts):
                        oe = re.search(r'<span class=[\x27"]eqt[\x27"]>([\s\S]*?)</span>', o)
                        oh = re.search(r'<span class=[\x27"]hqt[\x27"][^>]*>([\s\S]*?)</span>', o)
                        te = clean_and_format_text(oe.group(1)) if oe else clean_and_format_text(o)
                        th = clean_and_format_text(oh.group(1)) if oh else clean_and_format_text(o)
                        clean_opts_en.append(te or f"({chr(65+i)})")
                        clean_opts_hi.append(th or f"({chr(65+i)})")
                    clean_opts = clean_opts_hi if any(clean_opts_hi) else clean_opts_en
                else:
                    clean_opts = []
                    for i, o in enumerate(raw_opts):
                        txt = clean_and_format_text(o)
                        if not txt:
                            txt = f"({chr(65+i)})"
                        clean_opts.append(txt)

                    clean_q = clean_and_format_text(raw_q)

                while len(clean_opts) < 4:
                    clean_opts.append(f"({chr(65+len(clean_opts))})")
                if clean_opts_en:
                    while len(clean_opts_en) < 4: clean_opts_en.append(f"({chr(65+len(clean_opts_en))})")
                if clean_opts_hi:
                    while len(clean_opts_hi) < 4: clean_opts_hi.append(f"({chr(65+len(clean_opts_hi))})")

                if not clean_q and q_img:
                    clean_q = f"Question {idx}"
                clean_sol = clean_and_format_text(raw_sol)

                sec = get_question_section(category, idx, total_qs, filename, html_sections=html_sections)

                # Detect if text is Hindi or English
                is_hi = bool(re.search(r"[\u0900-\u097F]", clean_q))

                # Punjabi translation
                pa_q = ""
                pa_opts = []
                pa_sol = ""
                if add_punjabi:
                    if is_english_section(sec, clean_q):
                        pa_q = clean_q
                        pa_opts = clean_opts[:4]
                        pa_sol = clean_sol
                    elif is_hindi_section(sec, clean_q):
                        pa_q = clean_q
                        pa_opts = clean_opts[:4]
                        pa_sol = clean_sol
                    else:
                        src_l = "hi" if is_hi else "en"
                        to_bundle = [clean_q] + clean_opts[:4] + [clean_sol]
                        trans = translate_bundle(to_bundle, target_lang="pa", source_lang=src_l)
                        pa_q = trans[0]
                        pa_opts = trans[1:5]
                        pa_sol = trans[5] if len(trans) > 5 else ""

                text_by_lang = {}
                if clean_en_q: text_by_lang["en"] = clean_en_q
                if clean_hi_q: text_by_lang["hi"] = clean_hi_q
                if not clean_en_q and not clean_hi_q:
                    if is_hi:
                        text_by_lang["hi"] = clean_q
                    else:
                        text_by_lang["en"] = clean_q
                if pa_q: text_by_lang["pa"] = pa_q

                opts_by_lang = {}
                if clean_opts_en: opts_by_lang["en"] = clean_opts_en[:4]
                if clean_opts_hi: opts_by_lang["hi"] = clean_opts_hi[:4]
                if not clean_opts_en and not clean_opts_hi:
                    if is_hi:
                        opts_by_lang["hi"] = clean_opts[:4]
                    else:
                        opts_by_lang["en"] = clean_opts[:4]
                if pa_opts: opts_by_lang["pa"] = pa_opts[:4]

                exp_by_lang = {}
                if is_hi:
                    exp_by_lang["hi"] = clean_sol
                else:
                    exp_by_lang["en"] = clean_sol
                if pa_sol: exp_by_lang["pa"] = pa_sol

                parsed_questions.append({
                    "questionNumber": idx,
                    "questionText": clean_q,
                    "textByLang": text_by_lang,
                    "options": clean_opts[:4],
                    "optionsByLang": opts_by_lang,
                    "correctAnswerIndex": ans_idx,
                    "correctAnswerLetter": ans_letter,
                    "explanation": clean_sol,
                    "explanationByLang": exp_by_lang,
                    "section": sec,
                    "subject": sec,
                    "positiveMarks": pos_marks,
                    "negativeMarks": neg_marks,
                    "imageUrl": q_img,
                    "optionImages": opt_images[:4] if any(opt_images) else [],
                    "explanationImageUrl": sol_img
                })

    save_pa_cache()

    quality = {
        "status": "PASS" if len(parsed_questions) > 0 else "FAIL",
        "total_questions": len(parsed_questions),
        "warnings": [] if len(parsed_questions) > 0 else ["No questions could be parsed from this file."]
    }

    distinct_sections = []
    for q in parsed_questions:
        s = q.get("section") or q.get("subject")
        if s and s not in distinct_sections:
            distinct_sections.append(s)

    test_data = {
        "title": test_title,
        "category": category,
        "totalQuestions": len(parsed_questions),
        "timeLimitMinutes": duration_mins,
        "positiveMarks": pos_marks,
        "negativeMarks": neg_marks,
        "sections": distinct_sections,
        "questions": parsed_questions
    }

    return test_data, quality, category
