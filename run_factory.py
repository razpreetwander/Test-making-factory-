#!/usr/bin/env python3
import os
import sys
import subprocess

KIT_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from folder_manager import update_folder_guide

def show_menu():
    print("\n=======================================================")
    print("      🏭 ACE TEST FACTORY - MASTER AUTOMATION HUB      ")
    print("=======================================================")
    print("1. 🚀 Run SSC CGL 2025 Pre Full Mocks Pipeline (50 Tests)")
    print("2. 🌾 Process Punjab PSSSB PYQ Tests (English + Punjabi)")
    print("3. 📥 Download & Convert From Custom Telegram Channel")
    print("4. 🔐 Link / Re-connect Telegram Account")
    print("5. 📊 Update Folder Guide & Show Total Inventory")
    print("0. ❌ Exit")
    print("=======================================================")

def main():
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        if cmd == "cgl2025":
            subprocess.run([sys.executable, os.path.join(KIT_ROOT, "engine/cgl2025_runner.py")])
        elif cmd == "update":
            update_folder_guide()
        elif cmd == "telegram":
            subprocess.run([sys.executable, os.path.join(KIT_ROOT, "connect_telegram.py")])
        else:
            print("Unknown argument. Run without arguments for interactive menu.")
        return

    while True:
        show_menu()
        choice = input("👉 ਚੁਣੋ (Choose option 0-5): ").strip()
        if choice == "1":
            print("\n🚀 Starting SSC CGL 2025 Pre Full Mocks Pipeline...")
            subprocess.run([sys.executable, os.path.join(KIT_ROOT, "engine/cgl2025_runner.py")])
        elif choice == "2":
            h_path = input("Enter path to Punjab HTML file: ").strip()
            if os.path.exists(h_path):
                out_name = input("Enter output JSON name (e.g., PSSSB_PYQ_01.json): ").strip()
                t_title = input("Enter clean test title: ").strip()
                subprocess.run([sys.executable, os.path.join(KIT_ROOT, "engine/punjab_runner.py"), h_path, out_name, t_title])
            else:
                print("❌ File does not exist!")
        elif choice == "3":
            ch = input("Enter Telegram channel username (e.g. htmlopentest): ").strip()
            lim = input("How many tests to download (default 10): ").strip() or "10"
            subprocess.run([sys.executable, os.path.join(KIT_ROOT, "engine/generic_telegram_downloader.py"), ch, lim])
        elif choice == "4":
            subprocess.run([sys.executable, os.path.join(KIT_ROOT, "connect_telegram.py")])
        elif choice == "5":
            update_folder_guide()
        elif choice == "0":
            print("ਅਲਵਿਦਾ! ਖਿਆਲ ਰੱਖਣਾ! 👋")
            break
        else:
            print("❌ ਗਲਤ ਚੋਣ! ਕਿਰਪਾ ਕਰਕੇ 0 ਤੋਂ 5 ਦਰਮਿਆਨ ਚੁਣੋ।")

if __name__ == "__main__":
    main()
