---
name: pdf-to-test-factory
description: Use when converting any exam PDF (digital text book, shift-wise compilation, or scanned TCS response sheet) into 100% AI-verified, bilingual (English + Gurmukhi Punjabi) Maker-X / ACEYOUREXAM JSON test sets using GitHub Actions cloud compute or local Termux execution.
---

# PDF-to-Test AI Factory Skill (Cloud + AntiGem Hybrid)

Follow this exact 5-Stage Pipeline whenever the user provides a PDF (attached file, local path, or URL) and asks to create tests:

## Stage 1: Offload Heavy Extraction to GitHub Cloud Compute (Preferred)
To save phone battery and run full Tesseract (`pan+eng`, `eng`, `hin+eng`) + Poppler + PyMuPDF compute in the cloud:
1. Check if `GITHUB_TOKEN` or `~/.config/test_factory/github_token` is configured.
   - **If GitHub cloud is available**: Run:
     ```bash
     python3 engine/github_cloud.py submit "<pdf_path>" --mode auto --languages pa+en --wait
     ```
     (Or `dispatch-url "<pdf_url>" ... --wait` for remote links; choose `--mode shift_wise`, `exam_wise`, `chunk --chunk-size N`, or `single` based on user request.)
     This pushes the PDF to `inbox_pdfs/`, runs `.github/workflows/pdf-to-tests.yml` on `ubuntu-latest`, and downloads generated JSONs + `audit_report.json` + `needs_review.json` directly into `/storage/emulated/0/Download/AceTests_Final_JSON/`.
   - **If running locally on Termux**: Activate `termux-wake-lock` and run `python3 engine/universal_pdf_factory.py --pdf "<pdf_path>" ...`, then `termux-wake-unlock` on finish.

## Stage 2: Parallel AI Verification on Flagged / Complex Questions
1. Check `needs_review.json` and `audit_report.json` in the output folder.
2. If `GEMINI_API_KEY` was not configured in GitHub Secrets OR `needs_review.json` lists items (`missing_or_invalid_answer_key`, `fewer_than_4_options`, OCR noise, split Match-the-Following, or passages), split flagged/batch items into `$TMPDIR/` chunks of ~50–100 questions and dispatch parallel `self` subagents (`invoke_subagent`) to:
   - Fix OCR/PDF typos, spacing splits, and math/chemical notation.
   - Reconstruct split `List I / List II` tables, `(a)/(b)/(c)/(d)` error-spotting parts, and Reading Comprehension / Cloze passages so every question is self-contained.
   - Fact-check and populate missing `correctAnswerIndex` (`0..3`) and `correctAnswerLetter` (`A..D`).
   - Enforce **Language Rules**:
     - General subjects (GK, GS, Science, Computer, Math, Reasoning): **Bilingual `["pa", "en"]`** (`ਪੰਜਾਬੀ / English` in `questionText` and `options`, pure Gurmukhi in `pa`, pure English in `en`, **zero Hindi/Devanagari**).
     - English Language / Grammar / Vocab sections: **Pure English `["en"]`**.
     - Punjabi Grammar sections: **Pure Gurmukhi Punjabi `["pa"]`**.

## Stage 3: Enforce Quality & Grouping Rules
1. **Shift-Wise / Exam-Wise Grouping**: Group by detected Shift / Exam + Year when present (`shift_wise` / `exam_wise`), or clean `chunk` sets (`Set 01`, `Set 02`, ...) for flat question banks.
2. **Minimum 10 Questions Rule**: If any individual shift/exam paper has **fewer than 10 questions (`< 10`)**, merge it into a `Combined Papers` test in that category so every output test has `>= 10` questions (unless total PDF questions `< 10`).
3. **Cloudinary Diagram Hosting (`auto` / `none`)**: Keep `imageUrl: ""`, `optionImages: []`, `explanationImageUrl: ""` for text-only questions; when real non-watermark diagrams/figures exist in a PDF, upload them to Cloudinary via `CLOUDINARY_URL` (`imageUrl` / `optionImages`).

## Stage 4: Zero-Error Automated Audit
Run before reporting completion:
```bash
python3 engine/audit_tests.py "<output_folder>" --strict
```
Verify:
- `0` empty `questionText` or `options`
- Exactly `4` non-empty options per question
- `correctAnswerIndex` in `0..3`
- `0` Devanagari characters (`\u0900-\u0963\u0966-\u097F`) in `pa` fields
- Every test has `>= 10` questions (when multiple tests exist)

## Stage 5: Save, Ledger & Notify
1. Ensure final JSONs + `README_FOLDER_GUIDE.txt` are synced in `/storage/emulated/0/Download/AceTests_Final_JSON/` (and `output_tests/`).
2. Ensure `data/test_ledger.json` is updated via `engine/folder_manager.py`.
3. Release `termux-wake-unlock` if used locally.
