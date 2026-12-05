#!/usr/bin/env python3
import json
import os
import urllib.request
import urllib.parse
import threading
from concurrent.futures import ThreadPoolExecutor

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(KIT_ROOT, "data")
CONFIG_FILE = os.path.join(DATA_DIR, "cloudinary_config.json")
CACHE_FILE = os.path.join(DATA_DIR, "cloudinary_cache.json")

CLOUD_CONFIG = {
    "enabled": False,
    "cloud_name": "",
    "upload_preset": "ml_default",
    "folder": "ace_exams_v2"
}

if os.path.exists(CONFIG_FILE):
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            CLOUD_CONFIG.update(json.load(f))
    except Exception:
        pass

cache_lock = threading.Lock()
cloudinary_cache = {}
if os.path.exists(CACHE_FILE):
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            cloudinary_cache = json.load(f)
    except Exception:
        cloudinary_cache = {}

def save_cache():
    try:
        with cache_lock:
            copy_cache = dict(cloudinary_cache)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(copy_cache, f, indent=2)
    except Exception as e:
        pass

def upload_single_image(img_url):
    if not CLOUD_CONFIG.get("enabled") or not CLOUD_CONFIG.get("cloud_name"):
        return img_url
    if not img_url or not img_url.startswith("http"):
        return img_url
    with cache_lock:
        if img_url in cloudinary_cache:
            return cloudinary_cache[img_url]
    
    cloud_name = CLOUD_CONFIG["cloud_name"]
    preset = CLOUD_CONFIG.get("upload_preset", "ml_default")
    folder = CLOUD_CONFIG.get("folder", "ace_exams_v2")

    upload_endpoint = f"https://api.cloudinary.com/v1_1/{cloud_name}/image/upload"
    post_data = urllib.parse.urlencode({
        "upload_preset": preset,
        "file": img_url,
        "folder": folder
    }).encode("utf-8")
    
    req = urllib.request.Request(upload_endpoint, data=post_data, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            secure_url = data.get("secure_url")
            if secure_url:
                with cache_lock:
                    cloudinary_cache[img_url] = secure_url
                return secure_url
    except Exception:
        pass
    return img_url

def batch_upload(urls):
    if not CLOUD_CONFIG.get("enabled") or not CLOUD_CONFIG.get("cloud_name"):
        return {u: u for u in urls if u}

    unique = list(set([u for u in urls if u and u.startswith("http")]))
    pending = []
    with cache_lock:
        pending = [u for u in unique if u not in cloudinary_cache]
    if pending:
        with ThreadPoolExecutor(max_workers=10) as executor:
            list(executor.map(upload_single_image, pending))
        save_cache()
    return {u: cloudinary_cache.get(u, u) for u in unique}

def get_cached_url(img_url):
    with cache_lock:
        return cloudinary_cache.get(img_url, img_url)
