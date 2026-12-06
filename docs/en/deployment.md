# Deployment

Before deployment, define four boundaries: who may call the Agent, what it may
touch, how much one request may spend, and what survives a crash.

Start from loopback-only networking, a read-only Workspace, explicit budgets,
and no high-risk Tools. Add authentication, approval, isolation, or recovery
at the same time as each capability is opened—not as a final hardening pass.

## Deployment checklist

| Boundary | Production choice |
| --- | --- |
| Authentication | `serve()` never exposes the API anonymously off loopback (a generated or fixed `token`); per-user identity needs `auth=` or an authenticating gateway |
| Network | Keep the default loopback bind unless a protected proxy is in front; name what a proxy forwards under with `--allowed-host` / `serve(allowed_hosts=)` |
| Workspace | Start with `readonly` or disabled; a writable local Workspace is host-level code execution |
| Secrets | Pass only required environment variables; Workspace Shell uses a minimal environment unless `inherit_env=True` |
| Limits | Set `max_turns`, a `RunBudget`, provider timeouts, Tool timeouts, and output caps |
| Risky actions | Require approval for writes, external side effects, scheduling, and privileged calls |
| Persistence | Use a Session for conversations and a Checkpointer for in-flight recovery; back up their stores |
| Observability | Record terminal events, failures, latency, token usage, and approval decisions |
| Concurrency | Keep the bundled Web server at one worker; supervised runs and approvals are process-local |
| TLS and proxies | Configure CA bundles and proxy trust explicitly; do not disable verification in production |

## A conservative starting point

```python
from lovia import Agent, RunBudget
from lovia.workspace import Workspace

agent = Agent(
    name="service-agent",
    model="<model>",
    plugins=[Workspace.local("./data", mode="readonly")],
    default_tool_timeout=30,
    max_tool_output_chars=50_000,
)

budget = RunBudget(max_total_tokens=1_000_000, max_tool_calls=50)
```

Pass the budget and a persistence configuration at the application boundary:

```python
result = await agent.run(
    "Analyze the latest report.",
    max_turns=12,
    budget=budget,
    session=session,
    session_id=user_conversation_id,
    checkpoint=checkpoint,
)
```

The exact limits are workload-specific; what matters is that they are explicit
before traffic arrives.

## Serving safely

!!! danger "A token is one shared credential"

    `create_app()` on its own trusts every request; `serve()` refuses to run
    such an app off loopback and gives a bare Agent a generated token. That
    token is a single shared secret: whoever holds it gets the whole API —
    with a writable Workspace, code execution as the server user. For
    per-user identity use `auth=` (see
    [Authentication and security](web-security.md#authentication)) or an authenticating reverse
    proxy, and add rate limits.

The bundled server is designed for one process. SQLite data is durable, but
live Runs, approvals, SSE subscribers, and scheduling coordination are held in
that process. Use `workers=1`; scale by running isolated application instances
with deliberate routing and storage ownership.

A reverse proxy needs room for request bodies: attachments (up to
`LOVIA_MAX_UPLOAD_MB`) and voice-input takes (up to 10 MiB) both exceed
nginx's 1 MB default, so raise `client_max_body_size` to match.

## Failure and recovery

- Retry transient Provider failures inside a Run with `RetryPolicy`.
- Use Checkpoints when a worker may restart mid-Run.
- Use Sessions for completed conversation history; do not reuse a completed
  `run_id` for the next user message.
- Treat Tool side effects as at-least-once under crash recovery unless the Tool
  implements idempotency with `ctx.run_id` and its arguments.
- Back up SQLite or custom stores and test restoration before relying on them.

## See also

- [Provider retries](retries.md), [Budgets](budgets.md), and [Cancellation](cancellation.md)
- [Sessions & checkpoints](sessions-and-checkpoints.md) — durability and idempotency
- [Workspace](workspace.md) — ACLs and the Shell security boundary
- [Web server](web-server.md) — server lifecycle and configuration
- [Authentication and security](web-security.md) — tokens, `auth=`, the security checklist, and a CSP
- [Observability](observability.md) — Hooks, tracing, logging, and usage
