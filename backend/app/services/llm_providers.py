"""LLM providers for structured extraction (REST via httpx; no vendor SDKs).

GeminiProvider  generateContent with responseMimeType=application/json + responseSchema
OpenAIProvider  chat/completions with response_format json_schema (strict)
Both: temperature 0, per-request timeout, bounded retries on timeouts / 429 / 5xx /
invalid JSON / schema-invalid output, non-retryable failure on other 4xx (e.g. bad key).
API keys are sent in headers only and never logged.
"""
from __future__ import annotations

import copy
import json
import logging
import time
from dataclasses import dataclass, field

import httpx
from pydantic import ValidationError

from app.schemas.invoice import RawInvoice

log = logging.getLogger(__name__)
RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    code = "LLM_ERROR"

    def __init__(self, message: str, calls: list | None = None):
        super().__init__(message)
        self.calls = calls or []


class LLMNotConfiguredError(LLMError):
    code = "LLM_NOT_CONFIGURED"


class LLMTimeoutError(LLMError):
    code = "LLM_TIMEOUT"


class LLMInvalidResponseError(LLMError):
    code = "LLM_INVALID_RESPONSE"


class LLMRequestError(LLMError):
    code = "LLM_REQUEST_FAILED"


@dataclass
class Prompt:
    system: str
    user: str
    schema: dict
    pages: list[tuple[int, str]] = field(default_factory=list)  # for non-LLM extractors
    version: str = ""


@dataclass
class ProviderResult:
    raw: RawInvoice
    provider: str
    model: str
    calls: list[dict]
    raw_response: dict | None = None


def to_gemini_schema(schema: dict) -> dict:
    """JSON Schema -> Gemini OpenAPI-subset: ['string','null'] -> type+nullable; drop additionalProperties."""
    s = copy.deepcopy(schema)

    def walk(node):
        if isinstance(node, dict):
            node.pop("additionalProperties", None)
            t = node.get("type")
            if isinstance(t, list):
                non_null = [x for x in t if x != "null"]
                node["type"] = non_null[0] if non_null else "string"
                if "null" in t:
                    node["nullable"] = True
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(s)
    return s


class HttpLLMProvider:
    name = "base"

    def __init__(self, *, api_key: str, model: str, base_url: str, timeout: float, max_retries: int,
                 backoff_seconds: float = 1.0, transport: httpx.BaseTransport | None = None):
        if not api_key:
            raise LLMNotConfiguredError(f"{self.name}: API key not configured")
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip("/")
        self.timeout, self.max_retries, self.backoff = timeout, max_retries, backoff_seconds
        self.transport = transport

    def _error_detail(self, resp) -> str:
        """The provider's own error message (never contains our key; scrubbed anyway), truncated."""
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            msg = (err.get("message") if isinstance(err, dict) else None) or str(body)
        except ValueError:
            msg = resp.text or "no error body"
        if self.api_key:
            msg = msg.replace(self.api_key, "***")
        return " ".join(msg.split())[:300]

    # subclasses implement
    def _build(self, prompt: Prompt) -> tuple[str, dict, dict]:
        raise NotImplementedError

    def _text(self, body: dict) -> str:
        raise NotImplementedError

    def extract(self, prompt: Prompt) -> ProviderResult:
        url, headers, payload = self._build(prompt)
        calls: list[dict] = []
        last: LLMError | None = None
        with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
            for attempt in range(1, self.max_retries + 2):
                t0 = time.perf_counter()
                rec = {"attempt": attempt, "provider": self.name, "model": self.model}
                try:
                    resp = client.post(url, headers=headers, json=payload)
                    rec["http_status"] = resp.status_code
                    if resp.status_code in RETRYABLE_STATUS:
                        raise LLMRequestError(f"{self.name} HTTP {resp.status_code}")
                    if resp.status_code >= 400:
                        rec.update(outcome="REQUEST_FAILED", duration_ms=int((time.perf_counter() - t0) * 1000))
                        calls.append(rec)
                        detail = self._error_detail(resp)
                        rec["detail"] = detail
                        raise LLMRequestError(f"{self.name} HTTP {resp.status_code} for model '{self.model}': "
                                              f"{detail} (check the API key and model name; "
                                              "scripts/check_llm.py diagnoses this)", calls)
                    body = resp.json()
                    text = self._text(body)
                    data = json.loads(text)
                    raw = RawInvoice.model_validate(data)
                    rec.update(outcome="OK", duration_ms=int((time.perf_counter() - t0) * 1000),
                               usage=body.get("usage") or body.get("usageMetadata"))
                    calls.append(rec)
                    return ProviderResult(raw, self.name, self.model, calls, data)
                except httpx.TimeoutException:
                    last = LLMTimeoutError(f"{self.name} timed out after {self.timeout}s")
                except (json.JSONDecodeError, ValidationError, KeyError, IndexError, TypeError) as exc:
                    last = LLMInvalidResponseError(f"{self.name} returned an invalid response: "
                                                   f"{type(exc).__name__}")
                except LLMRequestError as exc:
                    if exc.calls:          # non-retryable
                        raise
                    last = exc
                except httpx.HTTPError as exc:
                    last = LLMRequestError(f"{self.name} transport error: {type(exc).__name__}")
                rec.update(outcome=last.code, duration_ms=int((time.perf_counter() - t0) * 1000), detail=str(last))
                calls.append(rec)
                log.warning("LLM attempt %d failed: %s", attempt, last)
                if attempt <= self.max_retries and self.backoff:
                    time.sleep(self.backoff * attempt)
        last.calls = calls
        raise last


class GeminiProvider(HttpLLMProvider):
    name = "gemini"

    def _build(self, prompt):
        url = f"{self.base_url}/models/{self.model}:generateContent"
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}
        payload = {
            "systemInstruction": {"parts": [{"text": prompt.system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt.user}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                 "responseSchema": to_gemini_schema(prompt.schema)},
        }
        return url, headers, payload

    def _text(self, body):
        cand = body["candidates"][0]
        if cand.get("finishReason") not in (None, "STOP"):
            raise KeyError(f"finishReason={cand.get('finishReason')}")
        return cand["content"]["parts"][0]["text"]


class OpenAIProvider(HttpLLMProvider):
    name = "openai"

    def _build(self, prompt):
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        payload = {
            "model": self.model, "temperature": 0,
            "messages": [{"role": "system", "content": prompt.system}, {"role": "user", "content": prompt.user}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "invoice_extraction", "strict": True, "schema": prompt.schema}},
        }
        return url, headers, payload

    def _text(self, body):
        msg = body["choices"][0]["message"]
        if msg.get("refusal"):
            raise KeyError("model refusal")
        return msg["content"]
