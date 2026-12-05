#!/usr/bin/env python3
"""
Optional Parallel AI Batch Verifier using Gemini REST API (when GEMINI_API_KEY is set).
Fixes OCR typos, merges broken words, ensures 4 clean options, verifies/recovers
missing answer keys, and ensures pure Gurmukhi Punjabi without Devanagari leakage.
"""

import json
import os
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed


DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")


def _build_prompt(batch_items, target_langs):
    return (
        "You are an expert Indian competitive-exam editor and translator.\n"
        "Review and fix each extracted MCQ item below. Rules:\n"
        "1. Fix OCR/PDF typos, broken spacing, math/chemical symbols, and punctuation.\n"
        "2. Ensure every item has clean question text and exactly 4 clean options (remove option prefixes like 'a)', '1.', '(A)').\n"
        "3. If correct_idx is -1 or clearly factually wrong, set the factually accurate 0-based index (0..3) and letter (A..D).\n"
        "4. Language rules for target_langs=" + ",".join(target_langs) + ":\n"
        "   - If section is English Language/Grammar/Vocab, keep purely in English.\n"
        "   - If section is Punjabi Grammar, keep purely in Gurmukhi Punjabi.\n"
        "   - Otherwise if 'pa' is requested, provide accurate natural Gurmukhi Punjabi in 'q_pa', 'opts_pa', and 'expl_pa' with ZERO Hindi/Devanagari characters.\n"
        "   - Keep 'q_en', 'opts_en', and 'expl_en' in clean English.\n"
        "5. Return ONLY a JSON array matching the input order, where each object has keys:\n"
        "   idx, q_en, q_pa, opts_en (4 items), opts_pa (4 items), correct_idx (0-3), expl_en, expl_pa.\n\n"
        "INPUT_JSON:\n" + json.dumps(batch_items, ensure_ascii=False)
    )


def _call_gemini(prompt, api_key, model=DEFAULT_GEMINI_MODEL):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    candidates = data.get("candidates") or []
    if not candidates:
        return None
    parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts).strip()
    text = re.sub(r"^```json\s*|\s*```$", "", text).strip()
    return json.loads(text)


def verify_questions_with_ai(questions, target_langs=("pa", "en"), batch_size=20, max_workers=4):
    """
    If GEMINI_API_KEY is available in environment, verifies questions in parallel batches.
    Returns (updated_questions, ai_used_bool).
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or not questions:
        return questions, False

    print(f"🤖 Running Parallel AI Verification on {len(questions)} questions via {DEFAULT_GEMINI_MODEL}...", flush=True)
    batches = []
    for start in range(0, len(questions), batch_size):
        chunk = questions[start:start + batch_size]
        compact = []
        for offset, q in enumerate(chunk):
            compact.append({
                "idx": start + offset,
                "section": q.get("section", ""),
                "q_text": q.get("q_text", ""),
                "options": q.get("options", []),
                "correct_idx": q.get("correct_idx", -1),
                "explanation": q.get("explanation", ""),
            })
        batches.append((start, compact))

    updated = list(questions)

    def _run_batch(b_start, b_items):
        prompt = _build_prompt(b_items, target_langs)
        return b_start, _call_gemini(prompt, api_key)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_run_batch, st, items) for st, items in batches]
        for fut in as_completed(futures):
            try:
                _, res_list = fut.result()
                if not isinstance(res_list, list):
                    continue
                for item in res_list:
                    idx = item.get("idx")
                    if isinstance(idx, int) and 0 <= idx < len(updated):
                        q = dict(updated[idx])
                        if item.get("q_en"):
                            q["q_en"] = str(item["q_en"]).strip()
                        if item.get("q_pa"):
                            q["q_pa"] = str(item["q_pa"]).strip()
                        if isinstance(item.get("opts_en"), list) and len(item["opts_en"]) == 4:
                            q["opts_en"] = [str(o).strip() for o in item["opts_en"]]
                        if isinstance(item.get("opts_pa"), list) and len(item["opts_pa"]) == 4:
                            q["opts_pa"] = [str(o).strip() for o in item["opts_pa"]]
                        c_idx = item.get("correct_idx")
                        if isinstance(c_idx, int) and 0 <= c_idx <= 3:
                            q["correct_idx"] = c_idx
                        if item.get("expl_en"):
                            q["expl_en"] = str(item["expl_en"]).strip()
                        if item.get("expl_pa"):
                            q["expl_pa"] = str(item["expl_pa"]).strip()
                        q["ai_verified"] = True
                        updated[idx] = q
            except Exception as e:
                print(f"⚠️ AI batch skipped (keeping heuristic extraction): {e}", flush=True)

    return updated, True
