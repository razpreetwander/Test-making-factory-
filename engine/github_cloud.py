#!/usr/bin/env python3
"""
Offload PDF-to-Test jobs to GitHub Actions cloud compute and download outputs to the phone.
Reads GitHub PAT from GITHUB_TOKEN env var or ~/.config/test_factory/github_token (outside repo).
Never stores tokens inside git config or repository files.
"""

import argparse
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from paths import DEFAULT_REPO_OUTPUT, INBOX_DIR, ensure_dir, get_final_json_dir, get_tmp_dir

TOKEN_FILE = os.path.expanduser("~/.config/test_factory/github_token")


def get_token():
    tok = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if not tok and os.path.isfile(TOKEN_FILE):
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            tok = f.read().strip()
    if not tok:
        raise RuntimeError(
            f"GitHub token not found. Set GITHUB_TOKEN env var or save token to {TOKEN_FILE}"
        )
    return tok


def get_repo_slug():
    res = subprocess.run(
        ["git", "-C", KIT_ROOT, "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
    )
    url = res.stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    if not m:
        raise RuntimeError(f"Could not parse GitHub owner/repo from origin remote: {url}")
    return m.group(1)


def _gh_api(method, path, token, payload=None):
    url = path if path.startswith("http") else f"https://api.github.com{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "antigem-test-factory",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    last_err = None
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError:
            raise
        except Exception as err:
            last_err = err
            if attempt < 4:
                time.sleep(2 * (attempt + 1))
    raise last_err


def _git_push_with_token(token, branch="main"):
    askpass_path = os.path.join(get_tmp_dir(), f"gh_askpass_{os.getpid()}.sh")
    with open(askpass_path, "w", encoding="utf-8") as f:
        f.write('#!/usr/bin/env bash\ncase "$1" in\n  *Username*) echo "x-access-token" ;;\n  *) printf "%s\\n" "$GH_ASKPASS_TOKEN" ;;\nesac\n')
    os.chmod(askpass_path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    env = dict(os.environ)
    env["GIT_ASKPASS"] = askpass_path
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_ASKPASS_TOKEN"] = token
    try:
        cmd = [
            "git",
            "-C",
            KIT_ROOT,
            "-c",
            "http.postBuffer=524288000",
            "-c",
            "http.version=HTTP/1.1",
            "push",
            "-u",
            "origin",
            branch,
        ]
        res = subprocess.run(cmd, env=env, check=False)
        if res.returncode != 0:
            time.sleep(2)
            res = subprocess.run(cmd, env=env, check=False)
        if res.returncode != 0:
            raise RuntimeError("git push failed")
    finally:
        if os.path.exists(askpass_path):
            os.remove(askpass_path)


def _wait_for_latest_run(repo, workflow_file, token, not_before_id=0, timeout_sec=1800):
    print("⏳ Waiting for GitHub Actions run to register...", flush=True)
    run_id = None
    for _ in range(30):
        try:
            data = _gh_api("GET", f"/repos/{repo}/actions/workflows/{workflow_file}/runs?per_page=5", token)
            runs = data.get("workflow_runs", [])
            for r in runs:
                if r["id"] > not_before_id:
                    run_id = r["id"]
                    break
            if run_id:
                break
        except Exception:
            pass
        time.sleep(3)

    if not run_id:
        raise RuntimeError("Timed out waiting for GitHub Actions workflow run to start.")

    print(f"🚀 Workflow started! Run ID: {run_id} -> https://github.com/{repo}/actions/runs/{run_id}", flush=True)
    start_ts = time.time()
    while time.time() - start_ts < timeout_sec:
        try:
            run_info = _gh_api("GET", f"/repos/{repo}/actions/runs/{run_id}", token)
            status = run_info.get("status")
            conclusion = run_info.get("conclusion")
            print(f"   Status: {status} (conclusion={conclusion})", flush=True)
            if status == "completed":
                return run_info
        except Exception as err:
            print(f"   Transient poll error (retrying): {err}", flush=True)
        time.sleep(10)

    raise RuntimeError(f"Workflow run {run_id} did not finish within {timeout_sec}s.")


def download_run_artifacts(repo, run_id, token, dest_dir=None):
    dest = dest_dir or get_final_json_dir()
    ensure_dir(dest)
    arts = _gh_api("GET", f"/repos/{repo}/actions/runs/{run_id}/artifacts", token).get("artifacts", [])
    if not arts:
        print("⚠️ No artifacts found on this run.")
        return []

    import requests as _req
    extracted = []
    for art in arts:
        dl_url = art["archive_download_url"]
        resp = _req.get(
            dl_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "antigem-test-factory",
            },
            timeout=180,
            allow_redirects=True,
        )
        resp.raise_for_status()
        zip_bytes = resp.content
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            zf.extractall(dest)
            extracted.extend(zf.namelist())
        print(f"📥 Downloaded artifact '{art['name']}' -> {dest}", flush=True)
    return extracted


def _latest_run_id(repo, workflow_file, token):
    try:
        runs = _gh_api("GET", f"/repos/{repo}/actions/workflows/{workflow_file}/runs?per_page=1", token).get("workflow_runs", [])
        return runs[0]["id"] if runs else 0
    except Exception:
        return 0


def ensure_release_and_upload_asset(repo, tag, file_path, token):
    """Create (or reuse) a GitHub Release and upload a large (>95MB) file via streaming."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "antigem-test-factory",
    }
    try:
        rel = _gh_api("GET", f"/repos/{repo}/releases/tags/{tag}", token)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            rel = _gh_api(
                "POST",
                f"/repos/{repo}/releases",
                token,
                payload={"tag_name": tag, "name": f"Factory Input ({tag})", "prerelease": True},
            )
        else:
            raise

    asset_name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(file_path))
    for existing in rel.get("assets", []):
        if existing.get("name") == asset_name and existing.get("size") == os.path.getsize(file_path):
            print(f"♻️ Release asset already uploaded: {existing['browser_download_url']}", flush=True)
            return existing["browser_download_url"]
        if existing.get("name") == asset_name:
            _gh_api("DELETE", f"/repos/{repo}/releases/assets/{existing['id']}", token)

    import requests as _req
    size_mb = os.path.getsize(file_path) / (1024 * 1024)
    print(f"⬆️ Streaming {asset_name} ({size_mb:.1f} MB) to GitHub Release '{tag}'...", flush=True)
    up_url = f"https://uploads.github.com/repos/{repo}/releases/{rel['id']}/assets?name={urllib.parse.quote(asset_name)}"
    up_headers = dict(headers)
    up_headers["Content-Type"] = "application/pdf"
    up_headers["Content-Length"] = str(os.path.getsize(file_path))
    with open(file_path, "rb") as fh:
        resp = _req.post(up_url, headers=up_headers, data=fh, timeout=600)
    resp.raise_for_status()
    dl_url = resp.json()["browser_download_url"]
    print(f"✅ Uploaded release asset: {dl_url}", flush=True)
    return dl_url


def cmd_submit(args):
    token = get_token()
    repo = args.repo or get_repo_slug()
    pdf_src = os.path.abspath(args.pdf)
    if not os.path.isfile(pdf_src):
        raise FileNotFoundError(f"PDF not found: {pdf_src}")

    size_bytes = os.path.getsize(pdf_src)
    if size_bytes > 90 * 1024 * 1024:
        tag = f"inputs-{re.sub(r'[^A-Za-z0-9._-]+', '-', os.path.splitext(os.path.basename(pdf_src))[0].lower())[:45]}"
        dl_url = ensure_release_and_upload_asset(repo, tag, pdf_src, token)
        args.pdf_url = dl_url
        return cmd_dispatch_url(args)

    ensure_dir(INBOX_DIR)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(pdf_src))
    dest_pdf = os.path.join(INBOX_DIR, safe_name)
    if os.path.abspath(dest_pdf) != pdf_src:
        shutil.copy2(pdf_src, dest_pdf)

    rel_pdf = f"inbox_pdfs/{safe_name}"
    subprocess.run(["git", "-C", KIT_ROOT, "add", rel_pdf], check=True)
    status = subprocess.run(["git", "-C", KIT_ROOT, "status", "--porcelain", rel_pdf], capture_output=True, text=True).stdout.strip()
    if status:
        subprocess.run(["git", "-C", KIT_ROOT, "commit", "-m", f"Add PDF {safe_name} [skip ci]"], check=True)
        _git_push_with_token(token)

    prev_id = _latest_run_id(repo, "pdf-to-tests.yml", token)
    _gh_api(
        "POST",
        f"/repos/{repo}/actions/workflows/pdf-to-tests.yml/dispatches",
        token,
        payload={
            "ref": "main",
            "inputs": {
                "pdf_path": rel_pdf,
                "mode": args.mode,
                "chunk_size": str(args.chunk_size),
                "min_questions": str(args.min_questions),
                "languages": args.languages,
                "ocr_lang": args.ocr_lang,
                "test_type": args.test_type,
                "upload_images": args.upload_images,
                "commit_outputs": "true" if args.commit_outputs else "false",
            },
        },
    )
    print(f"☁️ Dispatched PDF '{rel_pdf}' to GitHub Actions ({repo})!")

    if args.wait:
        run_info = _wait_for_latest_run(repo, "pdf-to-tests.yml", token, not_before_id=prev_id)
        if run_info.get("conclusion") != "success":
            raise RuntimeError(f"Workflow failed with conclusion={run_info.get('conclusion')}: {run_info.get('html_url')}")
        dest = get_final_json_dir()
        download_run_artifacts(repo, run_info["id"], token, dest)
        if args.commit_outputs:
            subprocess.run(["git", "-C", KIT_ROOT, "pull", "--rebase", "origin", "main"], check=False)


def cmd_dispatch_url(args):
    token = get_token()
    repo = args.repo or get_repo_slug()
    prev_id = _latest_run_id(repo, "pdf-to-tests.yml", token)
    _gh_api(
        "POST",
        f"/repos/{repo}/actions/workflows/pdf-to-tests.yml/dispatches",
        token,
        payload={
            "ref": "main",
            "inputs": {
                "pdf_url": args.pdf_url,
                "mode": args.mode,
                "chunk_size": str(args.chunk_size),
                "min_questions": str(args.min_questions),
                "languages": args.languages,
                "ocr_lang": args.ocr_lang,
                "test_type": args.test_type,
                "upload_images": args.upload_images,
                "commit_outputs": "true" if args.commit_outputs else "false",
            },
        },
    )
    print(f"☁️ Dispatched URL job to GitHub Actions ({repo})!")
    if args.wait:
        run_info = _wait_for_latest_run(repo, "pdf-to-tests.yml", token, not_before_id=prev_id)
        if run_info.get("conclusion") != "success":
            raise RuntimeError(f"Workflow failed: {run_info.get('html_url')}")
        download_run_artifacts(repo, run_info["id"], token, get_final_json_dir())


def cmd_status(args):
    token = get_token()
    repo = args.repo or get_repo_slug()
    runs = _gh_api("GET", f"/repos/{repo}/actions/workflows/pdf-to-tests.yml/runs?per_page=5", token).get("workflow_runs", [])
    if not runs:
        print("No workflow runs yet.")
        return
    for r in runs:
        print(f"Run #{r['run_number']} (id={r['id']}): status={r['status']} conclusion={r['conclusion']} -> {r['html_url']}")


def cmd_download(args):
    token = get_token()
    repo = args.repo or get_repo_slug()
    run_id = args.run_id
    if not run_id:
        runs = _gh_api("GET", f"/repos/{repo}/actions/workflows/pdf-to-tests.yml/runs?per_page=5", token).get("workflow_runs", [])
        completed = [r for r in runs if r["status"] == "completed"]
        if not completed:
            raise RuntimeError("No completed runs found.")
        run_id = completed[0]["id"]
    download_run_artifacts(repo, int(run_id), token, args.out_dir or get_final_json_dir())


def _add_job_options(parser):
    parser.add_argument("--mode", default="auto", choices=["auto", "shift_wise", "exam_wise", "chunk", "single"])
    parser.add_argument("--chunk-size", type=int, default=50)
    parser.add_argument("--min-questions", type=int, default=10)
    parser.add_argument("--languages", default="pa+en")
    parser.add_argument("--ocr-lang", default="auto")
    parser.add_argument("--test-type", default="Previous Year Paper")
    parser.add_argument("--upload-images", default="auto", choices=["auto", "none"])
    parser.add_argument("--no-commit-outputs", dest="commit_outputs", action="store_false")
    parser.add_argument("--wait", action="store_true")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Run PDF-to-Test Factory on GitHub Actions cloud compute")
    ap.add_argument("--repo", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sub = sub.add_parser("submit", help="Upload local PDF to inbox_pdfs/ and trigger GitHub Actions")
    p_sub.add_argument("pdf")
    _add_job_options(p_sub)
    p_sub.set_defaults(func=cmd_submit)

    p_url = sub.add_parser("dispatch-url", help="Process a remote PDF URL directly on GitHub Actions")
    p_url.add_argument("pdf_url")
    _add_job_options(p_url)
    p_url.set_defaults(func=cmd_dispatch_url)

    p_st = sub.add_parser("status", help="Show recent GitHub Actions runs")
    p_st.set_defaults(func=cmd_status)

    p_dl = sub.add_parser("download", help="Download generated JSON artifacts from GitHub Actions")
    p_dl.add_argument("--run-id", default=None)
    p_dl.add_argument("--out-dir", default=None)
    p_dl.set_defaults(func=cmd_download)

    parsed = ap.parse_args()
    parsed.func(parsed)
