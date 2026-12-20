import json

import pytest

from versa import translator


class FakeLLM:
    """Stands in for llm.get_client(): returns `content` (or raises) and records the call."""

    def __init__(self, content=None, exc=None):
        self.content, self.exc, self.calls = content, exc, []
        self.chat = type("Chat", (), {"completions": self})()

    def create(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        msg = type("M", (), {"content": self.content})()
        return type("R", (), {"choices": [type("C", (), {"message": msg})()]})()


def use(monkeypatch, fake):
    monkeypatch.setattr(translator.llm, "get_client", lambda **k: fake)
    return fake


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")


def test_no_key_is_not_configured(monkeypatch):
    fake = use(monkeypatch, FakeLLM("{}"))
    out = translator.translate_many("hello", ["fr", "ar"])
    assert out == [{"lang": "fr", "text": None, "error": "not_configured"},
                   {"lang": "ar", "text": None, "error": "not_configured"}]
    assert fake.calls == []


def test_multi_language_success_is_one_call_in_requested_order(monkeypatch, key):
    fake = use(monkeypatch, FakeLLM(json.dumps({"ar": "A", "de": "D", "fr": "F"})))
    out = translator.translate_many("hello", ["de", "fr", "ar"])
    assert [i["lang"] for i in out] == ["de", "fr", "ar"]
    assert [i["text"] for i in out] == ["D", "F", "A"]
    assert all(i["error"] is None for i in out)
    assert len(fake.calls) == 1 and fake.calls[0]["response_format"] == {"type": "json_object"}


def test_missing_language_fails_only_that_one(monkeypatch, key):
    use(monkeypatch, FakeLLM(json.dumps({"fr": "F", "de": "D"})))
    out = translator.translate_many("hello", ["fr", "ar", "de"])
    assert out[0] == {"lang": "fr", "text": "F", "error": None}
    assert out[1] == {"lang": "ar", "text": None, "error": "failed"}
    assert out[2] == {"lang": "de", "text": "D", "error": None}


def test_client_error_or_bad_json_all_failed(monkeypatch, key):
    use(monkeypatch, FakeLLM(exc=RuntimeError("down")))
    assert [i["error"] for i in translator.translate_many("hello", ["fr", "de"])] == ["failed", "failed"]
    use(monkeypatch, FakeLLM("not json"))
    assert [i["error"] for i in translator.translate_many("hello", ["fr", "de"])] == ["failed", "failed"]


def test_invalid_codes_are_unsupported(monkeypatch, key):
    fake = use(monkeypatch, FakeLLM(json.dumps({"fr": "F"})))
    out = translator.translate_many("hello", ["fr", "x", "fr!", "zz"])
    assert out[0] == {"lang": "fr", "text": "F", "error": None}
    assert [i["error"] for i in out[1:]] == ["unsupported", "unsupported", "unsupported"]
    assert "fr" in fake.calls[0]["messages"][0]["content"] and "zz" not in fake.calls[0]["messages"][0]["content"]


def test_en_and_duplicates_are_dropped(monkeypatch, key):
    use(monkeypatch, FakeLLM(json.dumps({"fr": "F"})))
    out = translator.translate_many("hello", ["en", "fr", "FR", "fr"])
    assert out == [{"lang": "fr", "text": "F", "error": None}]


def test_text_and_tokens_are_sent_verbatim(monkeypatch, key):
    fake = use(monkeypatch, FakeLLM(json.dumps({"fr": "F"})))
    translator.translate_many("Candidate [C1] beats [C12].", ["fr"])
    assert "Candidate [C1] beats [C12]." in fake.calls[0]["messages"][0]["content"]


def test_supported_languages_static():
    assert {"fr", "ar"} <= set(translator.supported_languages())
