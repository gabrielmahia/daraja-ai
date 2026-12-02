"""
llm_router.py — shared model helper for East African civic apps. Standard library only.

Public interface, unchanged: ask(prompt, system="", user_key="") returns text or raises RuntimeError
with a user-friendly message; available_provider(user_key="") names the provider that will be tried first.

Providers, tried in this order (each only if configured); a failure moves on to the next one:
  1. Google Gemini: GEMINI_API_KEY or GOOGLE_API_KEY, or a user-supplied Gemini key.
     GEMINI_MODEL picks the model; default tries gemini-3.5-flash-lite, then gemini-3.8-flash.
  2. Anthropic: ANTHROPIC_API_KEY, or a user-supplied key starting "sk-ant-". ANTHROPIC_MODEL, default claude-haiku-5-5.
  3. Any OpenAI-compatible chat-completions server (local llama.cpp / Ollama, or a hosted open-weight model):
     MODEL_BASE_URL (https unless it is this machine), MODEL_NAME, MODEL_API_KEY, MODEL_TIMEOUT_S (default 30, max 300).

Keys are sent only in request headers, never in URLs, and never appear in error messages.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

GEMINI_DEFAULT_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash")
ANTHROPIC_DEFAULT_MODEL = "claude-haiku-5-5"
TIMEOUT_S = 30
MAX_TIMEOUT_S = 300
MAX_TOKENS = 800
TEMPERATURE = 0.3
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

_ERRORS = {
    "quota": "The AI assistant has reached its daily limit — try again later.",
    "no_key": "No AI key configured. Add a Gemini or Anthropic key to continue.",
    "auth": "AI key not recognised. Please check it and try again.",
    "unavailable": "AI assistant unavailable right now. Please try again shortly.",
}


class _Fail(Exception):
    """One provider failed. kind is one of quota / auth / missing_model / unavailable."""

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def _post(url, body, headers, timeout=TIMEOUT_S, urlopen=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with (urlopen or urllib.request.urlopen)(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise _Fail("quota") from None
        if e.code in (401, 403):
            raise _Fail("auth") from None
        if e.code in (400, 404):
            raise _Fail("missing_model") from None
        raise _Fail("unavailable") from None
    except Exception:  # noqa: BLE001 - network, timeout or bad JSON: report the kind, never the payload
        raise _Fail("unavailable") from None


def _gemini(prompt, system, key, urlopen=None):
    chosen = os.getenv("GEMINI_MODEL", "").strip()
    models = (chosen,) if chosen else GEMINI_DEFAULT_MODELS
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": MAX_TOKENS, "temperature": TEMPERATURE}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    last = _Fail("unavailable")
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            data = _post(url, body, {"x-goog-api-key": key}, urlopen=urlopen)
            return data["candidates"][0]["content"]["parts"][0]["text"]
        except _Fail as f:
            if f.kind != "missing_model":
                raise
            last = f
        except (KeyError, IndexError, TypeError):
            last = _Fail("unavailable")
    raise last


def _anthropic(prompt, system, key, urlopen=None):
    body = {"model": os.getenv("ANTHROPIC_MODEL", "").strip() or ANTHROPIC_DEFAULT_MODEL,
            "max_tokens": MAX_TOKENS,
            "system": system or "You are a helpful assistant for Kenya.",
            "messages": [{"role": "user", "content": prompt}]}
    data = _post("https://api.anthropic.com/v1/messages", body,
                 {"x-api-key": key, "anthropic-version": "2023-06-01"}, urlopen=urlopen)
    try:
        return data["content"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise _Fail("unavailable") from None


def validate_base_url(base_url):
    """Return the normalised base URL or raise ValueError. Keys are never sent over plain http to remote hosts."""
    u = urllib.parse.urlparse((base_url or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("MODEL_BASE_URL must be an http(s) URL")
    if u.scheme == "http" and u.hostname not in _LOCAL_HOSTS:
        raise ValueError("MODEL_BASE_URL must use https unless it points to this machine")
    return base_url.strip().rstrip("/")


def _timeout():
    try:
        return min(max(float(os.getenv("MODEL_TIMEOUT_S", "")), 1.0), MAX_TIMEOUT_S)
    except ValueError:
        return TIMEOUT_S


def _compat(prompt, system, base_url, urlopen=None):
    body = {"messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": prompt}],
            "temperature": TEMPERATURE, "max_tokens": MAX_TOKENS}
    if os.getenv("MODEL_NAME"):
        body["model"] = os.getenv("MODEL_NAME")
    key = os.getenv("MODEL_API_KEY", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = _post(base_url + "/chat/completions", body, headers, timeout=_timeout(), urlopen=urlopen)
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise _Fail("unavailable") from None


def _providers(user_key=""):
    gemini_key = os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", "")
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "")
    if user_key:
        if user_key.startswith("sk-ant-"):
            anthropic_key = user_key
        elif len(user_key) > 20:  # Gemini keys are long alphanumeric strings
            gemini_key = user_key
    out = []
    if gemini_key:
        out.append(("gemini", lambda p, s, f=None: _gemini(p, s, gemini_key, f)))
    if anthropic_key:
        out.append(("anthropic", lambda p, s, f=None: _anthropic(p, s, anthropic_key, f)))
    base = os.getenv("MODEL_BASE_URL", "")
    if base:
        try:
            safe = validate_base_url(base)
            out.append(("compat", lambda p, s, f=None: _compat(p, s, safe, f)))
        except ValueError:
            pass  # unsafe URL: that provider stays off; the others still work
    return out


def ask(prompt: str, system: str = "", user_key: str = "", _urlopen=None) -> str:
    """Call the first configured provider that answers. Raises RuntimeError with a user-friendly message."""
    providers = _providers(user_key)
    if not providers:
        raise RuntimeError(_ERRORS["no_key"])
    kinds = []
    for _name, fn in providers:
        try:
            text = fn(prompt, system, _urlopen)
            if text and text.strip():
                return text
            kinds.append("unavailable")
        except _Fail as f:
            kinds.append(f.kind)
    for kind in ("quota", "auth"):
        if kind in kinds:
            raise RuntimeError(_ERRORS[kind])
    raise RuntimeError(_ERRORS["unavailable"])


def available_provider(user_key: str = "") -> str:
    """Returns which provider will be tried first, for UI display."""
    providers = _providers(user_key)
    return providers[0][0] if providers else "none"
