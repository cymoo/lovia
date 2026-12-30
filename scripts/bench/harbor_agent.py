"""lovia, a control (mini-swe-agent), OpenCode and Pi as Harbor agents for
Terminal-Bench.

Build the offline bundles first (``scripts/bench/make_bundle.sh``): each is
uploaded into the task's container, so a run installs nothing over the network
and never touches the Python the task came with. Every agent then starts from
the same container; Harbor's own installer would also give mini-swe-agent git
and a compiler.

From the repository root, with OPENAI_API_KEY and OPENAI_BASE_URL set::

    PYTHONPATH=. harbor run -p <tasks> -i <task> -m openai/<model> \\
        -a scripts.bench.harbor_agent:LoviaAgent

``LoviaAgent`` runs a plain ``Agent`` with a workspace and a one-line prompt.
Set in the environment, these change it:

- ``LOVIA_BENCH_WEB=1``: ``lovia web``'s own assistant instead.
- ``LOVIA_BENCH_INSTRUCTIONS``: another prompt; ``{cwd}`` in it becomes the
  task's directory.
- ``LOVIA_BENCH_NO_TODO=1``: the plain agent without its todo list.

The control is ``OfflineMiniSweAgent``. For a model litellm does not know it
also needs ``--ak 'config={"model":{"context_window":1000000}}'``, or it exits
before its first call.

``OfflineOpenCode`` and ``OfflinePi`` know their providers by name: for
DeepSeek, pass ``-m deepseek/<model>`` with DEEPSEEK_API_KEY set and both
OPENAI_* variables unset, or a base URL left there redirects them.
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.agents.installed.mini_swe_agent import MiniSweAgent
from harbor.agents.installed.opencode import OpenCode
from harbor.agents.installed.pi import Pi
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

BUILD = Path(__file__).resolve().parent / "build"
REMOTE = "/opt/lovia-bench"
MINI_REMOTE = "/opt/mini-swe-agent"


async def unpack(
    agent: BaseInstalledAgent, environment: BaseEnvironment, name: str, remote: str
) -> None:
    bundle = BUILD / f"{name}-bundle.tar.gz"
    if not bundle.is_file():
        raise RuntimeError(f"no {bundle}: run scripts/bench/make_bundle.sh {name}")
    await environment.upload_file(bundle, f"/tmp/{bundle.name}")
    await agent.exec_as_root(
        environment,
        command=(
            f"mkdir -p {remote} && tar -xzf /tmp/{bundle.name} -C {remote}"
            f" && rm /tmp/{bundle.name}"
        ),
    )


class LoviaAgent(BaseInstalledAgent):
    @staticmethod
    def name() -> str:
        return "lovia"

    def get_version_command(self) -> str:
        return f"cat {REMOTE}/VERSION"

    async def install(self, environment: BaseEnvironment) -> None:
        await unpack(self, environment, "lovia", REMOTE)

    @with_prompt_template
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        # ``-m openai/<id>``: any OpenAI-compatible endpoint, by OPENAI_BASE_URL.
        provider, _, model = (self.model_name or "").partition("/")
        if provider != "openai" or not model:
            raise ValueError(f"pass -m openai/<model>, not {self.model_name!r}")
        env = {"LOVIA_MODEL": f"openai:{model}"}
        for key in (
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "LOVIA_BENCH_INSTRUCTIONS",
            "LOVIA_BENCH_NO_TODO",
            "LOVIA_BENCH_WEB",
        ):
            if value := self._extra_env.get(key) or os.environ.get(key):
                env[key] = value
        await self.exec_as_agent(
            environment,
            command=(
                f"{REMOTE}/python/bin/python3 {REMOTE}/run_lovia.py "
                f"{shlex.quote(instruction)} </dev/null 2>&1 | tee /logs/agent/lovia.txt"
            ),
            env=env,
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / "usage.json"
        if not path.exists():
            return
        usage = json.loads(path.read_text())
        context.n_input_tokens = usage["input_tokens"]
        context.n_cache_tokens = usage["cache_read_tokens"]
        context.n_output_tokens = usage["output_tokens"]
        context.metadata = usage


async def unpack_cli(
    agent: BaseInstalledAgent, environment: BaseEnvironment, name: str
) -> None:
    """Install a command that Harbor finds by sourcing nvm."""
    remote = f"/opt/{name}"
    await unpack(agent, environment, name, remote)
    await agent.exec_as_agent(
        environment,
        command=(
            f'mkdir -p "$HOME/.nvm" && echo \'export PATH="{remote}/bin:$PATH"\''
            f' > "$HOME/.nvm/nvm.sh" && . "$HOME/.nvm/nvm.sh" && {name} --version'
        ),
    )


class OfflineOpenCode(OpenCode):
    """Harbor's OpenCode, installed from the bundle; it runs unchanged."""

    async def install(self, environment: BaseEnvironment) -> None:
        await unpack_cli(self, environment, "opencode")


class OfflinePi(Pi):
    """Harbor's Pi, installed from the bundle; it runs unchanged."""

    async def install(self, environment: BaseEnvironment) -> None:
        await unpack_cli(self, environment, "pi")


class OfflineMiniSweAgent(MiniSweAgent):
    """Harbor's mini-swe-agent, installed from the bundle; it runs unchanged."""

    def get_version_command(self) -> str:
        return f"cat {MINI_REMOTE}/VERSION"

    async def install(self, environment: BaseEnvironment) -> None:
        await unpack(self, environment, "mini", MINI_REMOTE)
        # Harbor starts it by name, with ~/.local/bin on PATH.
        script = (
            f'#!/bin/sh\nexec {MINI_REMOTE}/python/bin/python3 -c "import sys; '
            'from minisweagent.run.mini import app; sys.exit(app())" "$@"\n'
        )
        await self.exec_as_agent(
            environment,
            command=(
                'mkdir -p "$HOME/.local/bin" && '
                f'printf %s {shlex.quote(script)} > "$HOME/.local/bin/mini-swe-agent"'
                ' && chmod +x "$HOME/.local/bin/mini-swe-agent"'
                ' && "$HOME/.local/bin/mini-swe-agent" --help >/dev/null'
            ),
        )
