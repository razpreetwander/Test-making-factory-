#!/usr/bin/env python3
"""
Cloudinary image uploader supporting both:
1. Signed uploads (api_key + api_secret or CLOUDINARY_URL) for local files, raw bytes, and URLs
2. Unsigned upload_preset fallback
Reads credentials from CLOUDINARY_URL / CLOUDINARY_* env vars or gitignored data/cloudinary_config.json.
"""

import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from paths import DATA_DIR, ensure_dir

ensure_dir(DATA_DIR)
CONFIG_FILE = os.path.join(DATA_DIR, "cloudinary_config.json")
CACHE_FILE = os.path.join(DATA_DIR, "cloudinary_cache.json")

CLOUD_CONFIG = {
    "enabled": False,
    "cloud_name": "",
    "api_key": "",
    "api_secret": "",
    "upload_preset": "",
    "folder": "ace_exams_v2",
}

if os.path.exists(CONFIG_FILE):
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            CLOUD_CONFIG.update(json.load(f))
    except Exception:
        pass


def _load_env_overrides():
    cfg = dict(CLOUD_CONFIG)
    c_url = os.environ.get("CLOUDINARY_URL", "").strip()
    if c_url:
        m = re.match(r"^cloudinary://([^:]+):([^@]+)@([^/\s]+)", c_url)
        if m:
            cfg["api_key"] = m.group(1)
            cfg["api_secret"] = m.group(2)
            cfg["cloud_name"] = m.group(3)
            cfg["enabled"] = True

    if os.environ.get("CLOUDINARY_CLOUD_NAME"):
        cfg["cloud_name"] = os.environ["CLOUDINARY_CLOUD_NAME"].strip()
        cfg["enabled"] = True
    if os.environ.get("CLOUDINARY_API_KEY"):
        cfg["api_key"] = os.environ["CLOUDINARY_API_KEY"].strip()
    if os.environ.get("CLOUDINARY_API_SECRET"):
        cfg["api_secret"] = os.environ["CLOUDINARY_API_SECRET"].strip()
    if os.environ.get("CLOUDINARY_UPLOAD_PRESET"):
        cfg["upload_preset"] = os.environ["CLOUDINARY_UPLOAD_PRESET"].strip()
    if os.environ.get("CLOUDINARY_FOLDER"):
        cfg["folder"] = os.environ["CLOUDINARY_FOLDER"].strip()
    return cfg


def is_configured():
    cfg = _load_env_overrides()
    has_signed = bool(cfg.get("cloud_name") and cfg.get("api_key") and cfg.get("api_secret"))
    has_unsigned = bool(cfg.get("cloud_name") and cfg.get("upload_preset"))
    return bool(cfg.get("enabled", True) and (has_signed or has_unsigned))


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
        tmp_path = CACHE_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(copy_cache, f, indent=2)
        os.replace(tmp_path, CACHE_FILE)
    except Exception:
        pass


def _sign_params(params, api_secret):
    filtered = {k: str(v) for k, v in params.items() if v is not None and str(v) != ""}
    to_sign = "&".join(f"{k}={filtered[k]}" for k in sorted(filtered.keys())) + api_secret
    return hashlib.sha1(to_sign.encode("utf-8")).hexdigest()


def upload_bytes(image_bytes, filename="diagram.png", folder=None, public_id=None):
    """Upload raw image bytes (PNG/JPG) to Cloudinary using signed or unsigned config."""
    cfg = _load_env_overrides()
    if not is_configured():
        return ""

    digest = hashlib.sha256(image_bytes).hexdigest()
    cache_key = f"sha256:{digest}"
    with cache_lock:
        if cache_key in cloudinary_cache:
            return cloudinary_cache[cache_key]

    cloud_name = cfg["cloud_name"]
    endpoint = f"https://api.cloudinary.com/v1_1/{cloud_name}/image/upload"
    target_folder = folder or cfg.get("folder") or "ace_exams_v2"

    data = {"folder": target_folder}
    if public_id:
        data["public_id"] = public_id

    if cfg.get("api_key") and cfg.get("api_secret"):
        data["timestamp"] = str(int(time.time()))
        data["signature"] = _sign_params(data, cfg["api_secret"])
        data["api_key"] = cfg["api_key"]
    elif cfg.get("upload_preset"):
        data["upload_preset"] = cfg["upload_preset"]
    else:
        return ""

    for attempt in range(2):
        try:
            resp = requests.post(
                endpoint,
                data=data,
                files={"file": (filename, image_bytes)},
                timeout=30,
            )
            if resp.status_code == 200:
                secure_url = resp.json().get("secure_url", "")
                if secure_url:
                    with cache_lock:
                        cloudinary_cache[cache_key] = secure_url
                    save_cache()
                    return secure_url
        except Exception:
            if attempt == 0:
                time.sleep(1.0)
    return ""


def upload_local_file(file_path, folder=None, public_id=None):
    if not os.path.isfile(file_path):
        return ""
    with open(file_path, "rb") as f:
        return upload_bytes(f.read(), filename=os.path.basename(file_path), folder=folder, public_id=public_id)


def upload_single_image(img_url):
    cfg = _load_env_overrides()
    if not is_configured():
        return img_url
    if not img_url:
        return img_url
    if os.path.isfile(img_url):
        res = upload_local_file(img_url)
        return res or img_url
    if not img_url.startswith("http"):
        return img_url

    with cache_lock:
        if img_url in cloudinary_cache:
            return cloudinary_cache[img_url]

    cloud_name = cfg["cloud_name"]
    endpoint = f"https://api.cloudinary.com/v1_1/{cloud_name}/image/upload"
    data = {
        "file": img_url,
        "folder": cfg.get("folder") or "ace_exams_v2",
    }
    if cfg.get("api_key") and cfg.get("api_secret"):
        sign_fields = {"folder": data["folder"], "timestamp": str(int(time.time()))}
        data["timestamp"] = sign_fields["timestamp"]
        data["signature"] = _sign_params(sign_fields, cfg["api_secret"])
        data["api_key"] = cfg["api_key"]
    elif cfg.get("upload_preset"):
        data["upload_preset"] = cfg["upload_preset"]
    else:
        return img_url

    try:
        resp = requests.post(endpoint, data=data, timeout=25)
        if resp.status_code == 200:
            secure_url = resp.json().get("secure_url")
            if secure_url:
                with cache_lock:
                    cloudinary_cache[img_url] = secure_url
                return secure_url
    except Exception:
        pass
    return img_url


def batch_upload(urls):
    if not is_configured():
        return {u: u for u in urls if u}

    unique = list(set(u for u in urls if u and (u.startswith("http") or os.path.isfile(u))))
    with cache_lock:
        pending = [u for u in unique if u not in cloudinary_cache]
    if pending:
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(upload_single_image, pending))
        save_cache()
    return {u: cloudinary_cache.get(u, u) for u in unique}


def get_cached_url(img_url):
    with cache_lock:
        return cloudinary_cache.get(img_url, img_url)
