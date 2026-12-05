"""Runtime reconfiguration: build, serve and hot-swap the configured agents.

The single choke point for "the configuration changed": every run entry
(chat, stream, reconnect, scheduler fire, subagent task) resolves its Agent
through ``RouterDeps.agents`` at message time, and in-flight runs hold
``replace()`` copies — so atomically replacing the registry applies a new
configuration to every *next* message while running turns finish undisturbed
on the old providers.

Owned by :func:`~lovia.web.default_app` (what ``lovia web`` serves): an app
from ``create_app`` alone configures its agents in code and never sees this
class.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...agent import Agent
from ...exceptions import UserError
from ...http_config import resolve_trust_env
from ...plugins import Memory
from ...providers import Provider, provider_from_string
from ...providers._windows import clear_endpoint_cache
from ...run_context import RunContext
from ...tools import HumanChannel, Tool
from ...workspace import LocalWorkspace
from ..followups import FollowupRequest, generate_followups
from ..sse import ConfigChangedData
from ..transcribe import TranscribeFn, openai_transcriber
from .check import mask_key
from .schema import DEFAULT_AGENT_ID, Connection, WebConfig
from .storage import LoadedConfig, config_writable, load_config, save_config

if TYPE_CHECKING:
    from ..api.deps import RouterDeps
    from ..builder import Customize, Deployment
    from ..originals import FileOriginals
    from ..store import ChatStore

log = logging.getLogger("lovia.web.config")


def _text(path: Path) -> str | None:
    """The config file as it is on disk; ``None`` when there is none. One
    that is there but unreadable raises: it must not pass for absent, or a
    save would replace it."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UserError(f"cannot read {path}: {exc}") from exc


# How long a retired provider may wait for its last run to finish before we
# give up and leak it (never close a client under a marathon run).
# The switch every client reads (lovia.http_config.resolve_trust_env).
_TRUST_ENV = "LOVIA_HTTP_TRUST_ENV"
_RETIRE_TIMEOUT = 600.0
_RETIRE_POLL = 5.0


class ConfigRuntime:
    """Applies a :class:`WebConfig` to a running server.

    Built by the CLI with everything agent assembly needs (the deployment's
    launch constraints, the shared store, the ask_human channel), then bound
    to the app's ``RouterDeps`` by ``create_app``. ``apply()`` is the one
    write path: validate by building first, persist, then swap.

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
        self.loaded = loaded
        self.store = store
        self.question_channel = question_channel
        # ``default_app(customize=)``: applied to every agent a build makes.
        self.customize = customize
        # Set by create_app when the app runs without its own auth guard —
        # the config write endpoints then insist on a loopback Host header
        # (the DNS-rebinding guard; see api/config.py).
        self.require_local_host = False
        # Names besides this machine's own that pass that check: what
        # ``serve(allowed_hosts=)`` was given.
        self.allowed_hosts: frozenset[str] = frozenset()
        self._deps: RouterDeps | None = None
        self._lock = asyncio.Lock()
        # The file's text as this process last read or wrote it: a different
        # one on disk is a hand edit (see ``catch_up``).
        self._on_disk = _text(loaded.path)
        self._retire_tasks: set[asyncio.Task[None]] = set()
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
        # What a chat on a model other than the default runs on, by model
        # id: its provider and vision tool, built on first use and kept
        # until the configuration changes.
        self._chat_models: dict[str, tuple[Provider, Tool | None]] = {}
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
    def config(self) -> WebConfig:
        return self.loaded.config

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

    @property
    def writable(self) -> bool:
        """Whether Settings can save: a read-only ``config.json`` (say, a
        read-only mount) makes every config write refuse up front."""
        return config_writable(self.loaded.path)

    def bind(self, deps: "RouterDeps") -> None:
        """Attach the mutation surface (called once by ``create_app``)."""
        self._deps = deps

    @staticmethod
    def serveable(config: WebConfig) -> list[str]:
        """What stops ``config`` from serving; empty when it can.

        The completeness rule: a default profile must exist,
        and an official-host endpoint must have its key.
        """
        profile = config.default_profile()
        if profile is None:
            return ["model"]
        return Connection.from_profile(profile).missing()

    @property
    def configured(self) -> bool:
        return not self.serveable(self.config)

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
        missing = self.serveable(config)
        if missing:
            raise UserError(f"no {' or '.join(missing)} configured")
        profile = config.default_profile()
        assert profile is not None  # serveable() checked it
        conn = Connection.from_profile(profile)
        assert conn.model is not None
        provider = provider_from_string(
            conn.model,
            api_key=conn.api_key,
            base_url=conn.base_url,
            supports_vision=profile.vision_override(),
            extra_body=profile.extra_body,
            trust_env=profile.trust_env,
            max_tokens=profile.max_tokens,
        )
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

    def on_model(self, agent: Agent[Any], model_id: str) -> Agent[Any]:
        """``agent`` on the configured model ``model_id`` — a chat's own
        pick; one that is gone is the default. An agent already on that
        model's provider is returned as it is. The default's provider is
        the one the served assistant runs on now (as a ``customize`` hook
        left it), so a pick of it changes nothing on that assistant, and
        moves an agent built before a Settings change, or put elsewhere by
        the hook, onto it. Raises :class:`UserError` for a model that can't
        be run on (no API key, an unknown vendor prefix)."""
        from ..builder import on_model, resolve_vision_tool, resolve_workspace

        config = self.config
        profile = config.profile(model_id) or config.default_profile()
        if profile is None:
            return agent
        built = self._served() if profile.id == config.roles.chat else None
        if built is None:
            built = self._chat_models.get(profile.id)
        if built is None:
            conn = Connection.from_profile(profile)
            gaps = conn.missing()
            if gaps or conn.model is None:
                raise UserError(
                    f"model {profile.display_name!r} has no {' or '.join(gaps)}",
                    hint="complete it in Settings → Models, or pick another "
                    "model for this chat",
                )
            try:
                provider = provider_from_string(
                    conn.model,
                    api_key=conn.api_key,
                    base_url=conn.base_url,
                    supports_vision=profile.vision_override(),
                    extra_body=profile.extra_body,
                    trust_env=profile.trust_env,
                    max_tokens=profile.max_tokens,
                )
            except ValueError as exc:
                raise UserError(str(exc)) from exc
            vision = resolve_vision_tool(
                provider, resolve_workspace(self.deployment), config.vision_profile()
            )
            built = self._chat_models[profile.id] = (provider, vision)
        # Only the default is left alone when already there: any other pick
        # brings settings of its own (its window, its vision tool).
        if profile.id == config.roles.chat and agent.model is built[0]:
            return agent
        return on_model(agent, built[0], profile, built[1])

    def _served(self) -> tuple[Provider | str, Tool | None] | None:
        """The served assistant's model and vision tool; None before one
        is served."""
        from ..vision import DESCRIBE_IMAGE

        served = self._deps.agents.get(DEFAULT_AGENT_ID) if self._deps else None
        if served is None or served.model is None:
            return None
        vision = next((t for t in served.tools if t.name == DESCRIBE_IMAGE), None)
        return served.model, vision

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

    # ---------------------------------------------------------- applying -

    def _save(self, config: WebConfig) -> None:
        save_config(config, self.loaded.path)
        self.loaded.exists = True
        self._on_disk = _text(self.loaded.path)

    async def catch_up(self) -> None:
        """Adopt a ``config.json`` edited by hand since it was read or written.

        A save writes the whole document from memory, so every Settings write
        calls this first: the edit is applied like a save of its own, and the
        write then builds on it instead of reverting it. A file that no
        longer loads raises, which leaves it alone for its editor to fix.
        """
        text = _text(self.loaded.path)
        if text is None or text == self._on_disk:
            return
        edited = load_config(self.loaded.path)
        assert edited is not None  # its text was just read
        await self.apply(edited, persist=False, settings_only=True)
        self._on_disk = text

    async def apply(
        self, config: WebConfig, *, persist: bool = True, settings_only: bool = False
    ) -> None:
        """Adopt ``config``: build (validates), persist, swap the served agents.

        Ordering is the safety story: nothing is written or served until the
        new configuration proved it can build. In-flight runs keep their
        agent copies (and the run limits they started with); a replaced
        provider is retired (closed) once no live run still holds it.
        Serialized — concurrent writes apply one at a time. Besides the
        agents it replaces only what changed: the turn limit, the aux model.

        ``settings_only`` marks a write that touches no model (the
        assistant's settings): before a model is configured there is nothing
        to build or serve, so it is saved for when one arrives instead of
        refused.
        """
        async with self._lock:
            # Adopted only once saved: a failed write leaves the old one,
            # so a retry still sees what changed.
            if settings_only and self.serveable(config):
                if persist:
                    self._save(config)
                self.loaded.config = config
                self._route(config)
                return
            # The new System proxy before the build, whose clients read it;
            # back to the old one if the build or the save fails.
            self._route(config)
            try:
                agents, aux_model = self.build(config)
                if persist:
                    self._save(config)
            except BaseException:
                self._route(self.config)
                raise
            previous = self.config
            self.loaded.config = config
            deps = self._deps
            if deps is None:  # not bound yet (boot builds its own agents)
                return
            # A save replaces only what it changed, so one that leaves the
            # turn limit or the aux role alone keeps what create_app was
            # given. The limit is read when a run starts: the next run gets
            # it, a running one keeps what it began with.
            if config.assistant.max_turns != previous.assistant.max_turns:
                deps.max_turns = self.max_turns()
            # Built for nothing, unless the role changed — or this is the
            # first build that serves one: the boot had none to build.
            stale_aux: object = aux_model
            first = bool(self.serveable(previous)) and aux_model is not None
            # The System proxy too: an aux model that follows it was built
            # on the old route.
            if (
                first
                or config.aux_profile() != previous.aux_profile()
                or config.trust_env != previous.trust_env
            ):
                old_aux = deps.followup_model
                stale_aux = old_aux if old_aux is not aux_model else None
                deps.title_model = aux_model
                deps.followup_model = aux_model
            old = dict(deps.agents)
            # In place: everything holding the registry sees the swap.
            deps.agents.clear()
            deps.agents.update(agents)
            # The fresh Subagents plugins have empty seams; give them the
            # app's supervised delivery (create_app wired only the boot ones)
            # and the children the old ones still run.
            from ..subagents import _carry_over, _wire

            _wire(deps)
            _carry_over(old, agents)
            # Endpoint-window memos are keyed by (endpoint, model): a changed
            # connection must not inherit a stale probe result.
            clear_endpoint_cache()
            served = {id(a.model) for a in agents.values()}
            served |= {id(deps.title_model), id(deps.followup_model)}
            retired: set[int] = set()
            for agent in old.values():
                if id(agent.model) not in served | retired:
                    retired.add(id(agent.model))
                    self._retire(agent.model)
            # Chats on their own model: built for the configuration that
            # was, so the next run builds anew.
            for provider, _vision in self._chat_models.values():
                self._retire(provider)
            self._chat_models.clear()
            # The aux provider only ever serves transient title/follow-up
            # calls, which no supervisor entry holds — the retire grace
            # period is what covers one caught mid-swap. A provider factory
            # may hand back the very instance still served: that one stays.
            if stale_aux is not None and id(stale_aux) not in served:
                self._retire(stale_aux)
            profile = config.default_profile()
            assert profile is not None
            deps.emit(
                "config_changed",
                ConfigChangedData(
                    configured=True,
                    model=profile.model,
                    profile_id=profile.id,
                    name=profile.display_name,
                ),
            )
            log.info(
                "configuration applied: model %s (%s)",
                profile.model,
                mask_key(profile.api_key),
            )

    # ---------------------------------------------------------- retiring -

    def _retire(self, provider: object) -> None:
        """Close a replaced provider once no live run still uses it."""
        if not hasattr(provider, "aclose"):
            return
        task = asyncio.create_task(self._retire_provider(provider))
        self._retire_tasks.add(task)
        task.add_done_callback(self._retire_tasks.discard)

    async def _retire_provider(self, provider: object) -> None:
        deps = self._deps
        assert deps is not None
        waited = 0.0
        while waited < _RETIRE_TIMEOUT:
            if not self._provider_in_use(provider):
                break
            await asyncio.sleep(_RETIRE_POLL)
            waited += _RETIRE_POLL
        else:
            # A marathon run still streams on it: leak one HTTP client
            # rather than kill the run mid-flight.
            log.debug(
                "retired provider still in use after %ss; leaving open", _RETIRE_TIMEOUT
            )
            return
        # Small grace for a run that *just* finished (title/followup tasks
        # capture the model at call start).
        await asyncio.sleep(1.0)
        with suppress(Exception):
            await provider.aclose()  # type: ignore[attr-defined]

    def _provider_in_use(self, provider: object) -> bool:
        deps = self._deps
        if deps is None or deps._supervisor is None:
            return False
        return any(
            getattr(ctrl.agent, "model", None) is provider
            for _sid, ctrl in deps._supervisor
        )
