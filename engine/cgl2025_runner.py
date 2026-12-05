#!/usr/bin/env python3
import os
import sys
import json
import re
import html
import asyncio
from datetime import datetime

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from paths import DATA_DIR, ensure_dir, get_final_json_dir, get_raw_html_dir
from folder_manager import update_folder_guide, load_ledger, save_ledger

CONFIG_FILE = os.path.join(DATA_DIR, "telegram_config.json")
SESSION_FILE = os.path.join(DATA_DIR, "telegram_session")
LOG_FILE = os.path.join(DATA_DIR, "factory.log")

RAW_HTML_DIR = os.path.join(get_raw_html_dir(), "SSC_CGL_2025_Pre")
FINAL_JSON_DIR = os.path.join(get_final_json_dir(), "SSC", "CGL", "PRE", "Mock Test")
ensure_dir(RAW_HTML_DIR)
ensure_dir(FINAL_JSON_DIR)

try:
    from telethon import TelegramClient
except ImportError:
    print("❌ Telethon not installed. Please run: pip install telethon")
    sys.exit(1)

def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def clean_html(raw):
    if not raw:
        return ""
    txt = html.unescape(raw)
    txt = re.sub(r"</?(?:p|div|span|br|b|i)[^>]*>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt

def parse_cgl2025_html(content, mock_num):
    sec_matches = re.findall(r'sections\[\"(\d+)\"\]\s*=\s*(\{[\s\S]*?\});', content)
    sections_map = {}
    for sid, sobj in sec_matches:
        m_name = re.search(r'name:\s*[\"\']([^\"\']+)[\"\']', sobj)
        if m_name:
            sections_map[sid] = m_name.group(1).strip()

    q_blocks = re.findall(r'questions\.push\((\{[\s\S]*?\})\);', content)
    if not q_blocks:
        return None

    letters = ["A", "B", "C", "D", "E"]
    formatted_qs = []

    for idx, block in enumerate(q_blocks, start=1):
        m_sec = re.search(r'section:\s*[\"\']([^\"\']+)[\"\']', block)
        sec_id = m_sec.group(1) if m_sec else "6"
        sec_name = sections_map.get(sec_id, "")
        
        if not sec_name or sec_name.lower() == "misc":
            if idx <= 25:
                sec_name = "General Intelligence & Reasoning"
            elif idx <= 50:
                sec_name = "General Awareness"
            elif idx <= 75:
                sec_name = "Quantitative Aptitude"
            else:
                sec_name = "English Comprehension"

        m_qen = re.search(r'question_en:\s*[\"\']([\s\S]*?)[\"\'],\s*\n\s*question_hi:', block)
        m_qhi = re.search(r'question_hi:\s*[\"\']([\s\S]*?)[\"\'],\s*\n\s*options_en:', block)
        
        q_en = clean_html(m_qen.group(1)) if m_qen else ""
        q_hi = clean_html(m_qhi.group(1)) if m_qhi else ""
        
        q_en = re.sub(r'^\d+\.\s*', '', q_en).strip()
        q_hi = re.sub(r'^\d+\.\s*', '', q_hi).strip()

        m_opts_en = re.search(r'options_en:\s*\[([\s\S]*?)\],\s*\n\s*options_hi:', block)
        m_opts_hi = re.search(r'options_hi:\s*\[([\s\S]*?)\],\s*\n\s*solution_en:', block)
        
        opts_en = [clean_html(o) for o in re.findall(r'[\"\']([\s\S]*?)[\"\']', m_opts_en.group(1))] if m_opts_en else []
        opts_hi = [clean_html(o) for o in re.findall(r'[\"\']([\s\S]*?)[\"\']', m_opts_hi.group(1))] if m_opts_hi else []

        m_corr = re.search(r'correct:\s*[\"\']([^\"\']+)[\"\']', block)
        corr_letter = m_corr.group(1).upper() if m_corr else "A"
        corr_idx = letters.index(corr_letter) if corr_letter in letters else 0

        m_sol_en = re.search(r'solution_en:\s*[\"\']([\s\S]*?)[\"\'],\s*\n\s*solution_hi:', block)
        m_sol_hi = re.search(r'solution_hi:\s*[\"\']([\s\S]*?)[\"\'],\s*\n\s*correct:', block)
        sol_en = clean_html(m_sol_en.group(1)) if m_sol_en else ""
        sol_hi = clean_html(m_sol_hi.group(1)) if m_sol_hi else ""

        formatted_qs.append({
            "questionNumber": idx,
            "questionText": q_en or q_hi,
            "textByLang": {
                "en": q_en,
                "hi": q_hi
            },
            "options": opts_en or opts_hi,
            "optionsByLang": {
                "en": opts_en,
                "hi": opts_hi
            },
            "correctAnswerIndex": corr_idx,
            "correctAnswerLetter": corr_letter,
            "explanation": sol_en or sol_hi,
            "explanationByLang": {
                "en": sol_en,
                "hi": sol_hi
            },
            "section": sec_name,
            "subject": sec_name,
            "positiveMarks": 2.0,
            "negativeMarks": 0.5,
            "imageUrl": "",
            "optionImages": [],
            "explanationImageUrl": ""
        })

    clean_title = f"SSC CGL 2025 Pre Full Mock {mock_num:02d}"
    clean_fname = f"SSC_CGL_2025_Pre_Full_Mock_{mock_num:02d}.json"
    out_path = os.path.join(FINAL_JSON_DIR, clean_fname)

    test_json = {
        "title": clean_title,
        "testType": "Full Mock Test",
        "folderPath": "Competitive / Government & Competitive Exams / SSC / CGL / PRE / Mock Test",
        "totalQuestions": len(formatted_qs),
        "durationMinutes": 60,
        "totalMarks": len(formatted_qs) * 2,
        "positiveMarks": 2.0,
        "negativeMarks": 0.5,
        "languages": ["en", "hi"],
        "questions": formatted_qs
    }

    return clean_fname, out_path, test_json

async def run_pipeline(limit=50):
    if not os.path.exists(CONFIG_FILE):
        print("❌ Telegram config not found! Please run: python connect_telegram.py")
        return

    with open(CONFIG_FILE, "r") as f:
        cfg = json.load(f)

    client = TelegramClient(SESSION_FILE, cfg["api_id"], cfg["api_hash"])
    await client.start()
    channel = await client.get_entity("htmlopentest")

    start_id = 70
    end_id = min(70 + limit - 1, 119)
    total_mocks = end_id - start_id + 1

    log(f"Processing {total_mocks} SSC CGL 2025 Full Mocks (IDs {start_id} to {end_id})...")

    ledger = load_ledger()
    processed_count = 0

    for idx, mid in enumerate(range(start_id, end_id + 1), start=1):
        clean_num = f"{idx:02d}"
        clean_fname = f"SSC_CGL_2025_Pre_Full_Mock_{clean_num}.json"
        clean_json_path = os.path.join(FINAL_JSON_DIR, clean_fname)

        if os.path.exists(clean_json_path):
            log(f"  ⏭️ [{clean_num}/{total_mocks:02d}] Already exists: {clean_fname}")
            continue

        raw_path = os.path.join(RAW_HTML_DIR, f"cgl2025_mock_{clean_num}.html")
        if not os.path.exists(raw_path):
            try:
                msg = await client.get_messages(channel, ids=mid)
                if not msg or not msg.file:
                    log(f"  ⚠️ Message #{mid} has no file, skipping.")
                    continue
                log(f"  📥 [{clean_num}/{total_mocks:02d}] Downloading #{mid} ({msg.file.name})...")
                await client.download_media(msg, file=raw_path)
            except Exception as e:
                log(f"  ❌ Download error for #{mid}: {e}")
                continue

        try:
            with open(raw_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            
            res = parse_cgl2025_html(content, idx)
            if not res:
                log(f"  ⚠️ Could not extract questions from #{mid}.")
                continue
                
            fname, out_p, test_json = res
            with open(out_p, "w", encoding="utf-8") as f:
                json.dump(test_json, f, indent=2, ensure_ascii=False)

            ledger.setdefault("tests", {})[os.path.splitext(fname)[0]] = {
                "title": test_json["title"],
                "category": "SSC_CGL_2025_PRE_MOCK",
                "test_type": "Full Mock Test",
                "folder_path": test_json["folderPath"],
                "total_questions": test_json["totalQuestions"],
                "output_json": out_p,
                "status": "READY_FOR_UPLOAD"
            }
            save_ledger(ledger)
            processed_count += 1
            log(f"  ✅ [{clean_num}/{total_mocks:02d}] Saved {fname} ({test_json['totalQuestions']} Qs)")

            if processed_count % 5 == 0:
                update_folder_guide()

        except Exception as e:
            log(f"  ❌ Parse error for #{mid}: {e}")

    update_folder_guide()
    log(f"🎉 Complete! Added {processed_count} tests.")

if __name__ == "__main__":
    lim = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 50
    asyncio.run(run_pipeline(limit=lim))
