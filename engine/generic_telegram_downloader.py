#!/usr/bin/env python3
import os
import sys
import json
import asyncio
from datetime import datetime

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from paths import DATA_DIR, get_final_json_dir, get_raw_html_dir
from smart_parser import parse_html_test, is_photo_only_test
from folder_manager import update_folder_guide, load_ledger, save_ledger

CONFIG_FILE = os.path.join(DATA_DIR, "telegram_config.json")
SESSION_FILE = os.path.join(DATA_DIR, "telegram_session")
RAW_BASE = get_raw_html_dir()
FINAL_BASE = get_final_json_dir()

try:
    from telethon import TelegramClient
except ImportError:
    print("❌ Telethon not installed.")
    sys.exit(1)

async def download_from_channel(channel_name, limit=20, search_query=None):
    if not os.path.exists(CONFIG_FILE):
        print("❌ Telegram not configured! Run connect_telegram.py first.")
        return

    with open(CONFIG_FILE, "r") as f:
        cfg = json.load(f)

    client = TelegramClient(SESSION_FILE, cfg["api_id"], cfg["api_hash"])
    await client.start()
    
    print(f"📡 Connecting to channel: {channel_name}...")
    channel = await client.get_entity(channel_name)

    os.makedirs(RAW_BASE, exist_ok=True)
    os.makedirs(FINAL_BASE, exist_ok=True)

    print(f"📥 Searching/downloading latest {limit} tests...")
    count = 0
    ledger = load_ledger()

    async for msg in client.iter_messages(channel, limit=limit, search=search_query):
        if msg.file and msg.file.name and msg.file.name.lower().endswith(".html"):
            fname = msg.file.name
            raw_path = os.path.join(RAW_BASE, f"{msg.id}_{fname}")
            
            if not os.path.exists(raw_path):
                print(f"  ⬇️ Downloading #{msg.id} ({fname})...")
                await client.download_media(msg, file=raw_path)

            try:
                with open(raw_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()

                if is_photo_only_test(content):
                    print(f"  ⚠️ Skipping #{msg.id}: Pure photo test.")
                    continue

                res = parse_html_test(raw_path)
                if res:
                    clean_title = res.get("title", f"Mock_Test_{msg.id}")
                    clean_fname = f"Test_{msg.id}.json"
                    dest_folder = os.path.join(FINAL_BASE, "General_Mocks")
                    os.makedirs(dest_folder, exist_ok=True)
                    out_path = os.path.join(dest_folder, clean_fname)

                    with open(out_path, "w", encoding="utf-8") as out_f:
                        json.dump(res, out_f, indent=2, ensure_ascii=False)

                    ledger.setdefault("tests", {})[os.path.splitext(clean_fname)[0]] = {
                        "title": clean_title,
                        "category": "General_Mocks",
                        "test_type": "Mock Test",
                        "folder_path": "Competitive / General Mocks",
                        "total_questions": res.get("totalQuestions", 0),
                        "output_json": out_path,
                        "status": "READY_FOR_UPLOAD"
                    }
                    save_ledger(ledger)
                    count += 1
                    print(f"  ✅ Saved: {clean_fname} ({res.get('totalQuestions')} Qs)")
            except Exception as e:
                print(f"  ❌ Error processing #{msg.id}: {e}")

    update_folder_guide()
    print(f"\n🎉 Finished! Processed {count} tests.")

if __name__ == "__main__":
    ch = sys.argv[1] if len(sys.argv) > 1 else "htmlopentest"
    lim = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 10
    q = sys.argv[3] if len(sys.argv) > 3 else None
    asyncio.run(download_from_channel(ch, limit=lim, search_query=q))
