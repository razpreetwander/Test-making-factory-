#!/usr/bin/env python3
"""
Zero-Error Automated Audit for Maker-X / AceTests JSON files.
Validates schema, non-empty questions/options, 4 options, valid correctAnswerIndex (0..3),
zero Devanagari leakage in Punjabi fields, and minimum questions per test file.
"""

import json
import os
import re
import sys

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from paths import get_final_json_dir

META_FILES = {"audit_report.json", "needs_review.json", "manifest.json"}
DEVANAGARI_RE = re.compile(r"[\u0900-\u0963\u0966-\u097F]")


def audit_directory(target_dir=None, min_questions=10, enforce_min_questions=True):
    base = target_dir or get_final_json_dir()
    report = {
        "target_dir": base,
        "total_files": 0,
        "total_questions": 0,
        "passed_files": 0,
        "failed_files": 0,
        "error_summary": {
            "empty_question_text": 0,
            "invalid_option_count": 0,
            "empty_option": 0,
            "invalid_correct_index": 0,
            "devanagari_in_punjabi": 0,
            "below_min_questions": 0,
            "schema_errors": 0,
        },
        "file_results": [],
    }

    if not os.path.isdir(base):
        print(f"❌ Directory not found: {base}")
        return report

    json_paths = []
    for root, dirs, files in os.walk(base):
        dirs.sort()
        for fname in sorted(files):
            if fname.endswith(".json") and fname not in META_FILES:
                json_paths.append(os.path.join(root, fname))

    for fpath in json_paths:
        rel = os.path.relpath(fpath, base)
        file_errors = []
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            report["total_files"] += 1
            report["failed_files"] += 1
            report["error_summary"]["schema_errors"] += 1
            report["file_results"].append({"file": rel, "status": "FAIL", "errors": [f"Invalid JSON: {e}"]})
            continue

        questions = data.get("questions")
        if not isinstance(questions, list):
            report["total_files"] += 1
            report["failed_files"] += 1
            report["error_summary"]["schema_errors"] += 1
            report["file_results"].append({"file": rel, "status": "FAIL", "errors": ["Missing 'questions' list"]})
            continue

        report["total_files"] += 1
        report["total_questions"] += len(questions)

        for req_key in ("title", "testType", "folderPath", "totalQuestions", "languages"):
            if req_key not in data:
                report["error_summary"]["schema_errors"] += 1
                file_errors.append(f"Missing top-level key '{req_key}'")

        if enforce_min_questions and len(questions) < min_questions and len(json_paths) > 1:
            report["error_summary"]["below_min_questions"] += 1
            file_errors.append(f"Only {len(questions)} questions (< {min_questions})")

        for idx, q in enumerate(questions, start=1):
            q_num = q.get("questionNumber", idx)
            q_txt = str(q.get("questionText", "")).strip()
            if not q_txt:
                report["error_summary"]["empty_question_text"] += 1
                file_errors.append(f"Q{q_num}: empty questionText")

            opts = q.get("options", [])
            if not isinstance(opts, list) or len(opts) != 4:
                report["error_summary"]["invalid_option_count"] += 1
                file_errors.append(f"Q{q_num}: expected 4 options, got {len(opts) if isinstance(opts, list) else 'non-list'}")
            else:
                for oi, o in enumerate(opts):
                    if not str(o).strip():
                        report["error_summary"]["empty_option"] += 1
                        file_errors.append(f"Q{q_num}: option {oi+1} is empty")

            c_idx = q.get("correctAnswerIndex")
            if not isinstance(c_idx, int) or c_idx < 0 or c_idx > 3:
                report["error_summary"]["invalid_correct_index"] += 1
                file_errors.append(f"Q{q_num}: invalid correctAnswerIndex={c_idx}")

            # Zero Devanagari in Punjabi fields
            text_pa = (q.get("textByLang") or {}).get("pa", "")
            opts_pa = (q.get("optionsByLang") or {}).get("pa", [])
            expl_pa = (q.get("explanationByLang") or {}).get("pa", "")
            pa_blob = " ".join([str(text_pa), str(expl_pa)] + [str(x) for x in (opts_pa or [])])
            if DEVANAGARI_RE.search(pa_blob):
                report["error_summary"]["devanagari_in_punjabi"] += 1
                file_errors.append(f"Q{q_num}: Devanagari characters found in Punjabi fields")

        if file_errors:
            report["failed_files"] += 1
            report["file_results"].append({
                "file": rel,
                "questions": len(questions),
                "status": "WARN" if all("invalid_correct_index" in e or "only" in e.lower() for e in file_errors) else "FAIL",
                "errors": file_errors[:50],
                "total_errors": len(file_errors),
            })
        else:
            report["passed_files"] += 1
            report["file_results"].append({
                "file": rel,
                "questions": len(questions),
                "status": "PASS",
                "errors": [],
                "total_errors": 0,
            })

    report_path = os.path.join(base, "audit_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print(
        f"🔍 Audit Complete: {report['passed_files']}/{report['total_files']} files clean, "
        f"{report['total_questions']} total questions, summary={report['error_summary']}"
    )
    return report


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Audit Maker-X JSON outputs")
    ap.add_argument("target_dir", nargs="?", default=None)
    ap.add_argument("--min-questions", type=int, default=10)
    ap.add_argument("--no-min-check", action="store_true")
    ap.add_argument("--strict", action="store_true", help="Exit 1 if any file failed audit")
    args = ap.parse_args()

    rep = audit_directory(
        target_dir=args.target_dir,
        min_questions=args.min_questions,
        enforce_min_questions=not args.no_min_check,
    )
    if args.strict and rep["failed_files"] > 0:
        sys.exit(1)
