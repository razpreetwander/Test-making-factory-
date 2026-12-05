#!/usr/bin/env python3
"""
Portable path resolution across Termux Android, local Linux/macOS, and GitHub Actions CI.
"""

import os
import tempfile

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(KIT_ROOT, "data")
INBOX_DIR = os.path.join(KIT_ROOT, "inbox_pdfs")
DEFAULT_REPO_OUTPUT = os.path.join(KIT_ROOT, "output_tests")
LEDGER_FILE = os.path.join(DATA_DIR, "test_ledger.json")


def _is_writable_dir(path):
    try:
        if os.path.isdir(path):
            return os.access(path, os.W_OK)
        parent = os.path.dirname(path)
        return os.path.isdir(parent) and os.access(parent, os.W_OK)
    except Exception:
        return False


def get_tmp_dir():
    """Return Termux-safe or standard temp directory (never hardcoded /tmp on Android)."""
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


def get_final_json_dir():
    """
    Resolve final output directory for generated Maker-X JSON tests:
    1. ACE_FINAL_JSON_DIR env override (always wins)
    2. GitHub Actions CI -> <repo>/output_tests
    3. Android Termux -> /storage/emulated/0/Download/AceTests_Final_JSON if writable
    4. Fallback -> <repo>/output_tests
    """
    env_dir = os.environ.get("ACE_FINAL_JSON_DIR")
    if env_dir:
        return env_dir
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return DEFAULT_REPO_OUTPUT
    android_dl = "/storage/emulated/0/Download"
    if _is_writable_dir(android_dl):
        return os.path.join(android_dl, "AceTests_Final_JSON")
    return DEFAULT_REPO_OUTPUT


def get_raw_html_dir():
    """Resolve raw HTML download directory."""
    env_dir = os.environ.get("ACE_RAW_HTML_DIR")
    if env_dir:
        return env_dir
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return os.path.join(KIT_ROOT, "raw_html")
    android_dl = "/storage/emulated/0/Download"
    if _is_writable_dir(android_dl):
        return os.path.join(android_dl, "AceTests_Raw_HTML")
    return os.path.join(KIT_ROOT, "raw_html")


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path
