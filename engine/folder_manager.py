#!/usr/bin/env python3
"""
Manages test_ledger.json and generates README_FOLDER_GUIDE.txt for Maker-X test outputs.
Portable across Android Termux and GitHub Actions Linux.
"""

import json
import os
from datetime import datetime

from paths import (
    DATA_DIR,
    LEDGER_FILE,
    ensure_dir,
    get_final_json_dir,
    get_raw_html_dir,
)

FINAL_JSON_DIR = get_final_json_dir()
RAW_HTML_DIR = get_raw_html_dir()

ensure_dir(FINAL_JSON_DIR)
ensure_dir(RAW_HTML_DIR)
ensure_dir(DATA_DIR)

META_JSON_NAMES = {"audit_report.json", "needs_review.json", "manifest.json"}


def load_ledger():
    if os.path.exists(LEDGER_FILE):
        try:
            with open(LEDGER_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"version": "1.0.0", "tests": {}, "stats_by_category": {}}


def save_ledger(ledger):
    try:
        ledger["updated_at"] = datetime.now().isoformat()
        with open(LEDGER_FILE, "w", encoding="utf-8") as f:
            json.dump(ledger, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def update_folder_guide(base_dir=None):
    try:
        base = base_dir or FINAL_JSON_DIR
        ensure_dir(base)
        txt_path = os.path.join(base, "README_FOLDER_GUIDE.txt")
        lines = [
            "========================================================================",
            "       ACEYOUREXAM & MAKER-X FOLDER GUIDE & TEST INVENTORY",
            "========================================================================\n",
            "ਇਹ ਸਾਰੇ ਫੋਲਡਰ Maker-X ਦੇ ਅਸਲ Firebase Directory ਨਾਲ 100% Match ਕਰਦੇ ਹਨ:",
            "ਚੈਪਟਰ-ਵਾਈਜ਼ ਅਤੇ ਫੋਲਡਰ-ਵਾਈਜ਼ ਹਰ ਟੈਸਟ 01, 02, 03... ਸੀਰੀਅਲ ਨੰਬਰ ਵਿੱਚ ਹੈ:\n",
        ]

        total_tests = 0
        total_questions = 0

        for root, dirs, files in os.walk(base):
            dirs.sort()
            json_files = sorted(
                f for f in files if f.endswith(".json") and f not in META_JSON_NAMES
            )
            if json_files:
                rel = os.path.relpath(root, base)
                lines.append(f"📁 [Folder]: {rel} ({len(json_files)} tests)")
                for jf in json_files:
                    fpath = os.path.join(root, jf)
                    qs_count = "?"
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            data = json.load(f)
                            if isinstance(data, dict) and "questions" in data:
                                qs_count = len(data["questions"])
                                total_questions += qs_count
                    except Exception:
                        pass
                    lines.append(f"    └── 📄 {jf} ({qs_count} Qs)")
                    total_tests += 1
                lines.append("")

        lines.extend([
            "========================================================================",
            f"Total Production Tests : {total_tests}",
            f"Total Questions Cleaned: {total_questions}",
            "========================================================================",
        ])

        with open(txt_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        print(f"✅ README_FOLDER_GUIDE.txt updated ({total_tests} tests, {total_questions} questions).")
    except Exception as e:
        print(f"Warning: Failed to update README guide: {e}")


if __name__ == "__main__":
    import sys
    update_folder_guide(sys.argv[1] if len(sys.argv) > 1 else None)
