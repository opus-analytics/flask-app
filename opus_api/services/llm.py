"""Shared LLM client (OpenAI-compatible endpoint, Gemini by default). Reads env at call time."""
import os

from openai import OpenAI


def get_client(**kw):
    return OpenAI(api_key=os.environ["LLM_API_KEY"], base_url=os.environ.get("LLM_BASE_URL") or None, **kw)


def model():
    return os.environ.get("LLM_MODEL", "gemini-3.1-flash-lite")
