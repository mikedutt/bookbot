"""Thin wrapper around the Anthropic SDK shared by every Claude call in the app."""
import json
import logging

import anthropic

from . import config

log = logging.getLogger(__name__)
_client: anthropic.Anthropic | None = None


class LLMError(RuntimeError):
    """The model declined, ran out of tokens, or returned unusable output."""


class CredentialsMissing(RuntimeError):
    """No Anthropic credentials configured. Not an LLMError, so batch loops stop instead of skipping."""

    def __init__(self):
        super().__init__("No Anthropic credentials: run `ant auth login` or set ANTHROPIC_API_KEY.")


def available() -> bool:
    """Whether Claude can be used. False means the app runs in free (rules-only) mode."""
    import os
    from pathlib import Path
    if config.FREE_MODE == "1":
        return False
    if config.FREE_MODE == "0" or _client is not None:
        return True
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()  # an `ant auth login` profile


def get_client() -> anthropic.Anthropic:
    # Credentials come from ANTHROPIC_API_KEY or an `ant auth login` profile.
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def set_client(client) -> None:
    """Tests inject a fake client here."""
    global _client
    _client = client


def json_format(schema: dict) -> dict:
    return {"format": {"type": "json_schema", "schema": schema}}


def wants_fallbacks(model: str) -> bool:
    # Server-side fallback re-runs a declined request on another model inside the same call.
    return config.USE_FALLBACKS and model.startswith(("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5"))


def create(model: str, **params):
    """messages.create, adding the server-side refusal fallback where it applies."""
    client = get_client()
    try:
        if wants_fallbacks(model):
            return client.beta.messages.create(
                model=model, betas=[config.FALLBACK_BETA], fallbacks="default", **params
            )
        return client.messages.create(model=model, **params)
    except TypeError as e:  # the SDK raises TypeError when it finds no credentials
        if "authentication" in str(e):
            raise CredentialsMissing() from e
        raise


def first_text(response) -> str:
    return next((b.text for b in response.content if b.type == "text"), "")


def check_stop(response) -> None:
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        raise LLMError(f"model declined ({getattr(details, 'category', None)})")
    if response.stop_reason == "max_tokens":
        raise LLMError("response hit max_tokens")


def structured(model: str, system: str, user: str, schema: dict, effort: str = "low",
               max_tokens: int = 8000) -> dict:
    """One call whose reply is guaranteed to match `schema` (structured outputs)."""
    response = create(
        model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": effort, **json_format(schema)},
    )
    check_stop(response)
    try:
        return json.loads(first_text(response))
    except json.JSONDecodeError as e:
        raise LLMError(f"invalid JSON from {model}: {e}") from e
