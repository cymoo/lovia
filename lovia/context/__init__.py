"""Context-window management for long-running agent conversations.

Compaction is a per-call view transform: a
:class:`~lovia.context.policy.ContextPolicy` shapes only what is sent to the
provider for one model call and never mutates the transcript or the Session.
The default :class:`Compaction` is *sticky*:
its decisions (cleared and offloaded tool results, the running summary)
are recorded in per-run scratch state and replayed verbatim on later calls,
so the rendered prompt prefix stays byte-stable across turns — prompt-cache
friendly — while the stored history remains the untouched source of truth.

Layers, bottom up:

* :mod:`~lovia.context.tokens` — token estimation and window watermarks.
* :mod:`~lovia.context.state` — the sticky decision record.
* :mod:`~lovia.context.render` — pure transcript+state → view rendering.
* :mod:`~lovia.context.stages` — composable strategies (offload, clear,
  summarize) that record decisions cheap-first.
* :mod:`~lovia.context.compaction` — the default policy orchestrating stages
  under trigger/target hysteresis.

What this package exports is the covered surface. The policy and summarizer
protocols, the stage API and the state types are importable from the
submodules above and may change in any release.
"""

from .compaction import Compaction
from .policy import NoopContextPolicy
from .store import FileResultStore, ResultStore
from .summarizer import LLMSummarizer

__all__ = [
    "Compaction",
    "FileResultStore",
    "LLMSummarizer",
    "NoopContextPolicy",
    "ResultStore",
]
