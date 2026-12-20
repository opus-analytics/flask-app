"""LLM translator for Versa (one chat call for all languages). No Flask, never logs text."""
import json
import os
import re

from opus_api.services import llm

MAX_LANGS = 10
CODE_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,4})?$")
SUPPORTED = {
    "ar": {"name": "Arabic", "nativeName": "العربية", "dir": "rtl"},
    "de": {"name": "German", "nativeName": "Deutsch", "dir": "ltr"},
    "es": {"name": "Spanish", "nativeName": "Español", "dir": "ltr"},
    "fr": {"name": "French", "nativeName": "Français", "dir": "ltr"},
    "hi": {"name": "Hindi", "nativeName": "हिन्दी", "dir": "ltr"},
    "it": {"name": "Italian", "nativeName": "Italiano", "dir": "ltr"},
    "pt": {"name": "Portuguese", "nativeName": "Português", "dir": "ltr"},
    "ru": {"name": "Russian", "nativeName": "Русский", "dir": "ltr"},
    "tr": {"name": "Turkish", "nativeName": "Türkçe", "dir": "ltr"},
    "ur": {"name": "Urdu", "nativeName": "اردو", "dir": "rtl"},
    "zh-Hans": {"name": "Chinese (Simplified)", "nativeName": "简体中文", "dir": "ltr"},
}
PROMPT = (
    "Translate the markdown text below into each of these language codes: {codes}.\n"
    "Keep markdown formatting and tokens like [C1], [C12] exactly as they are; do not translate them.\n"
    'Return STRICTLY a JSON object mapping each language code to its translation, e.g. {{"fr": "..."}}. '
    "No commentary.\n\nTEXT:\n"
)


def supported_languages():
    """Returns {code: {name, nativeName, dir}}."""
    return SUPPORTED


def _clean(langs):
    """Drops blanks, "en" and duplicates (case-insensitive), keeps order."""
    seen, out = set(), []
    for raw in langs:
        code = str(raw).strip()
        low = code.lower()
        if not code or low == "en" or low in seen:
            continue
        seen.add(low)
        out.append(code)
    return out


def _call(text, codes):
    """One LLM call. Returns {code: (text, error)}; raises on any transport or parse failure."""
    resp = llm.get_client().chat.completions.create(
        model=llm.model(),
        messages=[{"role": "user", "content": PROMPT.format(codes=", ".join(codes)) + text}],
        response_format={"type": "json_object"},
        temperature=0,
    )
    raw = resp.choices[0].message.content or ""
    m = re.search(r"\{.*\}", raw, re.S)  # tolerate stray fences or prose around the object
    data = json.loads(m.group(0)) if m else {}
    got = {str(k).lower(): v for k, v in data.items()} if isinstance(data, dict) else {}
    return {c: (got[c.lower()], None) if isinstance(got.get(c.lower()), str) and got[c.lower()].strip()
            else (None, "failed") for c in codes}


def translate_many(text, langs):
    """Never raises. One item per requested language, in requested order; English is not included."""
    codes, out = [], {}
    try:
        codes = _clean(langs)
        if not os.environ.get("LLM_API_KEY"):
            out = {c: (None, "not_configured") for c in codes}
        else:
            sup = {k.lower() for k in SUPPORTED}
            ok = [c for c in codes if CODE_RE.match(c) and c.lower() in sup][:MAX_LANGS]
            out = {c: (None, "unsupported") for c in codes if c not in ok}
            if ok:
                out.update(_call(text, ok))
    except Exception:
        pass
    for c in codes:
        out.setdefault(c, (None, "failed"))
    return [{"lang": c, "text": out[c][0], "error": out[c][1]} for c in codes]
