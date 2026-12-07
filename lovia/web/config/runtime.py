"""Runtime reconfiguration, the lovia assistant's half: what the served
agent is, by the ``assistant`` section and the rest of Settings.

The file, the registry swap and each chat's own model are
:class:`~.models.ModelRuntime`'s, which builds through this class.

Owned by :func:`~lovia.web.default_app` (what ``lovia web`` serves): an app
from ``create_app`` alone configures its agents in code and never sees this
class.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...agent import Agent
from ...exceptions import UserError
from ...http_config import resolve_trust_env
from ...plugins import Memory
from ...providers import Provider, provider_from_string
from ...run_context import RunContext
from ...tools import HumanChannel, Tool
from ...workspace import LocalWorkspace
from ..followups import FollowupRequest, generate_followups
from ..transcribe import TranscribeFn, openai_transcriber
from .models import ModelRuntime
from .schema import Connection, ModelProfile, WebConfig
from .storage import LoadedConfig, config_writable, save_config

if TYPE_CHECKING:
    from ..api.deps import RouterDeps
    from ..builder import Customize, Deployment
    from ..originals import FileOriginals
    from ..store import ChatStore

# The switch every client reads (lovia.http_config.resolve_trust_env).
_TRUST_ENV = "LOVIA_HTTP_TRUST_ENV"


def _provider(profile: ModelProfile) -> Provider:
    """The provider a complete ``profile`` names. ``ValueError`` for an
    unknown vendor prefix."""
    conn = Connection.from_profile(profile)
    assert conn.model is not None
    return provider_from_string(
        conn.model,
        api_key=conn.api_key,
        base_url=conn.base_url,
        supports_vision=profile.vision_override(),
        extra_body=profile.extra_body,
        trust_env=profile.trust_env,
        max_tokens=profile.max_tokens,
    )


class ConfigRuntime:
    """The lovia assistant, as a :class:`WebConfig` configures it.

    Built by the CLI with everything agent assembly needs (the deployment's
    launch constraints, the shared store, the ask_human channel). Its
    ``models`` — the :class:`ModelRuntime` that ``create_app`` binds to the
    app's ``RouterDeps`` — owns the file and the one write path, ``apply()``,
    and builds through here.

    It serves one agent, named :data:`DEFAULT_AGENT_ID`, with the
    ``assistant`` section's settings.
    """

    def __init__(
        self,
        *,
        deployment: "Deployment | None" = None,
        loaded: LoadedConfig,
        store: "ChatStore",
        question_channel: HumanChannel | None = None,
        customize: "Customize | None" = None,
    ) -> None:
        from ..builder import Deployment

        self.deployment = deployment if deployment is not None else Deployment()
        self.models = ModelRuntime(
            loaded,
            chat_model=self._chat_model,
            prepare=self._route,
            on_applied=self._applied,
            # Looked up at each call, on this object and in this module:
            # where the tests replace them.
            build=lambda config: self.build(config),
            save=lambda config, path: save_config(config, path),
            writable=lambda _path: self.writable,
        )
        self.store = store
        self.question_channel = question_channel
        # ``default_app(customize=)``: applied to every agent a build makes.
        self.customize = customize
        # Built on first need and kept across ``apply``: it holds the notes
        # files' locks, so a run still on the old agents and the editor (or
        # clear_scope) on the new ones must share the one instance.
        self._memory: Memory | None = None
        # Each MCP server's last connection (Settings shows it), and where a
        # run reports one it started without: kept across ``apply`` too.
        from ..mcp import MCPBook
        from ..project_mcp import ProjectMCP

        self.mcp = MCPBook(unavailable=self._mcp_unavailable)
        # The files' earlier versions, when the deployment keeps them: one
        # plugin across ``apply``, as its store's locks must be one.
        self.originals: FileOriginals | None = None
        if self.deployment.originals is not None:
            from ..originals import FileOriginals, Originals, run_facts

            self.originals = FileOriginals(
                Originals(self.deployment.originals), run_facts(lambda: self._deps)
            )
        # Which of a project's own servers (its ``.mcp.json``) are on.
        self.project_mcp = ProjectMCP(self.deployment.home)
        # The System proxy as lovia was started, for a config that sets none.
        self._launch_trust_env = os.environ.get(_TRUST_ENV)
        self.launch_trust_env = resolve_trust_env(None)
        # Whether anything acts on ``keep_awake`` (``default_app`` does, on a
        # machine whose sleep can be held off); Settings shows the switch
        # only then.
        self.keeps_awake = False
        self._route(self.config)

    # ------------------------------------------------------------- state -

    @property
    def _deps(self) -> "RouterDeps | None":
        return self.models.deps

    @property
    def loaded(self) -> LoadedConfig:
        return self.models.loaded

    @property
    def config(self) -> WebConfig:
        return self.models.config

    @property
    def configured(self) -> bool:
        return self.models.configured

    @property
    def writable(self) -> bool:
        """Whether Settings can save: a read-only ``config.json`` (say, a
        read-only mount) makes every config write refuse up front."""
        return config_writable(self.loaded.path)

    @property
    def require_local_host(self) -> bool:
        return self.models.require_local_host

    @require_local_host.setter
    def require_local_host(self, value: bool) -> None:
        self.models.require_local_host = value

    async def apply(
        self, config: WebConfig, *, persist: bool = True, settings_only: bool = False
    ) -> None:
        """:meth:`ModelRuntime.apply`."""
        await self.models.apply(config, persist=persist, settings_only=settings_only)

    def on_model(self, agent: Agent[Any], model_id: str) -> Agent[Any]:
        """:meth:`ModelRuntime.on_model`."""
        return self.models.on_model(agent, model_id)

    def _route(self, config: WebConfig) -> None:
        """``config``'s System proxy, for every client whose own setting is
        the default: each reads ``LOVIA_HTTP_TRUST_ENV`` as it is built — a
        provider, an MCP connection — or as it sends, as ``web_fetch`` does.
        Process-wide, as that variable is: one lovia web per process."""
        value = (
            self._launch_trust_env
            if config.trust_env is None
            else ("1" if config.trust_env else "0")
        )
        if value is None:
            os.environ.pop(_TRUST_ENV, None)
        else:
            os.environ[_TRUST_ENV] = value

    def _applied(self, previous: WebConfig, config: WebConfig) -> None:
        """``ModelRuntime``'s ``on_applied``. A save replaces only what it
        changed, so one that leaves the turn limit alone keeps what
        create_app was given. The limit is read when a run starts: the next
        run gets it, a running one keeps what it began with."""
        deps = self._deps
        if deps is not None and (
            config.assistant.max_turns != previous.assistant.max_turns
        ):
            deps.max_turns = self.max_turns()

    def _mcp_unavailable(
        self, ctx: RunContext[Any], failed: list[tuple[str, str]]
    ) -> None:
        """Tell the chat whose run started without some MCP servers."""
        from ..sse import MCPUnavailable

        deps = self._deps
        ctrl = deps.supervisor.get(ctx.session_id) if deps and ctx.session_id else None
        if ctrl is not None:
            ctrl.announce(MCPUnavailable(servers=failed))

    # ---------------------------------------------------------- building -

    def build(
        self, config: WebConfig | None = None
    ) -> tuple[dict[str, Agent[Any]], Provider | None]:
        """Construct the served pieces for ``config`` (no side effects but
        the one Memory plugin, built on first need and reused by every build).

        Returns ``(agents, aux_model)``: the one served agent by name, and
        the aux model that serves titles and follow-ups, or ``None`` for
        "the agent's own". The CLI boot and ``apply`` both build through
        here, so a field can't reach one path and miss the other. Raises
        :class:`UserError` when the configuration cannot serve and
        ``ValueError`` for an unknown vendor prefix — callers turn both
        into their surface's error shape.
        """
        from ..builder import build_agent, resolve_aux_model, resolve_memory

        config = config if config is not None else self.config
        missing = ModelRuntime.serveable(config)
        if missing:
            raise UserError(f"no {' or '.join(missing)} configured")
        profile = config.default_profile()
        assert profile is not None  # serveable() checked it
        provider = _provider(profile)
        memory = None
        if config.assistant.memory:
            if self._memory is None:
                self._memory = resolve_memory(True, self.deployment.home / "memory")
            memory = self._memory
        agent = build_agent(
            self.deployment,
            self.store,
            provider,
            question_channel=self.question_channel,
            config=config,
            memory=memory,
            mcp=self.mcp,
            project_mcp=self.project_mcp,
            customize=self.customize,
            originals=self.originals,
        )
        return {agent.name: agent}, resolve_aux_model(config.aux_profile())

    def max_turns(self) -> int:
        """The turn limit — ``create_app(max_turns=)`` — for every agent this
        serves, by whatever key ``build`` serves it under, and for their
        background children, which run under names of their own."""
        return self.config.assistant.max_turns

    def workspace_for(self, agent: Agent[Any], root: Path, mode: str) -> LocalWorkspace:
        """A chat's workspace in ``mode`` — ``WorkspaceSwitch.build`` for the
        CLI, with the auto-allowed commands. Built from the current
        configuration each run, so a change to them reaches every coding
        chat's next run."""
        from ..builder import resolve_workspace

        workspace = resolve_workspace(
            self.deployment, self.config.assistant, root=root, mode=mode
        )
        assert workspace is not None  # a switch exists only with a workspace
        return workspace

    def agent_for(self, agent: Agent[Any], root: Path) -> Agent[Any]:
        """``WorkspaceSwitch.agent_for`` for the CLI: the directory's
        ``AGENTS.md`` and skills, by the current settings."""
        from ..builder import instructions_policy, project_agent

        return project_agent(
            agent, root, self.config, instructions_policy(self.deployment)
        )

    def agent_for_remote(self, agent: Agent[Any], ref: Any) -> Agent[Any]:
        """``WorkspaceSwitch.agent_for_remote`` for the CLI: the served
        agent without the launch directory's ``AGENTS.md`` and skills."""
        from ..builder import remote_agent

        return remote_agent(agent, self.config)

    def _chat_model(self, profile: ModelProfile) -> tuple[Provider, Tool | None]:
        """``ModelRuntime``'s ``chat_model``: the provider and vision tool
        of a chat that picked ``profile``."""
        from ..builder import resolve_vision_tool, resolve_workspace

        try:
            provider = _provider(profile)
        except ValueError as exc:
            raise UserError(str(exc)) from exc
        vision = resolve_vision_tool(
            provider, resolve_workspace(self.deployment), self.config.vision_profile()
        )
        return provider, vision

    async def followups(self, request: FollowupRequest) -> Sequence[str]:
        """``create_app(followups=)`` for the CLI: the built-in suggester,
        while Settings keeps suggestions on."""
        deps = self._deps
        on = self.config.assistant.followups
        if not on or deps is None or request.agent not in deps.agents:
            return []
        model = deps.followup_model or deps.agents[request.agent].model
        if model is None:  # pragma: no cover - a served agent has a model
            return []
        return await generate_followups(request, model=model)

    def transcriber(self) -> TranscribeFn | None:
        """Voice input's transcriber, as configured now; None while it is off."""
        endpoint = self.config.voice_endpoint()
        if endpoint is None:
            return None
        url, api_key, _ = endpoint
        voice = self.config.voice
        trust_env = None
        if voice.connection is not None:
            # A borrowed connection brings the key its chats run on: one left
            # out of the file is the provider's own environment lookup.
            api_key = api_key or os.environ.get("OPENAI_API_KEY")
            # And their route: the same gateway, through the proxy or not.
            profile = self.config.profile(voice.connection)
            trust_env = profile.trust_env if profile is not None else None
        return openai_transcriber(
            base_url=url,
            api_key=api_key,
            model=voice.model,
            language=voice.language,
            trust_env=trust_env,
        )

    def take_seconds(self) -> int | None:
        """The longest take voice input's service accepts, where known."""
        endpoint = self.config.voice_endpoint()
        return endpoint[2] if endpoint else None
