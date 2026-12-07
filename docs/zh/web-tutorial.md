# 搭建你自己的 harness

这篇教程在 lovia 的聊天页面上做一个小小的订单客服应用：从一个空目录开始，到一个有测试、有 token
保护的应用。每一步都很短，做完都能看到结果。你需要 Python 3.10+，以及一个 lovia 能连上的模型
（见[配置模型](quickstart.md#2-配置模型)）；下文的 `<model>` 代表它的 id，比如 `openai:gpt-5.5`。

## 1. 新建项目

```bash
pip install "lovia[web]"
lovia web init myapp
cd myapp
```

`lovia web init` 写出下面这些文件，不改动别的东西：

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

`app.py` 定义了一个工具 `get_order`，交给一个 `Agent`，再用 `create_app(agent, ui=ui)` 托管这个
Agent。`ui` 让页面使用 `ui/` 目录。

## 2. 运行

```bash
LOVIA_MODEL=<model> lovia web --app app:app --reload
```

打开 <http://127.0.0.1:8000>，问一句"Where is order A-1?"。Agent 会调用 `get_order`：回复里出现
这次调用的卡片，回答说订单周四送到。让服务一直开着。有了 `--reload`，这个目录里的 `.py` 文件一改，
服务就会重启。

## 3. 修改工具

把 `app.py` 里的 `get_order` 换成查一张订单表。`shop` 字段第 7 步才用到。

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

保存，服务会重启。新开一个对话问 B-2：回答变成已打包。再问 Z-9：Agent 说没有这个订单。

## 4. 换主题

`ui/theme.css` 列出了所有设计变量，都是注释掉的。在 `[data-theme="light"]` 下找到
`/* --lv-accent: #2d8a6e; */`，在 `[data-theme="dark"]` 下找到 `/* --lv-accent: #3ecb8f; */`，
替换成：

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

刷新页面即可，`ui/` 里的文件改了不用重启。发送按钮等用品牌色的地方都变成紫色。悬停色和浅色底会
自动跟着 `--lv-accent` 变。全部变量见[样式](web-customizing.md#样式)。

## 5. 工具卡片

每次调用都显示成带参数的 `get_order(…)`。给不看代码的人一句白话：把下面这段加到
`ui/extension.js` 末尾：

```js
lovia.registerToolCard('get_order', {
  summary: (tool) => (tool.status === 'done' ? 'Looked up the order' : 'Looking up the order…'),
});
```

刷新页面，再问一次 A-1。调用进行时卡片显示"Looking up the order…"，结束后显示"Looked up the
order"。鼠标悬停可以看到它代表的调用。详见[工具卡片](web-extensions.md#工具卡片)。

## 6. 自己的页面

视图是显示在主区域、替代聊天的一个页面。这个视图列出所有订单。先给它数据：在 `app.py` 的
`app = create_app(...)` 之后加一个路由。`create_app` 返回的是 FastAPI 应用，所以这就是普通的
FastAPI 路由。

```python
@app.get("/orders")
def list_orders() -> dict:
    return ORDERS
```

再在 `ui/extension.js` 末尾注册视图。`nav` 会在侧栏放一个指向它的链接；`list` 是页面的内置图标之一，也可以传你自己的 SVG 标记或 emoji。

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

刷新。侧栏多了一个"Orders"链接，点开是两个订单的列表，地址栏里是 `?view=orders`。点任意对话即可回去。
`lovia.fetch` 会加上路径前缀，并走页面的登录处理，所以请求自己的路由也用它。详见[视图](web-extensions.md#视图)。

## 7. 每次请求给工具传点东西

用户在输入框旁选一个店铺，`get_order` 只查这个店铺的订单。要改三个文件。

`ui/index.html`：在注释结尾的 `#}` 之后加一个 block。block 把你的内容放在页面的固定位置；
`composer_actions` 在附件按钮旁边。

```html+jinja
{% block composer_actions %}
<select id="shop" aria-label="Shop">
  <option value="eu">EU shop</option>
  <option value="us">US shop</option>
</select>
{% endblock %}
```

`ui/extension.js`：每条消息都带上选中的店铺。那行注释告诉类型检查器这个元素是 `<select>`。

```js
const shop = /** @type {HTMLSelectElement} */ (document.getElementById('shop'));
lovia.provideContext('shop', () => shop.value);
```

`app.py`：把这份上下文变成这次运行的 deps，在工具里读取。`run_deps` 每次运行调用一次，它的返回值
就是这次运行里每次工具调用的 `ctx.deps`。上下文由浏览器控制，所以要检查。先改文件开头的 import：

```python
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from lovia import Agent, RunContext, model_from_env, tool
from lovia.web import ChatUI, RunTrigger, create_app
```

再把 `get_order` 换成下面三段：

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

最后把它传进去：`app = create_app(agent, ui=ui, run_deps=run_deps)`。刷新，选"US shop"再问 A-1：
Agent 说 us 店铺里没有这个订单。换成"EU shop"就能查到。详见[运行依赖](web-server.md#运行依赖)。

## 8. 加上 token

在 `127.0.0.1` 上只有你这台机器能访问。让别人访问之前，先要求 token。`create_app(token=...)` 保护
lovia 自己的 API 路由；你加的路由要自己保护，所以 `require_token` 给 `/orders` 做同样的检查。页面把
token 放在 `lovia_token` cookie 里发送。下面是到目前为止完整的 `app.py`：

```python
# app.py
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, HTTPException, Request

from lovia import Agent, RunContext, model_from_env, tool
from lovia.web import ChatUI, RunTrigger, create_app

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


def require_token(request: Request) -> None:
    """The check token= makes, for your own routes."""
    supplied = request.cookies.get("lovia_token", "")
    if TOKEN and not secrets.compare_digest(supplied, TOKEN):
        raise HTTPException(401)


@app.get("/orders", dependencies=[Depends(require_token)])
def list_orders() -> dict:
    return ORDERS
```

停掉服务，生成一个 token，带着它重新启动：

```bash
python -c "from lovia.web import generate_token; print(generate_token())"
MYAPP_TOKEN=<token> LOVIA_MODEL=<model> lovia web --app app:app --reload
```

打开 `http://127.0.0.1:8000/?token=<token>`。页面把 token 存进 cookie，并从地址栏去掉它。在无痕窗口里
不带 token 打开 <http://127.0.0.1:8000>：页面会要求输入 token，在输入之前 Orders 视图也加载不出来。
把应用开放到本机之外之前，请读[认证与安全](web-security.md)；需要按用户登录时，用 `auth=` 代替 token。

## 9. 测试

生成的 `test_app.py` 用 `ScriptedProvider` 扮演模型，所以离线就能跑，也不花钱。把它换成下面这个版本，
店铺和 token 也一起测：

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

三个测试通过。请求体里的 `"context"` 就是页面上 `provideContext` 发出的内容。流式输出和存储数据怎么测，
见[测试 Web 应用](testing.md#测试-web-应用)。

## 接下来

- [Web 服务端](web-server.md)：`create_app()` 的全部选项、定时任务、每个对话的目录。
- [定制页面](web-customizing.md)：logo、模板 block、`data-part`、文案与语言。
- [扩展页面](web-extensions.md)：事件、消息操作、命令，以及画成表格或图表的工具结果。
- [认证与安全](web-security.md)和[生产部署](deployment.md)：交给别人用之前。
- [HTTP API](http-api.md)：页面用到的路由，写自己的客户端时用。
- [测试](testing.md)：更深入地使用脚本化模型。
- [升级指南](upgrading.md)：升级 lovia 后看一下，并运行 `lovia web init-ui ui --types` 更新
  `ui/lovia.d.ts`。
