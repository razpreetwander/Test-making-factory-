#!/usr/bin/env python3
import os
import sys
import json
import re
import html
import subprocess
import base64
import zlib
from datetime import datetime

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from paths import DATA_DIR, ensure_dir, get_final_json_dir
from punjabi_translator import translate_bundle_bulk
from folder_manager import update_folder_guide, load_ledger, save_ledger

FINAL_DIR = os.path.join(get_final_json_dir(), "Punjab", "PSSSB", "PYQ")
ensure_dir(FINAL_DIR)
ensure_dir(DATA_DIR)

def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)

def process_punjab_html(html_path, output_filename, test_title):
    log(f"Processing Punjab HTML: {html_path} -> {test_title}")
    node_script = """
    const fs = require('fs');
    const content = fs.readFileSync(process.argv[1], 'utf8');
    const match = content.match(/const\\s+quizData\\s*=\\s*(\\{[\\s\\S]*?\\n\\s*\\});/);
    if (match) {
        const fn = new Function('return ' + match[1]);
        const data = fn();
        console.log(JSON.stringify(data.questions || []));
    } else {
        console.log('[]');
    }
    """
    res = subprocess.run(["node", "-e", node_script, html_path], capture_output=True, text=True)
    raw_qs = json.loads(res.stdout.strip() or "[]")
    if not raw_qs:
        log("No questions found in HTML.")
        return

    grammar_kw = ['ਅਗੇਤਰ', 'ਪਿਛੇਤਰ', 'ਮੁਹਾਵਰ', 'ਅਖਾਣ', 'ਸ਼ਬਦ-ਜੋੜ', 'ਵਿਆਕਰਨ', 'ਕਿਰਿਆ', 'ਨਾਂਵ', 'ਪੜਨਾਂਵ', 'ਵਿਸ਼ੇਸ਼ਣ', 'ਸ਼ਬਦ ਦਾ', 'ਅਰਥ', 'ਅੰਕ', 'ਗੁਰਮੁਖੀ', 'ਸਮਾਸ', 'ਲੋਕ ਕਾਵਿ', 'ਸੁਹਾਗ', 'ਘੋੜੀ', 'ਸਿੱਠਣੀ', 'ਅਲਾਹੁਣੀ', 'ਰੂਪ ਹੈ', 'ਵਿਰੋਧੀ', 'ਸਮਾਨਾਰਥਕ', 'ਢੁੱਕਵਾਂ ਪੰਜਾਬੀ', 'ਸ਼ੁੱਧ ਸ਼ਬਦ', 'ਵਚਨ', 'ਲਿੰਗ']

    clean_qs = []
    pa_q_texts = []
    pa_opts_flat = []

    for q in raw_qs:
        raw_text = html.unescape(q.get("text", "")).strip()
        raw_text = re.sub(r"<[^>]+>", "", raw_text)
        raw_text = re.sub(r"^Q\d+\.?\s*(?:Q\.\s*)?", "", raw_text).strip()
        
        opts = [html.unescape(str(o)).strip() for o in q.get("options", [])]
        corr_idx = q.get("correctIndex", 0)
        expl = html.unescape(q.get("explanation", "")).strip()
        expl = re.sub(r"<[^>]+>", "", expl).replace("(optional)", "").strip()

        clean_qs.append({
            "text": raw_text,
            "options": opts,
            "corr_idx": corr_idx,
            "expl": expl
        })
        pa_q_texts.append(raw_text)
        pa_opts_flat.extend(opts)

    en_q_texts = translate_bundle_bulk(pa_q_texts, target_lang="en", source_lang="pa")
    en_opts_flat = translate_bundle_bulk(pa_opts_flat, target_lang="en", source_lang="pa")

    letters = ["A", "B", "C", "D", "E"]
    formatted_questions = []
    opt_ptr = 0

    for i, q_item in enumerate(clean_qs):
        q_pa = q_item["text"]
        opts_pa = q_item["options"]
        num_opts = len(opts_pa)
        opts_en = en_opts_flat[opt_ptr:opt_ptr + num_opts] if (opt_ptr + num_opts) <= len(en_opts_flat) else opts_pa
        opt_ptr += num_opts

        corr_idx = q_item["corr_idx"]
        corr_letter = letters[corr_idx] if corr_idx < len(letters) else "A"
        expl_pa = q_item["expl"]

        is_grammar = any(k in q_pa for k in grammar_kw)
        if is_grammar:
            # Strictly Punjabi only
            sec = "Punjabi Language & Grammar"
            q_text_final = q_pa
            q_en_final = q_pa
            opts_en_final = opts_pa
        else:
            sec = "Punjab General Knowledge & Language"
            q_text_final = en_q_texts[i] if i < len(en_q_texts) else q_pa
            q_en_final = q_text_final
            opts_en_final = opts_en

        formatted_questions.append({
            "questionNumber": i + 1,
            "questionText": q_text_final,
            "textByLang": {
                "en": q_en_final,
                "pa": q_pa
            },
            "options": opts_en_final,
            "optionsByLang": {
                "en": opts_en_final,
                "pa": opts_pa
            },
            "correctAnswerIndex": corr_idx,
            "correctAnswerLetter": corr_letter,
            "explanation": expl_pa,
            "explanationByLang": {
                "en": expl_pa,
                "pa": expl_pa
            },
            "section": sec,
            "subject": "Punjab Exams",
            "positiveMarks": 2.0,
            "negativeMarks": 0.5,
            "imageUrl": "",
            "optionImages": [],
            "explanationImageUrl": ""
        })

    out_path = os.path.join(FINAL_DIR, output_filename)
    test_json = {
        "title": test_title,
        "testType": "Previous Year Paper",
        "folderPath": "Competitive / Government & Competitive Exams / Punjab / PSSSB / PYQ",
        "totalQuestions": len(formatted_questions),
        "durationMinutes": 120,
        "totalMarks": len(formatted_questions) * 2,
        "positiveMarks": 2.0,
        "negativeMarks": 0.5,
        "languages": ["pa", "en"],
        "questions": formatted_questions
    }

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(test_json, f, indent=2, ensure_ascii=False)

    ledger = load_ledger()
    ledger.setdefault("tests", {})[os.path.splitext(output_filename)[0]] = {
        "title": test_title,
        "category": "Punjab_PSSSB_PYQ",
        "test_type": "Previous Year Paper",
        "folder_path": test_json["folderPath"],
        "total_questions": len(formatted_questions),
        "output_json": out_path,
        "status": "READY_FOR_UPLOAD"
    }
    save_ledger(ledger)
    update_folder_guide()
    log(f"✅ Saved Punjab Test: {output_filename} ({len(formatted_questions)} Qs)")

if __name__ == "__main__":
    if len(sys.argv) < 4:
        print("Usage: python punjab_runner.py <html_path> <output_filename.json> <test_title>")
        sys.exit(1)
    process_punjab_html(sys.argv[1], sys.argv[2], sys.argv[3])
