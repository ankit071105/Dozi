"""
Unified LLM client.

  • Groq (Llama 3.3 70B) = PRIMARY (fast, free).
  • Gemini 1.5 Flash    = FALLBACK + long context + embeddings.
  • long_context=True forces Gemini first (bigger window).

If NO key is configured, has_llm() is False and callers fall back to a
heuristic parser — so the whole app still works for a demo without any key.
"""
import json
import logging
from typing import Optional

from config import settings

log = logging.getLogger("dozi.llm")

# Lazy imports so the app boots even if a provider lib is missing.
_groq = None
_gemini = None

try:
    if settings.GROQ_API_KEY:
        from groq import Groq
        _groq = Groq(api_key=settings.GROQ_API_KEY)
except Exception as e:  # noqa: BLE001
    log.warning("Groq init failed: %s", e)

try:
    if settings.GEMINI_API_KEY:
        from google import genai
        _gemini = genai.Client(api_key=settings.GEMINI_API_KEY)
except Exception as e:  # noqa: BLE001
    log.warning("Gemini init failed: %s", e)


class LLMError(Exception):
    pass


def has_llm() -> bool:
    return bool(_groq or _gemini)


def _groq_chat(messages, temperature, max_tokens) -> str:
    resp = _groq.chat.completions.create(
        model=settings.GROQ_MODEL,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return resp.choices[0].message.content


def _gemini_chat(messages, temperature, max_tokens) -> str:
    from google.genai import types
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    convo = "\n".join(
        f'{m["role"].upper()}: {m["content"]}'
        for m in messages if m["role"] != "system"
    )
    resp = _gemini.models.generate_content(
        model=settings.GEMINI_MODEL,
        contents=convo,
        config=types.GenerateContentConfig(
            system_instruction=system or None,
            temperature=temperature,
            max_output_tokens=max_tokens,
        ),
    )
    return resp.text


def chat(messages, *, temperature=0.3, max_tokens=1024, long_context=False) -> str:
    if not has_llm():
        raise LLMError("No LLM key configured")

    order = (["gemini", "groq"] if long_context
             else [settings.PRIMARY_LLM,
                   "gemini" if settings.PRIMARY_LLM == "groq" else "groq"])

    last: Optional[Exception] = None
    for provider in order:
        try:
            if provider == "groq" and _groq:
                return _groq_chat(messages, temperature, max_tokens)
            if provider == "gemini" and _gemini:
                return _gemini_chat(messages, temperature, max_tokens)
        except Exception as e:  # noqa: BLE001
            log.warning("Provider %s failed: %s", provider, e)
            last = e
    raise LLMError(f"All providers failed: {last}")


def chat_json(messages, **kwargs) -> dict:
    return _extract_json(chat(messages, **kwargs))


def _extract_json(text: str) -> dict:
    text = text.strip()
    if "```" in text:
        text = text.split("```")[1].removeprefix("json").strip()
    s, e = text.find("{"), text.rfind("}")
    if s == -1 or e == -1:
        raise LLMError(f"No JSON in output: {text[:160]}")
    return json.loads(text[s:e + 1])


def embed(text: str) -> list[float]:
    if not _gemini:
        raise LLMError("GEMINI_API_KEY required for embeddings")
    r = _gemini.models.embed_content(model=settings.GEMINI_EMBED_MODEL, contents=text)
    return r.embeddings[0].values
