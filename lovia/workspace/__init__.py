"""Workspaces: scoped filesystem/shell surfaces for agent tools.

A workspace gives an agent's file and shell tools a root directory and a
permission policy. Paths and shell commands share one three-valued ACL
(allow / ask / deny): the local backend enforces ``deny`` in the session,
routes ``ask`` through the human-approval channel, and judges shell commands
with the same path rules via a lexical guard; hard OS isolation is the job
of sandboxing executors or future backends implementing the same protocols.

What this package exports is the covered surface. Result types
(``lovia.workspace.types``), the backend protocols
(``lovia.workspace.protocol``), the local session (``lovia.workspace.local``)
and the helpers for a custom backend (``lovia.workspace.workspace``) are
importable from their submodules and may change in any release.
"""

from __future__ import annotations

from .errors import (
    PermissionDeniedError,
    WorkspaceClosedError,
    WorkspaceDisconnectedError,
    WorkspaceError,
)
from .policy import CommandRule, PathRule, WorkspacePolicy
from .rules import DEFAULT_BASELINE, DEV_TOOLS, IRREVERSIBLE, READ_ONLY
from .tools import path_permission
from .types import WorkspaceLimits
from .workspace import LocalWorkspace, Workspace, workspace_of

# After ``.workspace``: the remote config renders its prompt with it.
from .remote import RemoteHost, RemoteWorkspace  # noqa: E402

__all__ = [
    "CommandRule",
    "DEFAULT_BASELINE",
    "DEV_TOOLS",
    "IRREVERSIBLE",
    "LocalWorkspace",
    "PathRule",
    "PermissionDeniedError",
    "READ_ONLY",
    "RemoteHost",
    "RemoteWorkspace",
    "Workspace",
    "WorkspaceClosedError",
    "WorkspaceDisconnectedError",
    "WorkspaceError",
    "WorkspaceLimits",
    "WorkspacePolicy",
    "path_permission",
    "workspace_of",
]
