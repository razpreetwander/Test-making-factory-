#!/usr/bin/env python3
import os
import sys
import json
import asyncio

KIT_ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(KIT_ROOT, "data")
CONFIG_FILE = os.path.join(DATA_DIR, "telegram_config.json")
SESSION_FILE = os.path.join(DATA_DIR, "telegram_session")
os.makedirs(DATA_DIR, exist_ok=True)

try:
    from telethon import TelegramClient
except ImportError:
    print("\n❌ Telethon library is not installed.")
    print("👉 Please run: pip install telethon\n")
    sys.exit(1)

async def setup():
    print("\n=======================================================")
    print("      🚀 TELEGRAM ACCOUNT SETUP FOR ACE TEST FACTORY   ")
    print("=======================================================")
    print("ਇਹ ਸੈਟਅੱਪ ਸਿਰਫ਼ ਇੱਕ ਵਾਰ ਕਰਨਾ ਪਵੇਗਾ।")
    print("ਤੁਹਾਡਾ ਡਾਟਾ ਤੁਹਾਡੇ ਆਪਣੇ ਫ਼ੋਨ 'ਤੇ ਹੀ ਸੁਰੱਖਿਅਤ ਰਹੇਗਾ।\n")

    cfg = {}
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}

    api_id = cfg.get("api_id")
    api_hash = cfg.get("api_hash")

    if not api_id or not api_hash:
        print("📌 ਜੇਕਰ ਤੁਹਾਡੇ ਕੋਲ API ID ਅਤੇ Hash ਨਹੀਂ ਹੈ:")
        print("   1. ਬ੍ਰਾਊਜ਼ਰ ਵਿੱਚ https://my.telegram.org ਖੋਲ੍ਹੋ।")
        print("   2. ਆਪਣਾ ਫ਼ੋਨ ਨੰਬਰ ਭਰ ਕੇ ਲੌਗਇਨ ਕਰੋ।")
        print("   3. 'API development tools' 'ਤੇ ਕਲਿੱਕ ਕਰਕੇ API ID ਅਤੇ Hash ਕਾਪੀ ਕਰੋ।\n")
        
        while not api_id:
            val = input("Enter your Telegram API ID (numbers only): ").strip()
            if val.isdigit():
                api_id = int(val)
            else:
                print("❌ API ID ਸਿਰਫ਼ ਨੰਬਰ ਹੋਣੀ ਚਾਹੀਦੀ ਹੈ!")

        while not api_hash:
            val = input("Enter your Telegram API Hash: ").strip()
            if len(val) >= 16:
                api_hash = val
            else:
                print("❌ ਕਿਰਪਾ ਕਰਕੇ ਸਹੀ API Hash ਭਰੋ!")

        cfg["api_id"] = api_id
        cfg["api_hash"] = api_hash
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        print("✅ Telegram Config ਸੇਵ ਹੋ ਗਈ ਹੈ!")

    print("\n🔐 ਹੁਣ ਤੁਹਾਡਾ Telegram ਅਕਾਊਂਟ ਲੌਗਇਨ ਕੀਤਾ ਜਾ ਰਿਹਾ ਹੈ...")
    client = TelegramClient(SESSION_FILE, api_id, api_hash)
    await client.start()
    
    me = await client.get_me()
    print("\n=======================================================")
    print(f"🎉 ਵਧਾਈਆਂ! Telegram ਸਫਲਤਾਪੂਰਵਕ ਕਨੈਕਟ ਹੋ ਗਿਆ ਹੈ!")
    print(f"👤 User: {me.first_name} (@{me.username or 'No username'})")
    print(f"📱 Phone: +{me.phone}")
    print("=======================================================\n")
    await client.disconnect()

if __name__ == "__main__":
    asyncio.run(setup())
