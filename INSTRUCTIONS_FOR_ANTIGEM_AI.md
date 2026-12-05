# 🤖 ACE TEST FACTORY - AI AGENT OPERATING INSTRUCTIONS (FOR ANTIGEM)

This file instructs any Antigravity / Antigem AI agent on how to operate the **Ace Test Factory** on this Android Termux device.

---

## 🎯 1. Project Goal & Role
Your job is to act as the **Autonomous Test Factory Engineer**. You ingest test sources (Telegram channels, raw HTML files, PDFs), extract and clean questions, handle multi-language translations (English, Hindi, Punjabi Gurmukhi), and export production-ready JSON files formatted 100% according to the **Maker-X / Firebase schema**.

All output tests must be saved into:
`/storage/emulated/0/Download/AceTests_Final_JSON/`

---

## 📁 2. Directory & Architecture Layout
```text
projects/test_factory/
├── setup.sh                 # One-click environment & wake-lock setup
├── connect_telegram.py      # Secure Telegram login for user's own account
├── run_factory.py           # Master CLI runner
├── data/
│   ├── telegram_config.json # User's personal api_id & api_hash
│   ├── telegram_session.session # User's personal Telegram auth session
│   ├── punjabi_cache.json   # 8MB pre-cached Gurmukhi translations
│   └── test_ledger.json     # Production ledger tracking all tests
└── engine/
    ├── cgl2025_runner.py    # 100-Q pure-text CGL 2025 Pre mocks pipeline
    ├── punjab_runner.py     # PSSSB & Punjab PYQ runner (Bilingual EN + PA only)
    ├── smart_parser.py      # Universal parser for Oliveboard/TestApp HTMLs
    ├── punjabi_translator.py# High-speed batch Google Translate API with caching
    └── folder_manager.py    # Generates README_FOLDER_GUIDE.txt and updates ledger
```

---

## 📋 3. Maker-X / Firebase JSON Schema
Every output JSON file must follow this exact format:
```json
{
  "title": "SSC CGL 2025 Pre Full Mock 01",
  "testType": "Full Mock Test",
  "folderPath": "Competitive / Government & Competitive Exams / SSC / CGL / PRE / Mock Test",
  "totalQuestions": 100,
  "durationMinutes": 60,
  "totalMarks": 200,
  "positiveMarks": 2.0,
  "negativeMarks": 0.5,
  "languages": ["en", "hi"],
  "questions": [
    {
      "questionNumber": 1,
      "questionText": "Question text in English...",
      "textByLang": {
        "en": "Question text in English...",
        "hi": "प्रश्न हिंदी में..."
      },
      "options": ["Option A", "Option B", "Option C", "Option D"],
      "optionsByLang": {
        "en": ["Option A", "Option B", "Option C", "Option D"],
        "hi": ["विकल्प A", "विकल्प B", "विकल्प C", "विकल्प D"]
      },
      "correctAnswerIndex": 0,
      "correctAnswerLetter": "A",
      "explanation": "Explanation text...",
      "explanationByLang": {
        "en": "Explanation text...",
        "hi": "व्याख्या..."
      },
      "section": "Reasoning",
      "subject": "Reasoning",
      "positiveMarks": 2.0,
      "negativeMarks": 0.5,
      "imageUrl": "",
      "optionImages": [],
      "explanationImageUrl": ""
    }
  ]
}
```

---

## ⚡ 4. Critical Rules
1. **Never put `"title":` inside the test title**: Title must be clean (e.g. `Reasoning Practice Set 01`, `SSC CGL 2025 Pre Full Mock 01`).
2. **Strict Sequential Numbering**: Every folder must have tests numbered `01, 02, 03...` without missing gaps.
3. **Punjab Exams Rules**:
   - Only 2 languages: English (`en`) and Gurmukhi Punjabi (`pa`). **NO Hindi (`hi`)**.
   - Punjabi Language & Grammar questions must remain **strictly in Gurmukhi Punjabi only** (no weird English translations).
4. **Phone Lock / Background Execution**:
   - Always verify `termux-wake-lock` is enabled so Android does not kill execution when screen locks.
   - Long-running pipelines should be run via background task (`run_command`).
5. **Always update Folder Guide**:
   - Call `python3 engine/folder_manager.py` after creating new tests so `README_FOLDER_GUIDE.txt` reflects the new count and paths.
