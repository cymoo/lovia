"""Machine-readable errors: the two code vocabularies of the web API.

Every error an API route raises answers with the same body::

    {"detail": {"code": "session_not_found", "message": "...", "hint": "..."}}

``code`` is one of :data:`ErrorCode` — branch on it, never on ``message``
wording. ``hint`` is present only when there is a suggested fix. The shape
rides FastAPI's default ``HTTPException`` handler, so it survives mounting
the app into any other, no handler to install.

Errors raised outside these routes keep FastAPI's own shapes: request
validation answers 422 with ``detail`` as a list, and a custom ``auth=``
dependency answers however it chooses.

A run that fails once its stream is open says so with that stream's
``run_failed`` event instead, classified by :func:`run_error_code` into a
:data:`RunErrorCode` (a blocking ``/api/chat`` turn answers it as the HTTP
error ``run_failed``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

import httpx

try:
    from fastapi import HTTPException
except ImportError as exc:  # pragma: no cover - depends on optional env
    from ._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from ..exceptions import (
    BudgetExceeded,
    ContextOverflowError,
    GuardrailTripped,
    LoviaError,
    MaxTurnsExceeded,
    OutputValidationError,
    ProviderError,
    RunCancelled,
)

ErrorCode = Literal[
    "invalid_request",
    "server_token",
    "local_origin_required",
    "path_denied",
    "agent_not_found",
    "session_not_found",
    "schedule_not_found",
    "model_not_found",
    "mcp_server_not_found",
    "extension_not_found",
    "file_not_found",
    "version_not_found",
    "turn_not_found",
    "image_not_found",
    "ui_data_not_found",
    "approval_not_found",
    "question_not_found",
    "elicitation_not_found",
    "process_not_found",
    "run_not_found",
    "feature_unavailable",
    "run_active",
    "run_stopping",
    "run_waiting",
    "run_interrupted",
    "run_unfinished",
    "task_chat_read_only",
    "nothing_to_fork",
    "run_cancelled",
    "agent_unregistered",
    "schedule_not_fired",
    "model_exists",
    "mcp_server_exists",
    "model_in_use",
    "config_read_only",
    "workspace_locked",
    "workspace_not_allowed",
    "workspace_missing",
    "workspace_unassociated",
    "workspace_fixed",
    "workspace_not_found",
    "workspace_unreachable",
    "workspace_io_error",
    "version_damaged",
    "file_moved",
    "file_changing",
    "extension_busy",
    "extensions_from_source",
    "attachment_io_error",
    "launch_failed",
    "file_too_large",
    "unsupported_file_type",
    "too_many_runs",
    "shutting_down",
    "run_failed",
    "transcription_failed",
]


class WebError(HTTPException):
    """An API error carrying a stable :data:`ErrorCode`.

    Still an ``HTTPException``: code that branches on ``status_code`` keeps
    working.
    """

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        *,
        hint: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        detail: dict[str, str] = {"code": code, "message": message}
        if hint:
            detail["hint"] = hint
        super().__init__(
            status_code, detail=detail, headers=dict(headers) if headers else None
        )
        self.code = code

    @classmethod
    def from_exc(
        cls, status_code: int, code: ErrorCode, exc: BaseException
    ) -> WebError:
        """Wrap ``exc``, lifting a :class:`~lovia.exceptions.LoviaError` hint
        into its own field instead of leaving it folded into the message."""
        if isinstance(exc, LoviaError):
            message, hint = Exception.__str__(exc), exc.hint
        else:
            message, hint = str(exc), None
        # A message-less exception (a bare ConnectError) names its class.
        return cls(status_code, code, message or type(exc).__name__, hint=hint)


def workspace_locked(lock: str, message: str) -> WebError:
    """The refusal of a change the way ``lovia web`` was started rules out;
    ``lock`` is ``Deployment.workspace_lock()``'s answer."""
    flag = {"no_workspace": "--no-workspace", "readonly": "--readonly"}[lock]
    return WebError(403, "workspace_locked", message, hint=f"started with {flag}")


def task_chat_read_only() -> WebError:
    """The refusal of a person's message to a subagent's task chat."""
    return WebError(
        409,
        "task_chat_read_only",
        "a task's chat takes no messages",
        hint="send instructions from the chat that spawned the task: its "
        "agent passes them on",
    )


RunErrorCode = Literal[
    "provider_auth",
    "provider_not_found",
    "rate_limited",
    "overloaded",
    "timeout",
    "network",
    "provider_error",
    "context_overflow",
    "budget_exceeded",
    "max_turns",
    "cancelled",
    "guardrail",
    "output_invalid",
    "internal",
]

_STATUS_CODES: dict[int, RunErrorCode] = {
    401: "provider_auth",
    403: "provider_auth",
    404: "provider_not_found",
    408: "timeout",
    429: "rate_limited",
    503: "overloaded",
    504: "timeout",
    529: "overloaded",
}


def run_error_code(exc: BaseException) -> RunErrorCode:
    """Classify an exception that ended a run.

    A provider error maps by its HTTP status, or — when the request never got
    one — by the transport failure the adapter chained as ``__cause__``.
    """
    if isinstance(exc, ContextOverflowError):
        return "context_overflow"
    if isinstance(exc, ProviderError):
        if exc.status_code is not None:
            return _STATUS_CODES.get(exc.status_code, "provider_error")
        if isinstance(exc.__cause__, httpx.TimeoutException):
            return "timeout"
        if isinstance(exc.__cause__, httpx.TransportError):
            return "network"
        return "provider_error"
    if isinstance(exc, BudgetExceeded):
        return "budget_exceeded"
    if isinstance(exc, MaxTurnsExceeded):
        return "max_turns"
    if isinstance(exc, RunCancelled):
        return "cancelled"
    if isinstance(exc, GuardrailTripped):
        return "guardrail"
    if isinstance(exc, OutputValidationError):
        return "output_invalid"
    return "internal"
