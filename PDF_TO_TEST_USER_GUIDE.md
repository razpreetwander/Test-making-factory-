# Dost ke Liye Guide: AntiGem se PDF & Telegram Test Factory Kaise Chalayein

Is kit me wo **saare scripts, AI Skills, aur Workflow rules** hain jo humne is chat me use kiye hain — taaki aapka dost bhi **kisi bhi PDF** (jaise eBook ya Scanned TCS paper) ko AntiGem me daal kar 100% AI-verified English + Punjabi tests bana sake!

---

## Step 1: Kit ko Phone me Setup Karna
1. `Antigem_Test_Factory_Kit.zip` ko extract karke `antigem_test_factory_kit` folder ko AntiGem ke workspace me rakhein (jaise `~/projects/antigem_test_factory_kit/`).
2. Termux / AntiGem me agar scanned PDF chalani ho to `tesseract` aur `pan.traineddata` install kar lein:
   ```bash
   pkg install -y tesseract
   ```
3. Skill install karne ke liye `skills/pdf-to-test-factory/` folder ko `~/.gemini/config/skills/` me copy kar dein (ya AntiGem ko chat me seedha `skills/pdf-to-test-factory/SKILL.md` padhne ko bol dein!).

---

## Step 2: AntiGem Chat me PDF Daal kar Kya Bolna Hai? (Copy-Paste Prompt)

Jab aapka dost koi PDF AntiGem me attach kare, to bas yeh message bheje:

> **"Mere `antigem_test_factory_kit/skills/pdf-to-test-factory/SKILL.md` aur `PDF_TO_TEST_AI_WORKFLOW.md` ko padho aur bilkul usi tarah is PDF ke tests bana do:**
> - **Wake-lock me kaam karna taaki phone band hone par bhi na ruke.**
> - **Exam-wise (Exam Name + Year ke saath) alag tests banana.**
> - **Jis exam me 9 ya kam questions hon, uska alag test na banana — usse usi category ke Combined test me merge karna.**
> - **English + Gurmukhi Punjabi (bilingual, zero Hindi) rakhna, aur English Language section ko sirf English me rakhna.**
> - **Zero Cloudinary upload, aur Parallel AI verification + Zero-error audit karke `AceTests_Final_JSON/` me save karna."**

---

## Step 3: Kit ke Andar Kya-Kya Hai?
- `skills/pdf-to-test-factory/SKILL.md` — Hamari exact 5-stage AI Skill (Inspect -> Extract -> Parallel AI Verification -> `>=10 Qs` Merge -> Audit & Save).
- `PDF_TO_TEST_AI_WORKFLOW.md` — AI ke liye complete rules & token-saving tips.
- `engine/pdf_stream_lexer.py` — Digital PDFs se bina kisi bracket/word kate text aur Answer Keys nikalne ka tool.
- `engine/extract_raw_punjab_police.py` & `recover_fullres_options.py` — Scanned PDFs ke liye OCR + Green-Tick Answer Detection + Red-Watermark Removal.
- `engine/smart_parser.py` & `punjabi_translator.py` — Maker-X JSON formatter aur Punjabi translator.
- `USER_GUIDE_FOR_ANTIGEM.md` — Telegram automation setup guide.
