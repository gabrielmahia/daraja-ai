"""llm_router: current models, keys only in headers, failover across providers. No network."""
import io
import json
import pathlib
import sys
import urllib.error

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import llm_router  # noqa: E402

GKEY = "AIza-test-key-do-not-print-0123456789"
AKEY = "sk-ant-test-key-do-not-print"
ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_MODEL", "ANTHROPIC_MODEL",
       "MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY", "MODEL_TIMEOUT_S")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)


class Net:
    """Fake urlopen: per-host behaviour is 'ok' or an HTTP status code."""

    def __init__(self, **behaviour):
        self.behaviour, self.requests = behaviour, []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        host = req.full_url.split("/")[2]
        how = self.behaviour.get(host, "ok")
        if how == "down":
            raise urllib.error.URLError("refused")
        if how != "ok":
            raise urllib.error.HTTPError(req.full_url, how, f"err {GKEY} {AKEY}", {}, None)
        if "generativelanguage" in host:
            return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": "gemini"}]}}]}).encode())
        if "anthropic" in host:
            return io.BytesIO(json.dumps({"content": [{"text": "anthropic"}]}).encode())
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": "local"}}]}).encode())


G, A = "generativelanguage.googleapis.com", "api.anthropic.com"


def test_gemini_uses_current_model_and_header_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GKEY)
    net = Net()
    assert llm_router.ask("q", system="s", _urlopen=net) == "gemini"
    req = net.requests[0]
    assert req.full_url.endswith("/v1beta/models/gemini-3.5-flash-lite:generateContent")
    assert "key=" not in req.full_url and GKEY not in req.full_url
    assert req.get_header("X-goog-api-key") == GKEY
    assert json.loads(req.data)["systemInstruction"]["parts"][0]["text"] == "s"


def test_google_api_key_name_also_accepted(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", GKEY)
    assert llm_router.available_provider() == "gemini"


def test_retired_models_are_gone():
    src = (pathlib.Path(llm_router.__file__)).read_text()
    for dead in ("gemini-1.5", "gemini-2.0", "?key="):
        assert dead not in src


def test_missing_model_tries_next_gemini_model(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GKEY)
    calls = []

    def net(req, timeout=None):
        calls.append(req.full_url)
        if "flash-lite" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 404, "gone", {}, None)
        return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}).encode())
    assert llm_router.ask("q", _urlopen=net) == "ok"
    assert "gemini-3.8-flash" in calls[1]


def test_gemini_model_override(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GKEY)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.6-flash")
    net = Net()
    llm_router.ask("q", _urlopen=net)
    assert "/models/gemini-3.6-flash:" in net.requests[0].full_url


def test_gemini_quota_now_fails_over_to_anthropic(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GKEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", AKEY)
    net = Net(**{G: 429})
    assert llm_router.ask("q", _urlopen=net) == "anthropic"
    req = net.requests[-1]
    assert req.get_header("X-api-key") == AKEY
    assert json.loads(req.data)["model"] == "claude-haiku-5-5"


def test_user_supplied_keys_detected():
    net = Net()
    assert llm_router.ask("q", user_key=AKEY, _urlopen=net) == "anthropic"
    assert llm_router.ask("q", user_key=GKEY, _urlopen=net) == "gemini"
    assert llm_router.available_provider(AKEY) == "anthropic"


def test_local_server_as_last_resort_and_restore(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", GKEY)
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:8080/v1")
    assert llm_router.ask("q", _urlopen=Net(**{G: "down"})) == "local"
    with pytest.raises(RuntimeError) as ei:
        llm_router.ask("q", _urlopen=Net(**{G: "down", "127.0.0.1:8080": "down"}))
    assert str(ei.value) == llm_router._ERRORS["unavailable"]
    assert llm_router.ask("q", _urlopen=Net()) == "gemini"


def test_unsafe_base_url_ignored(monkeypatch):
    monkeypatch.setenv("MODEL_BASE_URL", "http://remote.example.org/v1")
    assert llm_router.available_provider() == "none"


def test_no_key_message():
    with pytest.raises(RuntimeError) as ei:
        llm_router.ask("q", _urlopen=Net())
    assert str(ei.value) == llm_router._ERRORS["no_key"]


@pytest.mark.parametrize("code,msg", [(429, "quota"), (401, "auth"), (403, "auth"), (500, "unavailable")])
def test_errors_are_friendly_and_never_leak_keys(monkeypatch, code, msg):
    monkeypatch.setenv("GEMINI_API_KEY", GKEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", AKEY)
    with pytest.raises(RuntimeError) as ei:
        llm_router.ask("q", _urlopen=Net(**{G: code, A: code}))
    assert str(ei.value) == llm_router._ERRORS[msg]
    assert GKEY not in str(ei.value) and AKEY not in str(ei.value)
