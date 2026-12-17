"""A minimal stdio MCP server speaking raw JSON-RPC — no SDK, so it serves
whichever mcp SDK major the client side runs. Tools span two pages so the
client's pagination is exercised, and one result per kind lovia reads fields
from (text, tool error, image). A call whose arguments say ``die`` kills
the server; one that says ``progress`` reports progress first, and one that
says ``wait`` answers that many seconds late. Started with
``--instructions=<text>``, its handshake answers with those instructions."""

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


def call(name: str, args: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    if args.get("die"):
        os._exit(1)  # the server is gone mid-call, with no answer
    time.sleep(args.get("wait", 0))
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


for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:  # a notification: nothing to answer
        continue
    result = handle(msg["method"], msg.get("params") or {})
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
    if result is None:
        reply["error"] = {"code": -32601, "message": f"unknown {msg['method']}"}
    else:
        reply["result"] = result
    print(json.dumps(reply), flush=True)
