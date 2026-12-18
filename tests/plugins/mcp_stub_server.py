"""A minimal stdio MCP server speaking raw JSON-RPC — no SDK, so it serves
whichever mcp SDK major the client side runs. Tools span two pages so the
client's pagination is exercised, and one result per kind lovia reads fields
from (text, tool error, image). A call whose arguments say ``die`` kills
the server; one that says ``progress`` reports progress first, and one that
says ``wait`` answers that many seconds late. Started with
``--instructions=<text>``, its handshake answers with those instructions.

Elicitation: ``elicit`` (the request's params) asks the client mid-call and
answers with what it said, as JSON; ``elicit_after`` asks once the call has
been answered, and ``last`` answers with what the client said to that;
``link`` refuses the call until the user has opened that URL (``-32042``);
``caps`` answers with the elicitation capability the client declared."""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

PAGES: dict[str | None, tuple[list[dict[str, Any]], str | None]] = {
    None: (
        [
            {
                "name": "add",
                "description": "Add two integers.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                    "required": ["a", "b"],
                },
            }
        ],
        "2",
    ),
    "2": (
        [
            {"name": "fail", "inputSchema": {"type": "object"}},
            {"name": "pic", "inputSchema": {"type": "object"}},
        ],
        None,
    ),
}


STATE: dict[str, Any] = {"capabilities": {}, "asked": 0, "last": None}
BACKLOG: list[dict[str, Any]] = []  # read while waiting for an answer
AFTER: list[dict[str, Any]] = []  # to ask once the call under way is answered


class Refused(Exception):
    def __init__(self, code: int, message: str, data: dict[str, Any]) -> None:
        self.error = {"code": code, "message": message, "data": data}


def _text(value: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(value)}]}


def elicit(params: dict[str, Any]) -> dict[str, Any]:
    """Ask the client, and wait for what it says; whatever else arrives
    meanwhile is kept for the main loop."""
    STATE["asked"] += 1
    ask = {"jsonrpc": "2.0", "id": f"e{STATE['asked']}", "method": "elicitation/create"}
    print(json.dumps({**ask, "params": params}), flush=True)
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("id") == ask["id"] and "method" not in msg:
            return msg.get("result") or {"error": msg.get("error")}
        BACKLOG.append(msg)
    raise SystemExit(0)


def call(name: str, args: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    if args.get("die"):
        os._exit(1)  # the server is gone mid-call, with no answer
    time.sleep(args.get("wait", 0))
    if args.get("caps"):
        return _text(STATE["capabilities"].get("elicitation"))
    if "elicit" in args:
        return _text(elicit(args["elicit"]))
    if "elicit_after" in args:
        AFTER.append(args["elicit_after"])
    if args.get("last"):
        return _text(STATE["last"])
    if "link" in args:
        link = {"mode": "url", "elicitationId": "1", "url": args["link"]}
        link["message"] = "Sign in first."
        raise Refused(-32042, "More is needed.", {"elicitations": [link]})
    if args.get("progress") and "progressToken" in meta:
        # Asked to: say how far it got before answering, and give the client
        # time to show it.
        note = {"progressToken": meta["progressToken"], "progress": 1, "total": 2}
        note["message"] = "halfway"
        print(
            json.dumps(
                {"jsonrpc": "2.0", "method": "notifications/progress", "params": note}
            ),
            flush=True,
        )
        time.sleep(0.5)
    if name == "add":
        return {"content": [{"type": "text", "text": str(args["a"] + args["b"])}]}
    if name == "fail":
        return {"content": [{"type": "text", "text": "boom"}], "isError": True}
    # A PNG's first bytes: images go out as what their bytes are.
    png = "iVBORw0KGgoAAAAA"
    return {"content": [{"type": "image", "mimeType": "image/png", "data": png}]}


def handle(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    if method == "initialize":
        flag = "--instructions="
        told = {
            "instructions": arg.removeprefix(flag)
            for arg in sys.argv[1:]
            if arg.startswith(flag)
        }
        STATE["capabilities"] = params.get("capabilities") or {}
        return {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "stub", "version": "0"},
            **told,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        tools, cursor = PAGES[params.get("cursor")]
        return {"tools": tools, **({"nextCursor": cursor} if cursor else {})}
    if method == "tools/call":
        meta = params.get("_meta") or {}
        return call(params["name"], params.get("arguments") or {}, meta)
    return None


def messages() -> Any:
    while True:
        if BACKLOG:
            yield BACKLOG.pop(0)
        elif line := sys.stdin.readline():
            yield json.loads(line)
        else:
            return


for msg in messages():
    if "id" not in msg or "method" not in msg:  # nothing to answer
        continue
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
    try:
        result = handle(msg["method"], msg.get("params") or {})
    except Refused as refused:
        reply["error"] = refused.error
    else:
        if result is None:
            reply["error"] = {"code": -32601, "message": f"unknown {msg['method']}"}
        else:
            reply["result"] = result
    print(json.dumps(reply), flush=True)
    while AFTER:
        time.sleep(0.2)  # the client has seen the call's answer by now
        STATE["last"] = elicit(AFTER.pop(0))
