"""The models half of runtime reconfiguration: ``config.json`` as a file,
the served registry, and each chat's own model.

The single choke point for "the configuration changed": every run entry
(chat, stream, reconnect, scheduler fire, subagent task) resolves its Agent
through ``RouterDeps.agents`` at message time, and in-flight runs hold
``replace()`` copies — so atomically replacing the registry applies a new
configuration to every *next* message while running turns finish undisturbed
on the old providers.

What the agents *are* is not decided here: :class:`ModelRuntime` builds
through the ``build`` it is given. :class:`~.runtime.ConfigRuntime` — the
lovia assistant's half — gives it one; ``create_app(settings_dir=)`` gives
it another, its agents on the configured model.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...agent import Agent
from ...exceptions import UserError
from ...providers import Provider, provider_from_string
from ...providers._windows import clear_endpoint_cache
from ...tools import Tool
from ..sse import ConfigChangedData
from .check import mask_key
from .schema import Connection, ModelProfile, WebConfig
from .storage import LoadedConfig, config_writable, load_config, save_config

if TYPE_CHECKING:
    from ...workspace import LocalWorkspace
    from ..api.deps import RouterDeps

log = logging.getLogger("lovia.web.config")

# The served agents by name, and the aux model that serves titles
# (``None``: the agent's own).
Built = tuple[dict[str, Agent[Any]], Provider | None]

# A profile's provider, made in place of each role's own construction (which
# a ``None`` keeps): only ``lovia.web.testing`` gives one.
ProviderFactory = Callable[[ModelProfile], Provider]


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


def profile_provider(profile: ModelProfile) -> Provider:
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


def default_model(
    config: WebConfig, make: ProviderFactory | None = None
) -> tuple[ModelProfile, Provider]:
    """The default profile of ``config`` and its provider: what a build
    serves. :class:`UserError` when ``config`` cannot serve, ``ValueError``
    for an unknown vendor prefix."""
    missing = ModelRuntime.serveable(config)
    if missing:
        raise UserError(
            f"no {' or '.join(missing)} configured",
            hint="complete the default model in Settings → Models",
        )
    profile = config.default_profile()
    assert profile is not None  # serveable() checked it
    return profile, (make or profile_provider)(profile)


def chat_model(
    profile: ModelProfile,
    workspace: "LocalWorkspace | None",
    vision: ModelProfile | None,
    make: ProviderFactory | None = None,
) -> tuple[Provider, Tool | None]:
    """A ``chat_model`` for :class:`ModelRuntime`: ``profile``'s provider,
    and the ``describe_image`` tool it needs on an agent with ``workspace``
    when ``vision`` is the configured vision model."""
    from ..builder import resolve_vision_tool

    try:
        provider = (make or profile_provider)(profile)
    except ValueError as exc:
        raise UserError(
            str(exc), hint="fix the model's name in Settings → Models"
        ) from exc
    return provider, resolve_vision_tool(provider, workspace, vision, make)


# How long a retired provider may wait for its last run to finish before we
# give up and leak it (never close a client under a marathon run).
_RETIRE_TIMEOUT = 600.0
_RETIRE_POLL = 5.0


class ModelRuntime:
    """Applies a :class:`WebConfig`'s models to a running server.

    Bound to the app's ``RouterDeps`` by ``create_app``. ``apply()`` is the
    one write path: validate by building first, persist, then swap.

    What it is given:

    - ``build(config)`` constructs the served agents and the aux model for
      a configuration that can serve. It raises :class:`UserError` or
      ``ValueError`` for one that cannot be built.
    - ``chat_model(profile)`` is what a chat that picked ``profile`` runs
      on: its provider and vision tool. It raises :class:`UserError` for a
      profile no provider can be made of.
    - ``prepare(config)`` sets what a build reads from outside the
      configuration. Called with a configuration about to be built or
      adopted, and again with the current one when it was not adopted after
      all.
    - ``on_applied(previous, config)`` runs once ``config`` is adopted on a
      bound runtime, before the registry is swapped.
    """

    def __init__(
        self,
        loaded: LoadedConfig,
        *,
        build: Callable[[WebConfig], Built],
        chat_model: Callable[[ModelProfile], tuple[Provider, Tool | None]],
        prepare: Callable[[WebConfig], None] | None = None,
        on_applied: Callable[[WebConfig, WebConfig], None] | None = None,
    ) -> None:
        self.loaded = loaded
        self._build = build
        self._chat_model = chat_model
        self._prepare = prepare
        self._on_applied = on_applied
        # Set by create_app when the app runs without its own auth guard —
        # the config write endpoints then insist on a loopback Host header
        # (the DNS-rebinding guard; see api/config.py).
        self.require_local_host = False
        # Names besides this machine's own that pass that check: what
        # ``serve(allowed_hosts=)`` was given.
        self.allowed_hosts: frozenset[str] = frozenset()
        self.deps: RouterDeps | None = None
        self._lock = asyncio.Lock()
        # The file's text as this process last read or wrote it: a different
        # one on disk is a hand edit (see ``catch_up``).
        self._on_disk = _text(loaded.path)
        self._retire_tasks: set[asyncio.Task[None]] = set()
        # What a chat on a model other than the default runs on, by model
        # id: its provider and vision tool, built on first use and kept
        # until the configuration changes.
        self._chat_models: dict[str, tuple[Provider, Tool | None]] = {}

    # ------------------------------------------------------------- state -

    @property
    def config(self) -> WebConfig:
        return self.loaded.config

    @property
    def writable(self) -> bool:
        """Whether Settings can save: a read-only ``config.json`` (say, a
        read-only mount) makes every config write refuse up front."""
        return config_writable(self.loaded.path)

    def bind(self, deps: "RouterDeps") -> None:
        """Attach the mutation surface (called once by ``create_app``)."""
        self.deps = deps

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

    # ------------------------------------------------- a chat's own model -

    def on_model(self, agent: Agent[Any], model_id: str) -> Agent[Any]:
        """``agent`` on the configured model ``model_id`` — a chat's own
        pick; one that is gone is the default. An agent already on that
        model's provider is returned as it is. The default's provider is
        the one the default agent runs on now (as a ``customize`` hook
        left it), so a pick of it changes nothing on that agent, and
        moves an agent built before a Settings change, or put elsewhere by
        the hook, onto it. Raises :class:`UserError` for a model that can't
        be run on (no API key, an unknown vendor prefix)."""
        from ..builder import on_model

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
            built = self._chat_models[profile.id] = self._chat_model(profile)
        # Only the default is left alone when already there: any other pick
        # brings settings of its own (its window, its vision tool).
        if profile.id == config.roles.chat and agent.model is built[0]:
            return agent
        return on_model(agent, built[0], profile, built[1])

    def _served(self) -> tuple[Provider | str, Tool | None] | None:
        """The default agent's model and vision tool; None before one is
        served."""
        from ..vision import DESCRIBE_IMAGE

        deps = self.deps
        name = deps.default_agent if deps is not None else None
        if deps is None or name is None:
            return None
        served = deps.agents[name]
        if served.model is None:
            return None
        vision = next((t for t in served.tools if t.name == DESCRIBE_IMAGE), None)
        return served.model, vision

    # ---------------------------------------------------------- applying -

    def _save(self, config: WebConfig) -> None:
        save_config(config, self.loaded.path)
        self.loaded.exists = True
        self._on_disk = _text(self.loaded.path)

    def _prepared(self, config: WebConfig) -> None:
        if self._prepare is not None:
            self._prepare(config)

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
        agents it replaces only what changed: the aux model, and what
        ``on_applied`` does.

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
                self._prepared(config)
                return
            # Prepared before the build, which reads it; back to the old
            # one if the build or the save fails.
            self._prepared(config)
            try:
                agents, aux_model = self._build(config)
                if persist:
                    self._save(config)
            except BaseException:
                self._prepared(self.config)
                raise
            previous = self.config
            self.loaded.config = config
            deps = self.deps
            if deps is None:  # not bound yet (boot builds its own agents)
                return
            if self._on_applied is not None:
                self._on_applied(previous, config)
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
                old_aux = deps.title_model
                stale_aux = old_aux if old_aux is not aux_model else None
                deps.title_model = aux_model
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
            served.add(id(deps.title_model))
            retired: set[int] = set()
            for agent in old.values():
                if id(agent.model) not in served | retired:
                    retired.add(id(agent.model))
                    self._retire(agent.model)
            # Chats on their own model: built for the configuration that
            # was, so the next run builds anew — unless one is still served
            # (a factory may hand back the same instance for every profile).
            for provider, _vision in self._chat_models.values():
                if id(provider) not in served | retired:
                    retired.add(id(provider))
                    self._retire(provider)
            self._chat_models.clear()
            # The aux provider only ever serves transient title calls, which no supervisor entry holds — the retire grace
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
        deps = self.deps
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
        # Small grace for a run that *just* finished (title tasks capture
        # the model at call start).
        await asyncio.sleep(1.0)
        with suppress(Exception):
            await provider.aclose()  # type: ignore[attr-defined]

    def _provider_in_use(self, provider: object) -> bool:
        deps = self.deps
        if deps is None or deps._supervisor is None:
            return False
        return any(
            getattr(ctrl.agent, "model", None) is provider
            for _sid, ctrl in deps._supervisor
        )
