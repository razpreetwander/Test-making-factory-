#!/usr/bin/env python3
"""
High-speed cached translator for English/Hindi <-> Gurmukhi Punjabi.
Uses data/punjabi_cache.json (supporting both legacy plain keys and typed keys)
and Google Translate endpoint with thread-safe batching and retries.
"""

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

from paths import DATA_DIR, ensure_dir

ensure_dir(DATA_DIR)
CACHE_FILE = os.path.join(DATA_DIR, "punjabi_cache.json")

_cache_lock = threading.Lock()
PUNJABI_CACHE = {}
if os.path.exists(CACHE_FILE):
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            PUNJABI_CACHE = json.load(f)
    except Exception:
        PUNJABI_CACHE = {}


def save_cache():
    try:
        with _cache_lock:
            snapshot = dict(PUNJABI_CACHE)
        tmp_path = CACHE_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False)
        os.replace(tmp_path, CACHE_FILE)
    except Exception:
        pass


def is_english_section(section_name, text=""):
    sec = (section_name or "").lower()
    if any(k in sec for k in ("english", "comprehension", "grammar", "vocabulary", "cloze", "synonym", "antonym", "idiom", "error spotting")):
        if "punjabi" not in sec and "hindi" not in sec:
            return True
    txt = (text or "").lower()
    if any(p in txt for p in (
        "select the most appropriate synonym",
        "select the most appropriate antonym",
        "select the wrongly spelt",
        "correctly spelt word",
        "one-word substitute",
        "direct/indirect speech",
        "active/passive voice",
        "select the most appropriate option to fill in the blank",
        "spot the error",
        "parts of a sentence",
        "grammatical error",
    )):
        return True
    return False


def is_hindi_section(section_name, text=""):
    sec = (section_name or "").lower()
    return "hindi" in sec and "english" not in sec and "punjabi" not in sec


def is_punjabi_section(section_name, text=""):
    sec = (section_name or "").lower()
    if "punjabi" in sec and any(k in sec for k in ("grammar", "language", "literature", "vyakaran", "ਵਿਆਕਰਣ", "ਪੰਜਾਬੀ")):
        return True
    txt = text or ""
    gurmukhi_chars = len(re.findall(r"[\u0A00-\u0A7F]", txt))
    latin_chars = len(re.findall(r"[A-Za-z]", txt))
    if gurmukhi_chars > 12 and latin_chars < 5:
        if any(k in txt for k in ("ਮੁਹਾਵਰੇ", "ਅਖਾਣ", "ਸਮਾਨਾਰਥਕ", "ਵਿਰੋਧੀ ਸ਼ਬਦ", "ਸ਼ੁੱਧ ਰੂਪ", "ਨਾਮ", "ਪੜਨਾਂਵ", "ਕਿਰਿਆ", "ਲਿੰਗ", "ਵਚਨ", "ਕਾਰਕ", "ਵਿਸ਼ੇਸ਼ਣ")):
            return True
    return False


def has_devanagari(text):
    return bool(re.search(r"[\u0900-\u0963\u0966-\u097F]", text or ""))


def _lookup_cache(text_clean, target_lang, source_lang):
    with _cache_lock:
        typed_key = f"{source_lang}->{target_lang}:{text_clean}"
        if typed_key in PUNJABI_CACHE:
            return PUNJABI_CACHE[typed_key]
        auto_key = f"auto->{target_lang}:{text_clean}"
        if auto_key in PUNJABI_CACHE:
            return PUNJABI_CACHE[auto_key]
        if target_lang == "pa" and text_clean in PUNJABI_CACHE:
            return PUNJABI_CACHE[text_clean]
    return None


def _store_cache(text_clean, translated, target_lang, source_lang):
    with _cache_lock:
        PUNJABI_CACHE[f"{source_lang}->{target_lang}:{text_clean}"] = translated


def _google_translate_batch(c_items, target_lang, source_lang):
    delimiter = "\n@@@\n"
    bundle = delimiter.join(c_items)

    # 1. clients5 batch endpoint
    try:
        url = (
            f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex"
            f"&sl={source_lang}&tl={target_lang}&q=" + urllib.parse.quote(bundle[:3500])
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list) and data and data[0]:
                raw_joined = str(data[0])
                if isinstance(data[0], list):
                    raw_joined = "".join(str(part[0]) for part in data[0] if isinstance(part, list) and part)
                parts = [p.strip() for p in re.split(r"\s*@@@\s*", raw_joined)]
                if len(parts) == len(c_items):
                    return parts
    except Exception:
        pass

    # 2. translate.googleapis.com batch endpoint
    try:
        fb_url = (
            f"https://translate.googleapis.com/translate_a/single?client=gtx"
            f"&sl={source_lang}&tl={target_lang}&dt=t&q=" + urllib.parse.quote(bundle[:3500])
        )
        fb_req = urllib.request.Request(fb_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(fb_req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            raw_joined = "".join(seg[0] for seg in (payload[0] or []) if seg and seg[0])
            parts = [p.strip() for p in re.split(r"\s*@@@\s*", raw_joined)]
            if len(parts) == len(c_items):
                return parts
    except Exception:
        pass

    # 3. Per-item MyMemory fallback (handles HTTP 429 on Google endpoints)
    src_pair = "en" if source_lang == "auto" else source_lang
    out = []
    any_ok = False
    for item in c_items:
        if len(item) > 480:
            out.append(item)
            continue
        try:
            mm_url = (
                f"https://api.mymemory.translated.net/get?q="
                + urllib.parse.quote(item)
                + f"&langpair={src_pair}|{target_lang}"
            )
            mm_req = urllib.request.Request(mm_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(mm_req, timeout=12) as resp:
                mm_data = json.loads(resp.read().decode("utf-8"))
                t_txt = (mm_data.get("responseData") or {}).get("translatedText", "").strip()
                if mm_data.get("responseStatus") == 200 and t_txt and t_txt.upper() != "QUERY LENGTH LIMIT EXCEEDED":
                    out.append(t_txt)
                    any_ok = True
                    continue
        except Exception:
            pass
        out.append(item)

    if not any_ok:
        raise RuntimeError("All translation endpoints failed or rate-limited")
    return out


def translate_bundle(items, target_lang="pa", source_lang="auto"):
    results = list(items)
    to_fetch = []
    indices = []

    for i, it in enumerate(items):
        it_clean = str(it).strip()
        if not it_clean or not any(c.isalpha() for c in it_clean):
            results[i] = it
            continue
        # If already pure target Gurmukhi when target is pa and no ASCII letters to translate
        if target_lang == "pa" and re.search(r"[\u0A00-\u0A7F]", it_clean) and not re.search(r"[A-Za-z]", it_clean) and not has_devanagari(it_clean):
            results[i] = it_clean
            continue

        cached = _lookup_cache(it_clean, target_lang, source_lang)
        if cached is not None:
            results[i] = cached
        else:
            to_fetch.append(it_clean)
            indices.append(i)

    if not to_fetch:
        return results

    chunk_size = 15
    for c_start in range(0, len(to_fetch), chunk_size):
        c_items = to_fetch[c_start:c_start + chunk_size]
        c_indices = indices[c_start:c_start + chunk_size]
        for attempt in range(2):
            try:
                translated_parts = _google_translate_batch(c_items, target_lang, source_lang)
                for idx_sub, trans_item in enumerate(translated_parts):
                    orig_item = c_items[idx_sub]
                    results[c_indices[idx_sub]] = trans_item
                    _store_cache(orig_item, trans_item, target_lang, source_lang)
                break
            except Exception:
                if attempt == 0:
                    time.sleep(1.0)
                else:
                    pass

    return results


def translate_bundle_bulk(items, target_lang="en", source_lang="pa"):
    return translate_bundle(items, target_lang=target_lang, source_lang=source_lang)
