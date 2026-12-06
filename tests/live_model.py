"""Which model a live test runs on."""

from __future__ import annotations

import os


def live_model(vendor: str, default: str) -> str:
    """The model to test ``vendor`` on: ``LOVIA_LIVE_<VENDOR>_MODEL``, else
    ``LOVIA_MODEL`` when it names this vendor (a bare name is OpenAI's, as
    ``model_from_env`` reads it), else ``default``. Call it after ``.env`` is
    loaded."""
    own = os.getenv(f"LOVIA_LIVE_{vendor.upper()}_MODEL")
    if own:
        return own
    prefix, sep, name = (os.getenv("LOVIA_MODEL") or "").partition(":")
    if sep:
        return name if prefix == vendor and name else default
    return prefix if prefix and vendor == "openai" else default
