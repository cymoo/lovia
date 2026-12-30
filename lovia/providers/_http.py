"""Shared HTTP helpers for provider adapters.

Deliberately free of domain knowledge: :mod:`._windows` builds on these, not
the other way round, so what an error body *means* stays in one place.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import NoReturn

import httpx

from ..exceptions import ContextOverflowError, ProviderError
from ..http_config import proxy_note, resolve_trust_env, tls_note

# What a proxy answers when it cannot reach (or will not relay to) the host.
_PROXY_STATUSES = frozenset({407, 502, 504})


def is_retryable_status(status_code: int) -> bool:
    """Return whether an HTTP status is likely worth retrying."""
    return status_code in (408, 429) or 500 <= status_code < 600


def host_matches(host: str | None, domains: tuple[str, ...]) -> bool:
    """True when ``host`` is one of ``domains`` or a subdomain of one.

    Subdomain matching keeps regional hosts (``eu.api.openai.com``) on the
    same behavior as their apex without letting lookalike domains
    (``evilapi.openai.com``) slip through.
    """
    if not host:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


async def raise_for_provider_status(
    response: httpx.Response,
    *,
    vendor: str,
    model: str | None,
    label: str,
    is_context_overflow: Callable[[int, str], bool],
    window_from_body: Callable[[str], int | None] | None = None,
    route: ProxyRoute | None = None,
) -> None:
    """Raise a structured lovia exception for failed provider responses.

    ``window_from_body`` reads the context window an overflow names, when it
    names one; the adapters pass
    :func:`~lovia.providers._windows.window_from_error`. ``route`` is the
    client's, ``None`` when unknown: through a proxy, a gateway status may
    be the proxy's own answer, and the error says so.
    """
    if response.status_code < 400:
        return

    body = await response.aread()
    text = body.decode(errors="replace")
    if is_context_overflow(response.status_code, text):
        raise ContextOverflowError(
            f"{label}: prompt exceeds the model's context window: {text}",
            reported_window=window_from_body(text) if window_from_body else None,
        )
    note = _setup_hint(response, model)
    if route and route.trust_env and response.status_code in _PROXY_STATUSES:
        note = proxy_note(str(response.request.url), True, switch=route.switch)
    raise ProviderError(
        f"{label} stream returned HTTP {response.status_code}: {text}",
        vendor=vendor,
        model=model,
        status_code=response.status_code,
        retryable=is_retryable_status(response.status_code),
        retry_after=retry_after_seconds(response.headers),
        body=text,
        hint=note,
    )


def _setup_hint(response: httpx.Response, model: str | None) -> str | None:
    """What to check when the status says the endpoint is set up wrong."""
    status = response.status_code
    if status not in (401, 403, 404):
        return None
    # Without what a base URL may carry besides the address: credentials, a query.
    sent = response.request.url
    url = f"{sent.scheme}://{sent.netloc.decode('ascii')}{sent.path}"
    if status == 404:
        prefix = "" if "/v1" in sent.path else " (many base URLs end in /v1)"
        return f"Check the model name {model!r} and the base URL{prefix}: the request went to {url}."
    return f"Check that the API key is valid for this endpoint and model: the request went to {url}."


def retry_after_seconds(headers: httpx.Headers) -> float | None:
    """The wait a response asks for before the next attempt, in seconds.

    Reads ``retry-after-ms`` (OpenAI, Anthropic) and then ``Retry-After``,
    which is a number of seconds or an HTTP date. ``None`` when neither is
    there or readable.
    """
    try:
        if (ms := headers.get("retry-after-ms")) is not None:
            return max(0.0, float(ms) / 1000)
    except ValueError:
        pass
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


@dataclass(frozen=True)
class ProxyRoute:
    """How a provider's own client treats proxies, for its errors to tell."""

    trust_env: bool
    switch: str
    """The setting that decided it, as a hint names it."""


def proxy_route(trust_env: bool | None, *, owns_client: bool) -> ProxyRoute | None:
    """The route of a provider-built client; ``None`` for one the caller
    passed in, whose settings are not ours to describe."""
    if not owns_client:
        return None
    if trust_env is None:
        return ProxyRoute(resolve_trust_env(None), "trust_env (LOVIA_HTTP_TRUST_ENV)")
    # Set for this model: the environment variable would change nothing.
    return ProxyRoute(trust_env, "the model's proxy setting (trust_env)")


def proxy_hint(base: str, url: str, route: ProxyRoute | None) -> str:
    """``base``, plus how the proxy settings bore on the request to ``url``."""
    note = proxy_note(url, route.trust_env, switch=route.switch) if route else None
    return f"{base} {note}" if note else base


def raise_for_transport_error(
    exc: httpx.TransportError,
    *,
    vendor: str,
    model: str | None,
    label: str,
    url: str = "",
    route: ProxyRoute | None = None,
) -> NoReturn:
    """Translate network-layer failures into structured provider errors."""
    # RemoteProtocolError is how a mid-stream disconnect surfaces (gateway or
    # LB dropping an SSE response); it is as transient as a network error.
    # LocalProtocolError stays non-retryable: we built a bad request.
    retryable = isinstance(
        exc,
        httpx.TimeoutException | httpx.NetworkError | httpx.RemoteProtocolError,
    )
    raise ProviderError(
        f"{label} stream failed before the provider returned a complete response: {exc}",
        vendor=vendor,
        model=model,
        retryable=retryable,
        hint=proxy_hint(
            tls_note(exc)
            or "Check network connectivity, proxy settings, provider base_url, and retry policy.",
            url,
            route,
        ),
    ) from exc
