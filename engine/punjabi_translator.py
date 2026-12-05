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


def _translate_single_gtx(text, target_lang, source_lang):
    """Translate a single string cleanly via Google gtx/clients5 GET, splitting if URL-encoded length exceeds 1600."""
    def _call_one(piece):
        q_enc = urllib.parse.quote(piece)
        for url in (
            f"https://translate.googleapis.com/translate_a/single?client=gtx&sl={source_lang}&tl={target_lang}&dt=t&q={q_enc}",
            f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl={source_lang}&tl={target_lang}&q={q_enc}",
        ):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if "translate_a/single" in url and isinstance(data, list) and data and data[0]:
                    return "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()
                if isinstance(data, list) and data and data[0]:
                    if isinstance(data[0], list):
                        return "".join(str(p[0]) for p in data[0] if isinstance(p, list) and p).strip()
                    return str(data[0]).strip()
            except Exception:
                continue
        return None

    if len(urllib.parse.quote(text)) <= 1600:
        res = _call_one(text)
        if res is not None:
            return res
        raise RuntimeError("Single-item Google Translate failed")

    # Split long passage along sentence/newline boundaries under safe GET length
    segs = re.split(r"(?<=[\.\।\?\n])\s+", text)
    out_parts = []
    cur = ""
    for seg in segs:
        if not seg:
            continue
        cand = f"{cur} {seg}".strip() if cur else seg
        if len(urllib.parse.quote(cand)) <= 1500:
            cur = cand
        else:
            if cur:
                tr = _call_one(cur)
                if tr is None:
                    raise RuntimeError("Passage segment translation failed")
                out_parts.append(tr)
            if len(urllib.parse.quote(seg)) <= 1500:
                cur = seg
            else:
                # Hard slice oversized unpunctuated segment
                for st in range(0, len(seg), 250):
                    tr = _call_one(seg[st:st + 250])
                    if tr is None:
                        raise RuntimeError("Passage slice translation failed")
                    out_parts.append(tr)
                cur = ""
    if cur:
        tr = _call_one(cur)
        if tr is None:
            raise RuntimeError("Trailing passage segment translation failed")
        out_parts.append(tr)
    return " ".join(out_parts).strip()


def _google_translate_batch(c_items, target_lang, source_lang):
    # 1. Fastest & zero-delimiter-corruption: multi-q form POST to clients5
    if len(c_items) > 1 and sum(len(x) for x in c_items) <= 2800:
        try:
            url = (
                f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex"
                f"&sl={source_lang}&tl={target_lang}"
            )
            body = urllib.parse.urlencode([("q", it) for it in c_items]).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, list) and len(data) == len(c_items):
                    parsed = [
                        (str(row[0]).strip() if isinstance(row, (list, tuple)) and row else str(row).strip())
                        for row in data
                    ]
                    if len(parsed) == len(c_items) and all(parsed):
                        return parsed
        except Exception:
            pass

        # 2. translate.googleapis.com form POST batch fallback
        try:
            fb_url = (
                f"https://translate.googleapis.com/translate_a/single?client=gtx"
                f"&sl={source_lang}&tl={target_lang}&dt=t"
            )
            fb_body = urllib.parse.urlencode([("q", "\n---\n".join(c_items))]).encode("utf-8")
            fb_req = urllib.request.Request(
                fb_url,
                data=fb_body,
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded"},
            )
            with urllib.request.urlopen(fb_req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                raw_joined = "".join(seg[0] for seg in (payload[0] or []) if seg and seg[0])
                parts = [p.strip() for p in re.split(r"\s*---\s*", raw_joined)]
                if len(parts) == len(c_items):
                    return parts
        except Exception:
            pass

    # 3. Reliable single-item Google gtx/clients5 fallback (and MyMemory last resort per item)
    src_pair = "en" if source_lang == "auto" else source_lang
    out = []
    any_ok = False
    for item in c_items:
        try:
            t_gtx = _translate_single_gtx(item, target_lang, source_lang)
            out.append(t_gtx)
            any_ok = True
            continue
        except Exception:
            pass

        if len(item) <= 480:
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
    from concurrent.futures import ThreadPoolExecutor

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
        # If target is en and there is no Gurmukhi or Devanagari script, keep as-is
        if target_lang == "en" and not re.search(r"[\u0A00-\u0A7F\u0900-\u097F]", it_clean):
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

    batches = []
    cur_items, cur_indices, cur_chars = [], [], 0
    for it_clean, idx in zip(to_fetch, indices):
        # Respect both batch item count and POST character budget (2200 raw chars)
        if cur_items and (len(cur_items) >= 12 or cur_chars + len(it_clean) > 2200):
            batches.append((cur_items, cur_indices))
            cur_items, cur_indices, cur_chars = [it_clean], [idx], len(it_clean)
        else:
            cur_items.append(it_clean)
            cur_indices.append(idx)
            cur_chars += len(it_clean)
    if cur_items:
        batches.append((cur_items, cur_indices))

    def _run_batch(pair):
        c_items, c_indices = pair
        for attempt in range(2):
            try:
                translated_parts = _google_translate_batch(c_items, target_lang, source_lang)
                return c_items, c_indices, translated_parts
            except Exception:
                if attempt == 0:
                    time.sleep(0.6)
        return c_items, c_indices, None

    with ThreadPoolExecutor(max_workers=4) as pool:
        for c_items, c_indices, translated_parts in pool.map(_run_batch, batches):
            if translated_parts:
                for idx_sub, trans_item in enumerate(translated_parts):
                    orig_item = c_items[idx_sub]
                    results[c_indices[idx_sub]] = trans_item
                    _store_cache(orig_item, trans_item, target_lang, source_lang)

    return results


def translate_bundle_bulk(items, target_lang="en", source_lang="pa"):
    return translate_bundle(items, target_lang=target_lang, source_lang=source_lang)
