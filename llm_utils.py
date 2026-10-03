"""Shared plumbing for calls to Claude: one client configuration, one error
translation, one tolerant JSON extractor - used by content_generator and topic_refill."""
from __future__ import annotations

import json

import anthropic

import config


def make_client() -> anthropic.Anthropic:
    config.require_env("ANTHROPIC_API_KEY")
    # Explicit timeout: the SDK default is 10 minutes, far too long to sit on a scheduled runner.
    return anthropic.Anthropic(
        api_key=config.ANTHROPIC_API_KEY,
        timeout=config.ANTHROPIC_TIMEOUT_SECONDS,
        max_retries=2,
    )


def ask(system: str, user: str, *, max_tokens: int = 4096) -> str:
    """One Claude call; returns the reply text or raises a RuntimeError with a plain-English reason."""
    client = make_client()
    try:
        response = client.messages.create(
            model=config.CAPTION_MODEL,
            max_tokens=max_tokens,
            system=system,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": user}],
        )
    except anthropic.AuthenticationError as e:
        raise RuntimeError("Anthropic API key is invalid. Check ANTHROPIC_API_KEY in .env.") from e
    except anthropic.PermissionDeniedError as e:
        raise RuntimeError("Anthropic API key lacks permission for this request.") from e
    except anthropic.RateLimitError as e:
        retry_after = e.response.headers.get("retry-after", "60") if e.response is not None else "60"
        raise RuntimeError(f"Rate limited by Anthropic API. Retry after {retry_after}s.") from e
    except anthropic.APITimeoutError as e:  # before APIConnectionError, which it subclasses
        raise RuntimeError(f"Anthropic API did not answer within {config.ANTHROPIC_TIMEOUT_SECONDS:.0f}s.") from e
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"Anthropic API error ({e.status_code}): {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise RuntimeError("Could not reach the Anthropic API. Check network connectivity.") from e

    if response.stop_reason == "max_tokens":
        raise RuntimeError("Claude's reply was cut off before it finished (max_tokens reached).")
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined to write this content.")
    text = "".join(b.text for b in response.content if isinstance(b, anthropic.types.TextBlock))
    if not text.strip():
        raise RuntimeError("Claude returned an empty response.")
    return text


def extract_json(text: str, kind: type = dict):
    """Pull the first JSON object (or array, with kind=list) out of a model
    reply - tolerates ```json fences and a sentence of chatter around it."""
    opener = "{" if kind is dict else "["
    decoder = json.JSONDecoder()
    idx = text.find(opener)
    while idx != -1:
        try:
            value, _ = decoder.raw_decode(text[idx:])
        except json.JSONDecodeError:
            value = None
        if isinstance(value, kind):
            return value
        idx = text.find(opener, idx + 1)
    raise ValueError(f"no JSON {'object' if kind is dict else 'array'} found in the reply")
