# AntiGem AI Master Workflow (GitHub Cloud + Termux Test Factory)

Jab bhi user koi PDF ya Telegram test de, AntiGem AI ko niche diye gaye rules aur workflow follow karne hain:

## 1. Core Rules
- **Cloud Compute First**: Heavy PDF rendering, Tesseract OCR (`pan+eng`, `eng`, `hin+eng`), Poppler extraction, aur batch formatting GitHub Actions (`.github/workflows/pdf-to-tests.yml`) par chalayein via `engine/github_cloud.py`.
- **Wake-Lock (Local Runs)**: Agar local Termux par run karein to hamesha `termux-wake-lock` chalayein aur khatam hone par `termux-wake-unlock`.
- **Temp Files**: Termux me `$TMPDIR` (`/data/user/0/com.termux/files/usr/tmp`) use karein — kabhi `/tmp` nahi.
- **Languages**:
  - Punjab / General Exams: Sirf **Punjabi (`pa`) + English (`en`)** (`ਪੰਜਾਬੀ / English` format). **Zero Hindi.**
  - English Language / Grammar Section: Sirf **English (`en`)**.
  - Punjabi Grammar Section: Sirf **Punjabi (`pa`)**.
- **Minimum 10 Questions Rule**: Agar kisi shift/exam paper me 9 ya usse kam questions hain, to uska alag chhota test na banayein — usse usi category ke `Combined Papers` ya main test me merge karein.
- **Images & Cloudinary**: Text-only questions ke liye `imageUrl: ""` aur `optionImages: []` rakhein; agar PDF me real figures/diagrams hon to `CLOUDINARY_URL` secret ke through auto-upload karke `imageUrl`/`optionImages` me host karein.

## 2. Skills & Tools Used
1. `skills/pdf-to-test-factory/SKILL.md` — 5-Stage Cloud/Local Extraction + Parallel AI Verification + Zero-Error Audit.
2. `engine/github_cloud.py` — Local PDF ya URL ko GitHub Actions cloud compute par bhej kar final JSON artifacts phone par download karne ka tool.
3. `engine/universal_pdf_factory.py` + `engine/pdf_extractor.py` — Digital (multi-column/single-column) + Scanned (OCR + Green-Tick + Red-Watermark removal) + Shift/Exam/Chunk grouper.
4. `engine/ai_verifier.py` — Optional parallel Gemini API batch verification (jab GitHub Secret `GEMINI_API_KEY` set ho).
5. `engine/audit_tests.py` — Strict zero-error Maker-X JSON schema validator.
6. **Parallel Subagents (`invoke_subagent` type `self`)** — `needs_review.json` me flagged items (missing answers, split tables/passages, OCR typos) ko fast verify karne ke liye.
