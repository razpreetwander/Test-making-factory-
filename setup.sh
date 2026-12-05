#!/usr/bin/env bash

echo "=========================================================="
echo "    🚀 ACE TEST FACTORY - ONE-CLICK INSTALLER FOR TERMUX  "
echo "=========================================================="

echo "📱 1. Setting up Wake-Lock (Phone lock hone par bhi chalta rahe)..."
if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock
    echo "✅ Termux Wake-Lock Enabled! Screen band hone par bhi background me chalega."
else
    echo "ℹ️ Note: Not running in Termux or wake-lock already active."
fi

echo "📁 2. Creating Maker-X phone directories..."
mkdir -p /storage/emulated/0/Download/AceTests_Raw_HTML
mkdir -p /storage/emulated/0/Download/AceTests_Final_JSON

echo "📦 3. Checking Python dependencies..."
python3 -m pip install telethon requests --quiet 2>/dev/null || pip install telethon requests

chmod +x *.py engine/*.py 2>/dev/null

echo "🔐 4. Connecting your personal Telegram account..."
python3 connect_telegram.py

echo ""
echo "=========================================================="
echo "🎉 INSTALLATION COMPLETE!"
echo "👉 Factory shuru karne ke liye: python3 run_factory.py"
echo "👉 Antigem AI agent se bolne ke liye INSTRUCTIONS_FOR_ANTIGEM_AI.md padhein."
echo "=========================================================="
