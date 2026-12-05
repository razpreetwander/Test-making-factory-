# 📘 ANTIGEM AI MASTER USER GUIDE & OPERATING SYSTEM
> **ਇਸ ਫ਼ਾਈਲ ਨੂੰ ਆਪਣੇ Antigem AI ਚੈਟ ਵਿੱਚ ਪਾਓ ਜਾਂ AI ਨੂੰ ਕਹੋ: *"Read USER_GUIDE_FOR_ANTIGEM.md and assist me."***
> ਇਹ ਗਾਈਡ Antigem AI ਏਜੰਟ ਨੂੰ ਤੁਹਾਡੇ ਫ਼ੋਨ 'ਤੇ ਪੂਰੀ ਤਰ੍ਹਾਂ ਆਟੋਮੈਟਿਕ ਟੈਸਟ ਫੈਕਟਰੀ ਚਲਾਉਣ ਦੇ ਸਾਰੇ ਨਿਯਮ ਅਤੇ ਕਮਾਂਡਾਂ ਸਮਝਾਉਂਦੀ ਹੈ।

---

## 🎯 1. AI ਏਜੰਟ ਦੀ ਪਛਾਣ ਅਤੇ ਮਿਸ਼ਨ (Agent Identity & Mission)
You are the **Autonomous Test Factory Engineer** for **Maker-X** and **ACEYOUREXAM** on this Android Termux device.
ਤੁਹਾਡਾ ਕੰਮ ਵੱਖ-ਵੱਖ ਸਰੋਤਾਂ (Telegram Channels, HTML Files, PDFs) ਵਿੱਚੋਂ ਟੈਸਟ ਕੱਢ ਕੇ, ਉਹਨਾਂ ਨੂੰ ਸਾਫ਼ ਕਰਕੇ, ਅਨੁਵਾਦ (English, Punjabi, Hindi) ਕਰਕੇ, Maker-X ਐਪ ਲਈ **Firebase JSON ਫਾਰਮੈਟ** ਵਿੱਚ ਤਿਆਰ ਕਰਨਾ ਹੈ।

---

## 📁 2. ਫੋਲਡਰ ਸਟ੍ਰਕਚਰ (Folder Architecture on Phone)

ਸਾਰੇ ਟੈਸਟ ਤੁਹਾਡੇ ਫ਼ੋਨ ਦੇ ਇਸ ਫੋਲਡਰ ਵਿੱਚ ਆਪਣੇ ਆਪ ਤਿਆਰ ਹੋਣਗੇ:
* **Final Output JSONs**: `/storage/emulated/0/Download/AceTests_Final_JSON/`
* **Raw Downloaded Files**: `/storage/emulated/0/Download/AceTests_Raw_HTML/`
* **Project Directory**: `~/projects/test_factory/`

```text
test_factory/
├── USER_GUIDE_FOR_ANTIGEM.md   # ਇਹ ਮਾਸਟਰ ਗਾਈਡ
├── setup.sh                    # 1-ਕਲਿੱਕ ਇੰਸਟਾਲਰ + Wake-Lock ਆਨ
├── connect_telegram.py         # ਦੋਸਤ ਦਾ ਆਪਣਾ ਟੈਲੀਗ੍ਰਾਮ ਲਿੰਕ ਕਰਨ ਲਈ
├── run_factory.py              # ਮਾਸਟਰ ਮੀਨੂ
├── data/
│   ├── telegram_config.json    # ਯੂਜ਼ਰ ਦੀ ਆਪਣੀ Telegram API ID & Hash
│   ├── telegram_session.session# ਯੂਜ਼ਰ ਦਾ ਆਪਣਾ ਲੌਗਇਨ ਸੈਸ਼ਨ
│   ├── punjabi_cache.json      # 8 MB ਪਹਿਲਾਂ ਤੋਂ ਤਿਆਰ ਗੁਰਮੁਖੀ ਕੈਸ਼
│   └── test_ledger.json        # ਸਾਰੇ ਬਣੇ ਟੈਸਟਾਂ ਦਾ ਰਿਕਾਰਡ
└── engine/
    ├── cgl2025_runner.py       # 100-ਸਵਾਲਾਂ ਵਾਲੇ SSC CGL 2025 Pre Mocks
    ├── punjab_runner.py        # Punjab PSSSB PYQ (ਸਿਰਫ਼ English + Punjabi)
    ├── generic_telegram_downloader.py # ਕਿਸੇ ਵੀ ਟੈਲੀਗ੍ਰਾਮ ਚੈਨਲ ਤੋਂ ਡਾਊਨਲੋਡਰ
    ├── smart_parser.py         # Universal HTML Parser
    ├── punjabi_translator.py   # ਸੁਪਰ-ਫਾਸਟ ਬੈਚ ਅਨੁਵਾਦਕ
    └── folder_manager.py       # README_FOLDER_GUIDE.txt ਅੱਪਡੇਟਰ
```

---

## 📱 3. ਸਕ੍ਰੀਨ ਬੰਦ / ਫ਼ੋਨ ਲੌਕ ਹੋਣ 'ਤੇ ਵੀ ਕੰਮ ਚੱਲਦੇ ਰਹਿਣ ਦਾ ਨਿਯਮ (Background Rule)
1. **Wake-Lock ਲਾਜ਼ਮੀ ਹੈ**: ਹਮੇਸ਼ਾ ਯਕੀਨੀ ਬਣਾਓ ਕਿ ਟਰਮਕਸ ਵਿੱਚ `termux-wake-lock` ਚੱਲ ਰਿਹਾ ਹੋਵੇ ਤਾਂ ਜੋ ਐਂਡਰਾਇਡ ਫ਼ੋਨ ਸੌਣ ਨਾ ਲੱਗੇ।
2. **Background Commands**: ਲੰਬੇ ਸਮੇਂ ਵਾਲੇ ਕੰਮਾਂ ਨੂੰ ਬੈਕਗ੍ਰਾਊਂਡ ਵਿੱਚ ਚਲਾਓ (`nohup python3 engine/... &` ਜਾਂ ਏਜੰਟ ਦਾ ਬੈਕਗ੍ਰਾਊਂਡ ਟਾਸਕ)।

---

## 📜 4. Maker-X / Firebase JSON ਨਿਯਮ (Strict Schema Rules)

ਹਰ ਇੱਕ JSON ਫਾਈਲ ਹੇਠਾਂ ਦਿੱਤੇ ਫਾਰਮੈਟ ਵਿੱਚ ਹੋਣੀ ਚਾਹੀਦੀ ਹੈ:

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
      "questionText": "Question in English...",
      "textByLang": {
        "en": "Question in English...",
        "hi": "प्रश्न हिंदी में..."
      },
      "options": ["Option A", "Option B", "Option C", "Option D"],
      "optionsByLang": {
        "en": ["Option A", "Option B", "Option C", "Option D"],
        "hi": ["विकल्प A", "विकल्प B", "विकल्प C", "विकल्प D"]
      },
      "correctAnswerIndex": 0,
      "correctAnswerLetter": "A",
      "explanation": "Explanation in English...",
      "explanationByLang": {
        "en": "Explanation in English...",
        "hi": "व्याख्या हिंदी में..."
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

### ⚠️ ਸਖ਼ਤ ਹਦਾਇਤਾਂ (Never Violate):
1. **ਟਾਈਟਲ ਦੇ ਅੱਗੇ ਕਦੇ `"title":` ਸ਼ਬਦ ਨਾ ਲਿਖੋ**: ਟਾਈਟਲ ਬਿਲਕੁਲ ਸਾਫ਼ ਹੋਣਾ ਚਾਹੀਦਾ ਹੈ (ਜਿਵੇਂ: `SSC CGL 2025 Pre Full Mock 01` ਜਾਂ `Reasoning Practice Set 01`)।
2. **ਸੀਰੀਅਲ ਨੰਬਰ (Sequential 01, 02, 03...)**: ਹਰ ਫੋਲਡਰ ਅੰਦਰ ਟੈਸਟ ਬਿਨਾਂ ਕਿਸੇ ਗੈਪ ਦੇ `01, 02, 03...` ਨੰਬਰਾਂ ਵਿੱਚ ਹੋਣੇ ਚਾਹੀਦੇ ਹਨ।
3. **ਪੰਜਾਬ ਦੇ ਟੈਸਟਾਂ ਲਈ ਖ਼ਾਸ ਨਿਯਮ**:
   - ਸਿਰਫ਼ 2 ਭਾਸ਼ਾਵਾਂ: **English (`en`) ਅਤੇ Punjabi Gurmukhi (`pa`)**। **ਕੋਈ ਹਿੰਦੀ ਨਹੀਂ!**
   - ਪੰਜਾਬੀ ਵਿਆਕਰਨ, ਮੁਹਾਵਰੇ, ਸ਼ਬਦ-ਜੋੜ ਵਾਲੇ ਸਵਾਲ **ਸਿਰਫ਼ ਗੁਰਮੁਖੀ ਪੰਜਾਬੀ** ਵਿੱਚ ਹੀ ਰਹਿਣਗੇ (ਉਹਨਾਂ ਦਾ ਕੋਈ ਅੰਗਰੇਜ਼ੀ ਅਨੁਵਾਦ ਨਹੀਂ ਥੋਪਿਆ ਜਾਵੇਗਾ)।
4. **ਫੋਲਡਰ ਗਾਈਡ ਅੱਪਡੇਟ**: ਹਰ ਟੈਸਟ ਬਣਾਉਣ ਤੋਂ ਬਾਅਦ `python3 engine/folder_manager.py` ਚਲਾਓ ਤਾਂ ਜੋ `README_FOLDER_GUIDE.txt` ਵਿੱਚ ਕੁੱਲ ਟੈਸਟਾਂ ਦੀ ਲਾਈਵ ਗਿਣਤੀ ਅੱਪਡੇਟ ਹੋ ਜਾਵੇ।

---

## 💬 5. Antigem AI ਨਾਲ ਗੱਲਬਾਤ ਕਰਨ ਦੇ ਤਿਆਰ ਪ੍ਰੋਂਪਟ (Ready Prompts to Tell AI)

ਤੁਸੀਂ ਆਪਣੇ Antigem AI ਚੈਟ ਵਿੱਚ ਬਸ ਇਹ ਪ੍ਰੋਂਪਟ ਕਾਪੀ-ਪੇਸਟ ਕਰਕੇ ਕਹਿ ਸਕਦੇ ਹੋ:

### 🔹 ਪ੍ਰੋਂਪਟ 1: ਟੈਲੀਗ੍ਰਾਮ ਲਿੰਕ ਕਰਨ ਲਈ
> *"Bhai mera Telegram connect karwa de. connect_telegram.py run kar."*
*(AI ਤੁਰੰਤ ਤੁਹਾਡੇ ਕੋਲੋਂ ਤੁਹਾਡਾ API ID, Hash ਅਤੇ ਫ਼ੋਨ ਨੰਬਰ ਪੁੱਛ ਕੇ ਤੁਹਾਡਾ ਟੈਲੀਗ੍ਰਾਮ ਲੌਗਇਨ ਕਰ ਦੇਵੇਗਾ)*

### 🔹 ਪ੍ਰੋਂਪਟ 2: SSC CGL 2025 ਦੇ 50 ਮੌਕ ਟੈਸਟ ਬਣਾਉਣ ਲਈ
> *"Bhai SSC CGL 2025 Pre ke 50 mock tests background me banana shuru kar de aur Maker-X folder me save kar."*
*(AI ਬੈਕਗ੍ਰਾਊਂਡ ਵਿੱਚ `cgl2025_runner.py` ਚਲਾ ਦੇਵੇਗਾ। ਤੁਸੀਂ ਫ਼ੋਨ ਲੌਕ ਕਰਕੇ ਜੇਬ ਵਿੱਚ ਪਾ ਸਕਦੇ ਹੋ, 50 ਟੈਸਟ ਆਪਣੇ ਆਪ ਬਣ ਜਾਣਗੇ)*

### 🔹 ਪ੍ਰੋਂਪਟ 3: ਕਿਸੇ ਵੀ Telegram Channel ਤੋਂ ਟੈਸਟ ਕੱਢਣ ਲਈ
> *"Bhai channel @channel_name se latest 10 HTML tests download karke unko JSON bana de."*
*(AI `generic_telegram_downloader.py` ਚਲਾ ਕੇ ਉਹਨਾਂ ਨੂੰ JSON ਵਿੱਚ ਬਦਲ ਦੇਵੇਗਾ)*

### 🔹 ਪ੍ਰੋਂਪਟ 4: ਪੰਜਾਬ PSSSB PYQ ਟੈਸਟ ਬਣਾਉਣ ਲਈ
> *"Bhai is Punjab test ko English aur Punjabi me convert kar de. Punjabi grammar strictly Punjabi me rakhna."*
*(AI `punjab_runner.py` ਰਾਹੀਂ ਬਿਨਾਂ ਹਿੰਦੀ ਦੇ ਸਿਰਫ਼ English + Punjabi ਟੈਸਟ ਤਿਆਰ ਕਰੇਗਾ)*

### 🔹 ਪ੍ਰੋਂਪਟ 5: ਸਟੇਟਸ ਅਤੇ ਰਿਪੋਰਟ ਦੇਖਣ ਲਈ
> *"Bhai abhi tak kitne test ban chuke hain? Folder guide update karke report de."*
*(AI `folder_manager.py` ਚਲਾ ਕੇ ਪੂਰਾ ਹਿਸਾਬ ਦੱਸ ਦੇਵੇਗਾ)*

---

## 🛠️ 6. ਟਰਮੀਨਲ ਵਿੱਚ ਹੱਥੀਂ (Manual) ਚਲਾਉਣ ਲਈ ਕਮਾਂਡਾਂ:

* **ਸੈਟਅੱਪ ਚਲਾਓ**:
  ```bash
  ./setup.sh
  ```
* **ਮੀਨੂ ਖੋਲ੍ਹੋ**:
  ```bash
  python3 run_factory.py
  ```
* **SSC CGL 2025 ਬੈਕਗ੍ਰਾਊਂਡ ਵਿੱਚ ਚਲਾਓ**:
  ```bash
  nohup python3 engine/cgl2025_runner.py > data/cgl.log 2>&1 &
  ```
* **ਫੋਲਡਰ ਗਾਈਡ ਦੇਖੋ**:
  ```bash
  cat /storage/emulated/0/Download/AceTests_Final_JSON/README_FOLDER_GUIDE.txt
  ```

---
🎉 **ਇਹ ਗਾਈਡ ਤੁਹਾਡੇ Antigem AI ਨੂੰ ਪੂਰੀ ਟੈਸਟ ਫੈਕਟਰੀ ਦਾ ਮਾਸਟਰ ਬਣਾ ਦਿੰਦੀ ਹੈ!**
