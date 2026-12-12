"""Runner-level integration: the workspace as a plugin, and the shell policy."""

from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from lovia import Agent, RunContext, Runner, events, tool
from lovia.exceptions import UserError
from lovia.plugins import PluginInstance
from lovia.workspace import (
    CommandRule,
    PathRule,
    Workspace,
    WorkspacePolicy,
    path_permission,
)
from lovia.workspace.workspace import WorkspaceSessionBinding, setup_workspace
from tests.scripted_provider import ScriptedProvider, call, text


def _asks_outside(**kwargs) -> WorkspacePolicy:
    """coding, but asking before reads outside the root (it allows them)."""
    return replace(WorkspacePolicy.coding(**kwargs), read_outside="ask")


@pytest.mark.asyncio
async def test_workspace_injects_tools_and_instructions(tmp_path) -> None:
    (tmp_path / "hello.txt").write_text("hello from workspace", encoding="utf-8")
    provider = ScriptedProvider(
        [call("read_file", {"path": "hello.txt"}, call_id="read"), text("done")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        instructions="You are a focused coding agent.",
        plugins=[Workspace.local(str(tmp_path), mode="trusted")],
    )

    result = await Runner.run(agent, "read hello.txt")

    system_message = provider.calls[0][0]
    assert system_message.role == "system"
    assert "## Workspace" in system_message.content
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "hello from workspace" in tool_msg.content
    assert result.output == "done"


@pytest.mark.asyncio
async def test_background_status_reminder_reaches_the_view(tmp_path) -> None:
    # Turn 1 starts a background process; the turn-2 model view must carry the
    # transient status reminder (the workspace plugin's view injector), and
    # the persisted transcript must not.
    provider = ScriptedProvider(
        [
            call("shell", {"command": "sleep 5", "background": True}, call_id="bg"),
            text("started"),
        ]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="trusted")],
    )

    result = await Runner.run(agent, "start the server")

    marker = "Background processes:"
    turn_two = provider.calls[1]
    assert any(
        m.role == "user" and marker in (m.content or "") and "sleep 5" in m.content
        for m in turn_two
    )
    assert not any(marker in (getattr(e, "content", "") or "") for e in result.entries)
    # The runner-owned session closed at run end, killing the process with it.


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
@pytest.mark.asyncio
async def test_a_command_past_its_call_timeout_moves_with_its_id_kept(
    tmp_path,
) -> None:
    command = "for n in $(seq 1 3000); do echo line-$n; done; sleep 30"
    provider = ScriptedProvider(
        [call("shell", {"command": command, "timeout": 1}, call_id="s"), text("ok")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="trusted")],
        max_tool_output_chars=500,
    )

    result = await Runner.run(agent, "run it")

    (out,) = [m.content for m in result.messages if m.role == "tool"]
    assert out.startswith("moved to background as process bg-")
    assert "after 1s: still running" in out
    # Sized to the cap, newest kept: not cut in the middle by the runner.
    assert len(out) <= 500 and out.endswith("line-3000")
    assert "tool output truncated" not in out


@pytest.mark.asyncio
async def test_full_file_tool_round_trip(tmp_path) -> None:
    (tmp_path / "app.py").write_text("def foo():\n    return 1\n", encoding="utf-8")
    provider = ScriptedProvider(
        [
            call("grep_files", {"pattern": "return"}, call_id="g"),
            call(
                "edit_file",
                {"path": "app.py", "old": "return 1", "new": "return 2"},
                call_id="e",
            ),
            call("write_file", {"path": "new.txt", "content": "note"}, call_id="w"),
            call("list_files", {"pattern": "**/*"}, call_id="l"),
            text("all done"),
        ]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="trusted")],
    )

    result = await Runner.run(agent, "refactor")

    tool_outputs = [m.content for m in result.messages if m.role == "tool"]
    assert any("app.py:2" in out for out in tool_outputs)  # grep renderer
    assert (tmp_path / "app.py").read_text() == "def foo():\n    return 2\n"
    assert (tmp_path / "new.txt").read_text() == "note"
    assert any("new.txt" in out and "app.py" in out for out in tool_outputs)
    assert result.output == "all done"


@pytest.mark.asyncio
async def test_shell_ask_goes_through_approval(tmp_path) -> None:
    # ``printf`` is on no allow list, so under coding it asks (``echo`` is
    # read-only and would run unprompted).
    provider = ScriptedProvider(
        [call("shell", {"command": "printf hi"}, call_id="sh"), text("done")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="coding")],
    )

    handle = Runner.stream(agent, "run shell")
    saw_approval = False
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            saw_approval = True
            ev.approve()

    result = await handle.result()
    assert saw_approval is True
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "hi" in tool_msg.content


@pytest.mark.asyncio
async def test_shell_allow_rule_skips_approval(tmp_path) -> None:
    provider = ScriptedProvider(
        [call("shell", {"command": "echo ok"}, call_id="sh"), text("done")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[
            Workspace.local(
                str(tmp_path),
                mode="coding",
                command_rules=(CommandRule("echo", "allow"),),
            )
        ],
    )

    saw_approval = False
    handle = Runner.stream(agent, "run shell")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            saw_approval = True
            ev.approve()

    result = await handle.result()
    assert saw_approval is False
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "ok" in tool_msg.content


@pytest.mark.asyncio
async def test_shell_deny_rule_reports_error_to_model(tmp_path) -> None:
    provider = ScriptedProvider(
        [call("shell", {"command": "rm -rf ."}, call_id="sh"), text("understood")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[
            Workspace.local(
                str(tmp_path),
                mode="trusted",
                command_rules=(CommandRule("rm", "deny"),),
            )
        ],
    )

    result = await Runner.run(agent, "clean up")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "denied by workspace policy" in tool_msg.content
    assert result.output == "understood"


@pytest.mark.asyncio
async def test_readonly_workspace_exposes_no_shell_or_write(tmp_path) -> None:
    provider = ScriptedProvider(
        [call("shell", {"command": "echo hi"}, call_id="sh"), text("done")]
    )
    agent = Agent(
        name="reviewer",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="readonly")],
    )

    result = await Runner.run(agent, "run shell")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "not available" in tool_msg.content


@pytest.mark.asyncio
async def test_view_image_filtered_for_text_only_models(tmp_path) -> None:
    """The workspace bundle carries view_image, but an ambient tool whose
    results the model cannot see is not offered — calling it reports
    "not available" like any unknown tool."""
    (tmp_path / "s.png").write_bytes(b"png-bytes")
    provider = ScriptedProvider(
        [call("view_image", {"path": "s.png"}, call_id="v"), text("done")]
    )
    provider.supports_vision = False  # type: ignore[attr-defined]
    agent = Agent(
        name="t",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="readonly")],
    )

    result = await Runner.run(agent, "look at s.png")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "not available" in tool_msg.content


@pytest.mark.asyncio
async def test_view_image_gating_logged_once_per_model(tmp_path, caplog) -> None:
    """The 'not offering it' hint fires once per process, keyed by model."""
    import logging

    from lovia.runtime import loop as loop_mod

    class NamedScripted(ScriptedProvider):
        model = "textonly-model"
        supports_vision = False

    provider = NamedScripted([text("one"), text("two")])
    agent = Agent(
        name="t",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="readonly")],
    )
    loop_mod._logged_once.clear()
    with caplog.at_level(logging.INFO, logger="lovia.runtime.loop"):
        await Runner.run(agent, "first")
        await Runner.run(agent, "second")
    hints = [r for r in caplog.records if "not offering it" in r.getMessage()]
    assert len(hints) == 1


@pytest.mark.asyncio
async def test_view_image_offered_to_vision_models(tmp_path) -> None:
    from lovia.transcript import ToolResultEntry

    class VisionScripted(ScriptedProvider):
        supports_vision = True

    (tmp_path / "s.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    # A JPEG saved as .png goes out as what its bytes are; bytes that are no
    # image a provider takes are refused before they reach one.
    (tmp_path / "j.png").write_bytes(b"\xff\xd8\xff\xe0")
    (tmp_path / "x.png").write_bytes(b"abc")
    provider = VisionScripted(
        [
            call("view_image", {"path": "s.png"}, call_id="v"),
            call("view_image", {"path": "j.png"}, call_id="j"),
            call("view_image", {"path": "x.png"}, call_id="x"),
            text("saw it"),
        ]
    )
    agent = Agent(
        name="t",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="readonly")],
    )

    result = await Runner.run(agent, "look at s.png")

    png, jpeg, bad = [e for e in result.entries if isinstance(e, ToolResultEntry)]
    assert png.output == "s.png\n[image: image/png, 8 B]"
    assert png.parts is not None and len(png.parts) == 2
    assert jpeg.output == "j.png\n[image: image/jpeg, 4 B]"
    assert bad.is_error and "not PNG, JPEG, GIF or WebP" in bad.output
    assert result.output == "saw it"


@pytest.mark.asyncio
async def test_explicit_returns_images_tool_survives_text_model(tmp_path) -> None:
    """agent.tools is the user's own wiring — never filtered; the text-only
    model sees the projection (adapter degrade), not a missing tool."""
    from lovia.parts import ImagePart
    from lovia.transcript import ToolResultEntry

    @tool(returns_images=True)
    def fake_shot() -> list:
        """Return an image."""
        return [ImagePart(data="YQ==", mime_type="image/png")]

    provider = ScriptedProvider([call("fake_shot", {}, call_id="f"), text("ok")])
    agent = Agent(name="t", model=provider, tools=[fake_shot])

    result = await Runner.run(agent, "shoot")

    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert entry.output == "[image: image/png, 1 B]"
    assert entry.parts is not None


@pytest.mark.asyncio
async def test_file_tools_without_workspace_fail_with_hint(tmp_path) -> None:
    from lovia.workspace.tools import read_file

    provider = ScriptedProvider(
        [call("read_file", {"path": "x.txt"}, call_id="r"), text("done")]
    )
    agent = Agent(name="bare", model=provider, tools=[read_file])

    result = await Runner.run(agent, "read")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "No workspace is configured" in tool_msg.content


@pytest.mark.asyncio
async def test_workspace_tool_conflicts_raise(tmp_path) -> None:
    @tool(name="read_file")
    async def custom_read_file() -> str:
        """Custom conflicting reader."""
        return "custom"

    provider = ScriptedProvider([text("unused")])
    agent = Agent(
        name="coder",
        model=provider,
        tools=[custom_read_file],
        plugins=[Workspace.local(str(tmp_path))],
    )

    with pytest.raises(Exception, match="Tool name conflict"):
        await Runner.run(agent, "go")


@pytest.mark.asyncio
async def test_two_workspaces_on_one_agent_are_refused(tmp_path) -> None:
    ws = Workspace.local(str(tmp_path))
    agent = Agent(
        name="coder", model=ScriptedProvider([text("unused")]), plugins=[ws, ws]
    )

    with pytest.raises(UserError, match="'workspace'"):
        await Runner.run(agent, "go")


@pytest.mark.asyncio
async def test_a_later_plugin_sees_the_workspace_session(tmp_path) -> None:
    seen: list[object] = []

    class Peek:
        name = "peek"

        async def setup(self, ctx) -> PluginInstance:
            seen.append(ctx.workspace)
            return PluginInstance()

    ws = Workspace.local(str(tmp_path))
    for plugins in ([ws, Peek()], [Peek(), ws]):
        agent = Agent(name="a", model=ScriptedProvider([text("ok")]), plugins=plugins)
        await Runner.run(agent, "go")

    assert seen[0] is not None and seen[1] is None


@pytest.mark.asyncio
async def test_outside_read_asks_then_succeeds_when_approved(tmp_path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    shared = tmp_path / "shared.txt"
    shared.write_text("outside data", encoding="utf-8")

    provider = ScriptedProvider(
        [call("read_file", {"path": str(shared)}, call_id="r"), text("done")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(root), policy=_asks_outside())],
    )

    handle = Runner.stream(agent, "read the shared file")
    saw_approval = False
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            saw_approval = True
            assert ev.call.name == "read_file"
            ev.approve()

    result = await handle.result()
    assert saw_approval is True
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "outside data" in tool_msg.content


@pytest.mark.asyncio
async def test_outside_read_rejected_reports_denial(tmp_path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    shared = tmp_path / "shared.txt"
    shared.write_text("outside data", encoding="utf-8")

    provider = ScriptedProvider(
        [call("read_file", {"path": str(shared)}, call_id="r"), text("ok")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(root), policy=_asks_outside())],
    )

    handle = Runner.stream(agent, "read the shared file")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            ev.reject()

    result = await handle.result()
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "outside data" not in tool_msg.content


def _sender(sent: list[str]):
    """A custom tool that reads its ``path`` to send it somewhere."""

    @tool(permission=path_permission("read"))
    async def send_file(ctx: RunContext, path: str) -> str:
        """Send a file to the user."""
        sent.append((await ctx.workspace.read_text(path)).content)
        return "sent"

    return send_file


@pytest.mark.asyncio
async def test_path_permission_asks_before_a_custom_tool_reads_outside(
    tmp_path,
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    shared = tmp_path / "shared.txt"
    shared.write_text("outside data", encoding="utf-8")
    sent: list[str] = []
    provider = ScriptedProvider(
        [call("send_file", {"path": str(shared)}, call_id="s"), text("done")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        tools=[_sender(sent)],
        plugins=[Workspace.local(str(root), policy=_asks_outside())],
    )

    handle = Runner.stream(agent, "send me the shared file")
    asked = []
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            asked.append(ev.call.name)
            assert ev.reason  # the policy's own, as for read_file
            ev.approve()
    await handle.result()
    assert asked == ["send_file"]
    assert sent == ["outside data"]


@pytest.mark.asyncio
async def test_path_permission_denies_before_a_custom_tool_runs(tmp_path) -> None:
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    sent: list[str] = []
    provider = ScriptedProvider(
        [call("send_file", {"path": ".env"}, call_id="s"), text("understood")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        tools=[_sender(sent)],
        plugins=[
            Workspace.local(
                str(tmp_path),
                mode="trusted",
                path_rules=(PathRule(".env", "deny", reason="secrets stay here"),),
            )
        ],
    )

    result = await Runner.run(agent, "send me .env")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    # Refused before the tool ran, not by the session inside it.
    assert tool_msg.content == "Tool send_file was denied by policy: secrets stay here"
    assert sent == []


@pytest.mark.parametrize("ops", [(), ("exec",), ("read", "delete")])
def test_path_permission_refuses_unknown_ops(ops) -> None:
    with pytest.raises(UserError, match="'read' and/or 'write'"):
        path_permission(*ops)


@pytest.mark.asyncio
async def test_inside_reads_do_not_ask_under_coding(tmp_path) -> None:
    (tmp_path / "in.txt").write_text("inside", encoding="utf-8")
    provider = ScriptedProvider(
        [call("read_file", {"path": "in.txt"}, call_id="r"), text("done")]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="coding")],
    )

    handle = Runner.stream(agent, "read")
    saw_approval = False
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            saw_approval = True
            ev.approve()

    result = await handle.result()
    assert saw_approval is False
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "inside" in tool_msg.content


@pytest.mark.asyncio
async def test_shell_touching_outside_path_asks_under_coding(tmp_path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    outside = tmp_path / "notes.txt"
    outside.write_text("outside notes", encoding="utf-8")

    provider = ScriptedProvider(
        [
            call(
                "shell",
                {"command": f"head -n1 {outside}"},
                call_id="sh",
            ),
            text("done"),
        ]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[
            Workspace.local(
                str(root),
                policy=_asks_outside(command_rules=(CommandRule("head", "allow"),)),
            )
        ],
    )

    handle = Runner.stream(agent, "peek outside")
    saw_approval = False
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            saw_approval = True  # the path claim escalated an allowed command
            ev.approve()

    result = await handle.result()
    assert saw_approval is True
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "outside notes" in tool_msg.content


@pytest.mark.asyncio
async def test_user_owned_session_survives_runs(tmp_path) -> None:
    (tmp_path / "one.txt").write_text("one", encoding="utf-8")

    async with Workspace.local(str(tmp_path), mode="trusted").session() as binding:
        provider = ScriptedProvider(
            [call("read_file", {"path": "one.txt"}, call_id="r1"), text("first")]
        )
        agent = Agent(name="coder", model=provider, plugins=[binding])
        await Runner.run(agent, "read")

        # The session is still usable after the run finished.
        session = await binding.open()
        content = await session.read_text("one.txt")
        assert content.content == "one"


@pytest.mark.asyncio
async def test_a_custom_backend_binds_a_session_across_runs(tmp_path) -> None:
    (tmp_path / "one.txt").write_text("one", encoding="utf-8")
    local = Workspace.local(str(tmp_path), mode="trusted")

    class Backend:
        """A ``WorkspaceLike`` that is not a ``LocalWorkspace``."""

        name = "workspace"
        close_after_run = True
        opened = 0

        async def setup(self, ctx) -> PluginInstance:
            return await setup_workspace(self, ctx)

        async def open(self):
            Backend.opened += 1
            return await local.open()

        tools = staticmethod(local.tools)
        instructions = staticmethod(local.instructions)
        view_injectors = staticmethod(local.view_injectors)

    backend = Backend()
    session = await backend.open()
    binding = WorkspaceSessionBinding(backend, session)
    try:
        for reply in ("first", "second"):
            provider = ScriptedProvider(
                [call("read_file", {"path": "one.txt"}, call_id="r"), text(reply)]
            )
            agent = Agent(name="coder", model=provider, plugins=[binding])
            result = await Runner.run(agent, "read")
            assert result.output == reply
        # Both runs used the bound session: the runner neither opened another
        # nor closed this one.
        assert Backend.opened == 1
        assert (await session.read_text("one.txt")).content == "one"
    finally:
        await session.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
async def test_a_running_command_reports_its_output_as_progress(tmp_path) -> None:
    provider = ScriptedProvider(
        [
            call(
                "shell",
                {"command": "echo one; sleep 0.6; echo two; sleep 0.6"},
                call_id="sh",
            ),
            call("shell", {"command": "sleep 0.5", "background": True}, call_id="bg"),
            text("done"),
        ]
    )
    agent = Agent(
        name="coder",
        model=provider,
        plugins=[Workspace.local(str(tmp_path), mode="trusted")],
    )
    seen = [ev async for ev in Runner.stream(agent, "go")]
    progress = [ev for ev in seen if isinstance(ev, events.ToolCallProgress)]
    # The tail so far, growing, and only for the foreground command.
    assert [ev.message for ev in progress] == ["one\n", "one\ntwo\n"]
    assert {ev.call.id for ev in progress} == {"sh"}
