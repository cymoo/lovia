# Build your own harness

This tutorial builds a small order-support app on lovia's chat page, from an
empty directory to a tested app behind a token. Each step is short and ends
with something you can see. You need Python 3.10+ and a model lovia can reach
(see [Configure a model](quickstart.md#2-configure-a-model)); below, `<model>`
stands for its id, such as `openai:gpt-5.5`.

## 1. Start a project

```bash
pip install "lovia[web]"
lovia web init myapp
cd myapp
```

`lovia web init` writes five files and changes nothing else:

```text
myapp/
├── app.py          # the agent, one tool, and create_app()
├── test_app.py     # an offline test of the agent
└── ui/
    ├── index.html  # template blocks, all commented out
    ├── theme.css   # design tokens, all commented out
    ├── extension.js
    └── lovia.d.ts  # types for extension.js
```

`app.py` defines a tool, `get_order`, gives it to an `Agent`, and serves that
agent with `create_app(agent, ui=ui)`. `ui` points the page at the `ui/`
directory.

## 2. Run it

```bash
LOVIA_MODEL=<model> lovia web --app app:app --reload
```

Open <http://127.0.0.1:8000> and ask "Where is order A-1?". The agent calls
`get_order`: a card for the call shows in the reply, and the answer says the
order arrives Thursday. Leave the server running. `--reload` restarts it
whenever a `.py` file in this directory changes.

## 3. Change the tool

Replace `get_order` in `app.py` with a lookup in a table of orders. The `shop`
field is for step 7.

```python
ORDERS = {
    "A-1": {"shop": "eu", "status": "shipped, arriving Thursday"},
    "B-2": {"shop": "us", "status": "packed, leaving the warehouse today"},
}


@tool
def get_order(order_id: str) -> str:
    """Look up an order's status by its id."""
    order = ORDERS.get(order_id)
    if order is None:
        return f"No order {order_id}."
    return f"Order {order_id}: {order['status']}."
```

Save. The server restarts. Start a new chat and ask about B-2: the answer now
says it is packed. Ask about Z-9: the agent says there is no such order.

## 4. Theme it

`ui/theme.css` lists every design token, commented out. Find
`/* --lv-accent: #2d8a6e; */` under `[data-theme="light"]` and
`/* --lv-accent: #3ecb8f; */` under `[data-theme="dark"]`, and replace them:

```css
[data-theme="light"] {
  --lv-accent: #6d28d9;
  /* … the rest stays as it is … */
}

[data-theme="dark"] {
  --lv-accent: #a78bfa;
  /* … */
}
```

Reload the page; no restart is needed for files in `ui/`. The Send button and
the other accent-colored parts turn purple. The hover and soft tints follow
`--lv-accent` by themselves. Every token is listed in
[Styling](web-customizing.md#styling).

## 5. A tool card

Each call shows as `get_order(…)` with its arguments. For people who don't
read code, give the card a plain line. Add this to the end of
`ui/extension.js`:

```js
lovia.registerToolCard('get_order', {
  summary: (tool) => (tool.status === 'done' ? 'Looked up the order' : 'Looking up the order…'),
});
```

Reload the page and ask about A-1 again. The card reads "Looking up the
order…" while the call runs, then "Looked up the order". Hover it to see the
call it stands for. More in [Tool cards](web-extensions.md#tool-cards).

## 6. A page of your own

A view is a page in the main area, in place of the chat. This one lists the
orders. First give it data: add a route to `app.py`, after `app = create_app(...)`.
`create_app` returns a FastAPI app, so this is a plain FastAPI route.

```python
@app.get("/orders")
def list_orders() -> dict:
    return ORDERS
```

Then register the view at the end of `ui/extension.js`. `nav` puts a link to
it in the sidebar; `list` is one of the page's built-in icons; SVG markup of
your own or an emoji works too.

```js
lovia.registerView('orders', {
  title: 'Orders',
  nav: { icon: 'list' },
  async render(el) {
    const res = await lovia.fetch('/orders');
    if (!res.ok) throw new Error(`Could not load the orders (${res.status})`);
    const list = document.createElement('ul');
    for (const [id, order] of Object.entries(await res.json())) {
      const item = document.createElement('li');
      item.textContent = `${id} (${order.shop}): ${order.status}`;
      list.append(item);
    }
    el.replaceChildren(list);
  },
});
```

Reload. The sidebar has an "Orders" link; it opens a list of the two orders,
and the address bar shows `?view=orders`. Click any chat to go back.
`lovia.fetch` adds the path prefix and the page's sign-in handling, so use it
for your own routes. More in [Views](web-extensions.md#views).

## 7. Pass something per request to tools

The user picks a shop next to the message box, and `get_order` only finds that
shop's orders. Three files change.

`ui/index.html`: add a block after the closing `#}` of the comment. A block
renders your markup at a fixed place; `composer_actions` is beside the attach
button.

```html+jinja
{% block composer_actions %}
<select id="shop" aria-label="Shop">
  <option value="eu">EU shop</option>
  <option value="us">US shop</option>
</select>
{% endblock %}
```

`ui/extension.js`: send the picked shop with every message. The comment tells
the type checker that the element is a `<select>`.

```js
const shop = /** @type {HTMLSelectElement} */ (document.getElementById('shop'));
lovia.provideContext('shop', () => shop.value);
```

`app.py`: turn that context into the run's deps, and read them in the tool.
`run_deps` runs once per run; what it returns is `ctx.deps` in every tool
call of that run. The browser controls the context, so check it. First the
imports at the top:

```python
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from lovia import Agent, RunContext, model_from_env, tool
from lovia.web import ChatUI, RunTrigger, create_app
```

Then replace `get_order` with these three:

```python
@dataclass
class Deps:
    shop: str


def run_deps(trigger: RunTrigger) -> Deps:
    shop = trigger.client_context.get("shop", "eu")
    if shop not in ("eu", "us"):
        raise HTTPException(400, f"unknown shop {shop!r}")
    return Deps(shop=shop)


@tool
def get_order(ctx: RunContext[Deps], order_id: str) -> str:
    """Look up an order's status by its id."""
    order = ORDERS.get(order_id)
    if order is None or order["shop"] != ctx.deps.shop:
        return f"No order {order_id} in the {ctx.deps.shop} shop."
    return f"Order {order_id}: {order['status']}."
```

Last, pass it on: `app = create_app(agent, ui=ui, run_deps=run_deps)`.
Reload, pick "US shop" and ask
about A-1: the agent says there is no such order in the us shop. Pick "EU
shop" and it is found. More in [Run deps](web-server.md#run-deps).

## 8. Put a token in front

On `127.0.0.1` only your machine reaches the app. Before anyone else does,
require a token. `create_app(token=...)` guards lovia's own API routes; the
routes you add are yours to guard, so `require_token` puts the same check on
`/orders`: the token as `Authorization: Bearer`, or in the `lovia_token`
cookie the page sends. Here is `app.py` with everything so far:

```python
# app.py
import os
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, HTTPException

from lovia import Agent, RunContext, model_from_env, tool
from lovia.web import ChatUI, RunTrigger, create_app, require_token

ORDERS = {
    "A-1": {"shop": "eu", "status": "shipped, arriving Thursday"},
    "B-2": {"shop": "us", "status": "packed, leaving the warehouse today"},
}
TOKEN = os.environ.get("MYAPP_TOKEN")  # unset: no token, as before


@dataclass
class Deps:
    shop: str


def run_deps(trigger: RunTrigger) -> Deps:
    shop = trigger.client_context.get("shop", "eu")
    if shop not in ("eu", "us"):
        raise HTTPException(400, f"unknown shop {shop!r}")
    return Deps(shop=shop)


@tool
def get_order(ctx: RunContext[Deps], order_id: str) -> str:
    """Look up an order's status by its id."""
    order = ORDERS.get(order_id)
    if order is None or order["shop"] != ctx.deps.shop:
        return f"No order {order_id} in the {ctx.deps.shop} shop."
    return f"Order {order_id}: {order['status']}."


agent = Agent(
    name="assistant",
    instructions="Look the order up before answering, in one or two sentences.",
    model=model_from_env(),
    tools=[get_order],
)

ui = ChatUI(
    assets=Path(__file__).parent / "ui",
    scripts=["extension.js"],
    styles=["theme.css"],
)
app = create_app(agent, ui=ui, run_deps=run_deps, token=TOKEN)


# The check token= makes, for your own routes.
guarded = [Depends(require_token(TOKEN))] if TOKEN else []


@app.get("/orders", dependencies=guarded)
def list_orders() -> dict:
    return ORDERS
```

Stop the server, make a token, and start it again with the token set:

```bash
python -c "from lovia.web import generate_token; print(generate_token())"
MYAPP_TOKEN=<token> LOVIA_MODEL=<model> lovia web --app app:app --reload
```

Open `http://127.0.0.1:8000/?token=<token>`. The page keeps the token in a
cookie and removes it from the address bar. In a private window, open
<http://127.0.0.1:8000> without it: the page asks for the token, and the
Orders view fails until you give it. Before you serve the app beyond your
machine, read [Authentication and security](web-security.md); for per-user
sign-in, use `auth=` instead of a token.

## 9. Test it

The generated `test_app.py` scripts the model with `ScriptedProvider`, so it
runs offline and costs nothing. Replace it with this version, which covers the
shop and the token too:

```python
# test_app.py
"""The model is scripted, so these run offline: see lovia's testing guide."""

import pytest
from fastapi.testclient import TestClient

from lovia.testing import ScriptedProvider, call, text
from lovia.web import ChatStore, create_app


@pytest.fixture
def app_module(monkeypatch):
    monkeypatch.setenv("LOVIA_MODEL", "unused")  # app.py reads both on import
    monkeypatch.setenv("MYAPP_TOKEN", "test-token")
    import app

    return app


def ask(app_module, model, message, shop="eu"):
    # A fresh app per test, its chats in memory; titles=False keeps the title
    # request from taking a scripted turn.
    app = create_app(
        app_module.agent.clone(model=model),
        store=ChatStore.in_memory(),
        titles=False,
        run_deps=app_module.run_deps,
    )
    with TestClient(app) as client:
        body = {"message": message, "context": {"shop": shop}}
        r = client.post("/api/chat", json=body)
    assert r.status_code == 200, r.text
    return r.json()["output"]


def test_the_agent_looks_the_order_up(app_module):
    model = ScriptedProvider(
        [call("get_order", {"order_id": "A-1"}), text("It arrives Thursday.")]
    )
    assert ask(app_module, model, "Where is order A-1?") == "It arrives Thursday."
    assert "Order A-1: shipped" in model.calls[1][-1].content  # what the tool said


def test_the_shop_picked_on_the_page_reaches_the_tool(app_module):
    model = ScriptedProvider(
        [call("get_order", {"order_id": "A-1"}), text("Not in this shop.")]
    )
    ask(app_module, model, "Where is order A-1?", shop="us")
    assert "No order A-1 in the us shop" in model.calls[1][-1].content


def test_the_token_guards_the_api_and_your_route(app_module):
    client = TestClient(app_module.app)
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/orders").status_code == 401
    client.cookies.set("lovia_token", "test-token")
    assert client.get("/orders").json()["A-1"]["shop"] == "eu"
```

```bash
pytest
```

Three tests pass. `"context"` in the request body is what `provideContext`
sends from the page. How to test streams and stored data is in
[Testing a web app](testing.md#testing-a-web-app).

## Where to go next

- [Web server](web-server.md): every `create_app()` option, scheduling, per-chat directories.
- [Models from Settings](web-server.md#models-from-settings): let the people using the app configure and pick the model in the page, in place of `LOVIA_MODEL`.
- [Customizing the page](web-customizing.md): logo, template blocks, `data-part`, wording and languages.
- [Extending the page](web-extensions.md): events, message actions, commands, and tool results drawn as tables or charts.
- [Authentication and security](web-security.md) and [Deployment](deployment.md): before others use it.
- [HTTP API](http-api.md): the routes the page uses, for a client of your own.
- [Testing](testing.md): scripted models in more depth.
- [Upgrading](upgrading.md): after you upgrade lovia, check it, and run
  `lovia web init-ui ui --types` to refresh `ui/lovia.d.ts`.
