#!/usr/bin/env python3
"""Deploy InvoiceIQ to a free Hugging Face Docker Space (no credit card needed).

    $env:HF_TOKEN="hf_..."                      # huggingface.co -> Settings -> Access Tokens -> "Write"
    $env:GEMINI_API_KEY="..."                   # stored as a Space *secret*, never in the repo
    $env:INVOICEIQ_ACCESS_PASSWORD="..."        # login for the demo URL (user "demo")
    python scripts/deploy_hf.py                 # creates/updates <your-username>/invoiceiq

Uploads exactly the files tracked by git (so .gitignore'd files, local databases and the case-study
brief never leave the machine). Secrets are read from the environment and never printed.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--space", default="invoiceiq", help="Space name (default: invoiceiq)")
    ap.add_argument("--private", action="store_true", help="private Space (only you, when logged in, can open it)")
    args = ap.parse_args()

    token = os.environ.get("HF_TOKEN")
    if not token:
        print("Set HF_TOKEN first (a 'Write' token from huggingface.co -> Settings -> Access Tokens).")
        return 1
    api = HfApi(token=token)
    user = api.whoami()["name"]
    repo_id = f"{user}/{args.space}"
    print(f"Logged in to Hugging Face as {user}; Space: {repo_id}")

    api.create_repo(repo_id, repo_type="space", space_sdk="docker", private=args.private, exist_ok=True)

    for name in ("GEMINI_API_KEY", "INVOICEIQ_ACCESS_PASSWORD", "OPENAI_API_KEY"):
        if os.environ.get(name):
            api.add_space_secret(repo_id, name, os.environ[name])
            print(f"  secret {name}: set")
        elif name != "OPENAI_API_KEY":
            print(f"  secret {name}: NOT set in this terminal (add it later under Space -> Settings -> Secrets)")
    for name, value in {"INVOICEIQ_LLM_PROVIDER": "auto", "INVOICEIQ_GEMINI_MODEL": "gemini-3.5-flash-lite",
                        "INVOICEIQ_MAX_CONCURRENT_RUNS": "2"}.items():
        api.add_space_variable(repo_id, name, value)

    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    # the answer keys are test inputs only; the image never contains them (.dockerignore), so neither does the Space
    files = [f for f in files if f and (ROOT / f).is_file()
             and not f.startswith("data/tests/") and f != "demo_inputs/expected_unseen.json"]
    print(f"Uploading {len(files)} git-tracked files ...")
    api.upload_folder(repo_id=repo_id, repo_type="space", folder_path=ROOT, allow_patterns=files,
                      commit_message="Deploy InvoiceIQ")
    sub = f"{user}-{args.space}".lower().replace("_", "-").replace(".", "-")
    print(f"\nDone. Build progress: https://huggingface.co/spaces/{repo_id}  (Logs tab; first build ~5-8 min)")
    print(f"App URL once built:  https://{sub}.hf.space   (user 'demo' + your password)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
