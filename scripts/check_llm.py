#!/usr/bin/env python3
"""Diagnose the AI provider configuration (run it yourself; the key is read from the environment and never printed).

    $env:GEMINI_API_KEY="..."            # PowerShell (or OPENAI_API_KEY)
    python scripts/check_llm.py
    python scripts/check_llm.py --model gemini-2.0-flash     # try a specific model

Prints: which key type was found, which models your key can use, and the result of one tiny test call.
"""
from __future__ import annotations

import argparse
import sys

import _bootstrap  # noqa: F401
import httpx

from app.config import Settings


def show_error(r: httpx.Response) -> str:
    try:
        e = r.json().get("error", {})
        return f"{e.get('status', '')} {e.get('message', '')}".strip() or r.text[:300]
    except ValueError:
        return r.text[:300]


def gemini(st: Settings, model: str | None) -> int:
    key = st.gemini_api_key.get_secret_value()
    base = st.gemini_base_url.rstrip("/")
    print(f"Gemini key found: {len(key)} characters, starts with '{key[:4]}…'")
    if not key.startswith("AIza"):
        print("  NOTE: Google AI Studio API keys normally start with 'AIza'. This looks like a different kind of "
              "credential (e.g. an OAuth token or a Vertex AI key), which the Gemini Developer API may reject.")
    h = {"x-goog-api-key": key}
    r = httpx.get(f"{base}/models", headers=h, params={"pageSize": 200}, timeout=30)
    print(f"\nList models: HTTP {r.status_code}")
    usable = []
    if r.status_code == 200:
        usable = [m["name"].removeprefix("models/") for m in r.json().get("models", [])
                  if "generateContent" in m.get("supportedGenerationMethods", [])]
        flash = [m for m in usable if "flash" in m]
        print(f"  {len(usable)} models support generateContent. Flash models: {', '.join(flash[:12]) or 'none'}")
    else:
        print("  " + show_error(r))
    model = model or st.gemini_model
    print(f"\nConfigured model: {model}  ->  {'available' if model in usable else 'NOT in the list' if usable else 'unknown'}")
    body = {"contents": [{"role": "user", "parts": [{"text": 'Reply with the JSON {"ok": true}'}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    r = httpx.post(f"{base}/models/{model}:generateContent", headers=h, json=body, timeout=60)
    print(f"Test call: HTTP {r.status_code}")
    if r.status_code == 200:
        print("  OK:", r.json()["candidates"][0]["content"]["parts"][0]["text"][:80])
        return 0
    print("  " + show_error(r))
    if usable and model not in usable:
        print(f"\nFix: set INVOICEIQ_GEMINI_MODEL to one of the models above, e.g. "
              f"$env:INVOICEIQ_GEMINI_MODEL=\"{next((m for m in usable if 'flash' in m), usable[0])}\"")
    return 1


def openai(st: Settings, model: str | None) -> int:
    key = st.openai_api_key.get_secret_value()
    print(f"OpenAI key found: {len(key)} characters")
    model = model or st.openai_model
    r = httpx.post(f"{st.openai_base_url.rstrip('/')}/chat/completions", headers={"Authorization": f"Bearer {key}"},
                   json={"model": model, "messages": [{"role": "user", "content": "Reply OK"}], "max_tokens": 5}, timeout=60)
    print(f"Test call ({model}): HTTP {r.status_code}  {'OK' if r.status_code == 200 else show_error(r)}")
    return 0 if r.status_code == 200 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None)
    args = ap.parse_args()
    st = Settings()
    if st.gemini_api_key:
        return gemini(st, args.model)
    if st.openai_api_key:
        return openai(st, args.model)
    print("No GEMINI_API_KEY / OPENAI_API_KEY in this terminal's environment.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
