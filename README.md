# Ace Test Making Factory (GitHub Cloud + AntiGem AI)

Convert any exam PDF (**digital eBooks**, **shift-wise PYQ compilations**, or **scanned TCS response sheets**) into **Maker-X / ACEYOUREXAM** JSON tests using **GitHub Actions cloud compute**.

## Features
- **Universal PDF Engine (`engine/universal_pdf_factory.py` + `engine/pdf_extractor.py`)**:
  - **Digital & 2-Column PDFs**: Layout-aware extraction via PyMuPDF (`fitz`), Poppler `pdftotext`, and zlib stream lexing (`pdf_stream_lexer.py`).
  - **Scanned / TCS Response Sheets**: Automatic green checkmark answer detection, red-watermark removal, and multi-language Tesseract OCR (`pan+eng`, `eng`, `hin+eng`).
  - **Hybrid PDFs**: Automatically OCRs image-only pages while keeping crisp vector text on digital pages.
  - **Flexible Grouping**: Auto-detects `shift_wise` / `exam_wise` headers or splits into numbered `chunk` sets, enforcing the `>= 10 questions` merge rule (`Combined Papers`).
  - **Bilingual Punjabi + English**: Uses 16,373-entry local `data/punjabi_cache.json` + Google Translate fallback, keeping English sections English-only and Punjabi grammar sections Punjabi-only (zero Devanagari in `pa`).
- **GitHub Actions Cloud Compute (`.github/workflows/pdf-to-tests.yml`)**:
  - Triggers automatically when a PDF is pushed to `inbox_pdfs/`, or manually via `workflow_dispatch` (including direct `pdf_url` download without uploading from phone).
  - Uploads generated JSONs + `audit_report.json` + `needs_review.json` as workflow artifacts and commits outputs to `output_tests/`.
- **Optional Cloud AI Verification (`engine/ai_verifier.py`)**:
  - Add `GEMINI_API_KEY` under **GitHub Repo Settings → Secrets and variables → Actions** to enable parallel AI OCR cleanup, missing answer key recovery, and Gurmukhi polishing on GitHub runners.
- **Zero-Error Audit (`engine/audit_tests.py`)**:
  - Verifies non-empty questions, 4 options, valid `correctAnswerIndex` (`0..3`), zero Devanagari in Punjabi fields, and minimum question counts.

## Quick Usage
### 1. From GitHub Web / Actions
- Upload any `.pdf` into `inbox_pdfs/` (auto-runs in `auto` mode), **OR**
- Go to **Actions → PDF to Test Factory (Cloud Compute) → Run workflow** and pass a `pdf_url` or `pdf_path` with your chosen `mode` (`auto`, `shift_wise`, `exam_wise`, `chunk`, `single`) and `languages`.

### 2. From AntiGem / Termux
```bash
# Submit a local PDF to GitHub Actions compute and download outputs to phone Download/AceTests_Final_JSON
python3 engine/github_cloud.py submit "/path/to/paper.pdf" --mode auto --languages pa+en --wait

# Or process a direct PDF URL in the cloud without uploading from phone
python3 engine/github_cloud.py dispatch-url "https://example.com/paper.pdf" --mode shift_wise --wait
```
*(Store your GitHub PAT outside the repository at `~/.config/test_factory/github_token` or set `GITHUB_TOKEN` env var — never commit tokens to git.)*
