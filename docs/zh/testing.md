# 测试

`ScriptedProvider` 按顺序回放预先写好的模型轮次，让真实 Tool 和 RunLoop 可以离线测试。

```python
from lovia import Agent, tool
from lovia.testing import ScriptedProvider, call, text


@tool
def add(a: int, b: int) -> int:
    """把两个数相加。"""
    return a + b


def make_agent() -> Agent:
    return Agent(
        name="calc",
        model=ScriptedProvider([
            call("add", {"a": 2, "b": 3}, call_id="c1"),   # 第 1 轮：请求工具
            text("答案是 5。"),                              # 第 2 轮：最终答案
        ]),
        tools=[add],
    )


async def test_calc_uses_the_tool():
    result = await make_agent().run("2 + 3 等于多少？")
    assert result.output == "答案是 5。"
    assert result.turns == 2
```

脚本描述模型一侧的对话：每个条目按顺序响应一次模型调用。只有大模型被脚本替代，实际 Tool
仍会执行。因此测试覆盖的仍是**真实运行循环**，包括 Schema 校验、并发、审批、结构化输出解析
和 Session 持久化。

## 构建脚本

| Helper | 产出 |
| --- | --- |
| `text("Done.")` | 纯文本轮次（按字符流式输出） |
| `text("Done.", reasoning="hmm...")` | 带 reasoning delta 的文本，用来测试 `ReasoningDelta` 消费者 |
| `call("search", {"q": "tides"})` | 请求一个工具调用的 turn（`call_id` 默认是 `call_<name>`） |
| `batch(("a", {...}), ("b", {...}))` | 同一轮请求多个调用，用来测试[并发执行](tools.md#并发执行与屏障) |
| 一个异常，如 `ProviderError("Overloaded", retryable=True)` | 以它失败的一次调用，用来测试[重试](retries.md)、溢出（`ContextOverflowError`），或模型不可用时应用的表现 |

脚本耗尽会抛 `AssertionError("ScriptedProvider ran out of canned responses")`，轮次数不对会明确失败，
而不是卡住。`provider.extend([...])` 把轮次加到脚本末尾：已经在跑的测试（一个服务、一段长对话）接下来就用它们回答。

## 断言 Agent 收到了哪些内容

provider 会记录它收到的每个 prompt：

```python
provider = ScriptedProvider([text("ok")])
agent = Agent(name="bot", model=provider, instructions="回答要简短。")
await agent.run("hello")

first_prompt = provider.calls[0]              # 第 1 轮的输入，list[Message]
assert first_prompt[0].role == "system"
assert "回答要简短。" in first_prompt[0].content
```

`provider.calls[i]` 是第 *i* 轮输入的 chat 格式视图。它非常适合测试
[动态指令](agents.md#编写指令)、[视图注入器](plugins.md#视图注入器为每轮添加临时内容)，以及
[compaction](context.md) 行为，比如“被清理的结果确实已经离开 view 了吗？”。
`provider.entries[i]` 是同一份输入、未经折叠的样子：provider 收到的[模型视图](concepts.md#运行记录与模型视图)里那个
`TranscriptEntry` 列表，每条输入的 `origin`、内容片段和工具结果都原样保留。

## 按测试目标选择方法

- **Tool 的业务逻辑**：将实现保留为独立函数，用普通 pytest 测试；Tool Schema 和运行接线使用
  `ScriptedProvider`。
- **循环行为**（路由、工具选择、修复、护栏）：用上面的 `ScriptedProvider`。
  [agent-as-tool](multi-agent.md) 子运行从自己的 agent provider 消费脚本；
  请给每个 agent 自己的 script。
- **事件消费者 / UI**：脚本化一次运行并迭代 `Runner.stream(...)`；delta 按字符流出，消费者会看到实际的碎片化输出。
- **`lovia web` 扩展**：`lovia.web.testing.serve_extension()` 从扩展的项目目录起一个真实服务，用你的脚本回答；见[测试扩展](web-writing-extensions.md#测试扩展)。
- **行为质量**（“答得好吗？”）：脚本化回复测不出来。对真实模型多次采样，再用普通的
  断言或另一个 Agent 当评审给 `RunResult` 打分。
- **在线冒烟测试**：加标记，默认跳过，按需运行。本仓库使用 `pytest -m live_provider`，
  并由 `LOVIA_LIVE_TESTS=1` 控制。

## 测试 Web 应用

[`lovia web`](web-server.md) 应用也这样测：`ScriptedProvider` 扮演模型，FastAPI 的
`TestClient` 调用 HTTP API。下面的工具把结果画成表格，并把全部行存进聊天
（[`put_ui_data`](web-extensions.md#大块数据)）：

```python
import json

from fastapi.testclient import TestClient

from lovia import Agent, Runner, tool
from lovia.testing import ScriptedProvider, call, text
from lovia.transcript import ToolResultEntry
from lovia.web import ChatStore, create_app, keep_ui_data, put_ui_data, ui_result

ROWS = [["A-1", 40], ["B-2", 25], ["C-3", 10]]


@tool
async def top_products(n: int = 3) -> str:
    """Best sellers, shown to the user as a table."""
    ref = await put_ui_data({"columns": ["sku", "units"], "rows": ROWS})
    preview = {"columns": ["sku", "units"], "rows": ROWS[:n], "row_count": len(ROWS)}
    return ui_result("table", preview, data=ref)


def client_for(*turns) -> TestClient:
    """A client of an app whose model plays ``turns``: one app, one client."""
    agent = Agent(
        name="shop", model=ScriptedProvider(list(turns)), tools=[top_products]
    )
    return TestClient(create_app(agent, store=ChatStore.in_memory(), titles=False))
```

`POST /api/chat` 运行一轮，结束后返回：

```python
def test_a_turn_answers():
    with client_for(call("top_products", {"n": 1}), text("A-1 sells best.")) as client:
        r = client.post("/api/chat", json={"message": "Best sellers?"})
        assert r.status_code == 200, r.text
        assert r.json()["output"] == "A-1 sells best."
```

页面用的是 `POST /api/chat/stream`。`TestClient` 在运行结束后一次性返回整个流，
按[帧](http-api.md#聊天-sse-流)读成列表即可：

```python
def sse(body: str) -> list[tuple[str, dict]]:
    """``[(event, data)]`` of a whole ``text/event-stream`` body."""
    frames = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if ": " in line
        )
        if "event" in fields:
            frames.append((fields["event"], json.loads(fields.get("data", "null"))))
    return frames


def test_the_stream_carries_the_table():
    with client_for(call("top_products", {"n": 1}), text("Here.")) as client:
        r = client.post("/api/chat/stream", json={"message": "Best sellers?"})
        frames = sse(r.text)
        assert frames[-1][0] == "run_completed"
        sid = frames[0][1]["session_id"]
        [result] = [data for event, data in frames if event == "tool_call_completed"]
        envelope = json.loads(result["output"])["lovia_ui"]
        assert envelope["props"]["row_count"] == 3  # what the model read
        stored = client.get(f"/api/sessions/{sid}/ui-data/{envelope['data']}")
        assert stored.json()["rows"] == ROWS  # what the page draws
```

不经 HTTP 测工具时，把 agent 放在 `keep_ui_data(store, session_id)` 里运行。在
`lovia web` 之外，`put_ui_data` 什么也不存，返回 `None`；在这个 `with` 块里，它会像服务器
那样把数据存进这个聊天：

```python
async def test_the_tool_keeps_every_row():
    store = ChatStore.in_memory()
    await store.upsert("chat-1")
    agent = Agent(
        name="shop",
        model=ScriptedProvider([call("top_products", {"n": 1}), text("Done.")]),
        tools=[top_products],
    )
    with keep_ui_data(store, "chat-1"):
        result = await Runner.run(agent, "Best sellers?")
    [entry] = [e for e in result.entries if isinstance(e, ToolResultEntry)]
    ref = json.loads(entry.output)["lovia_ui"]["data"]
    assert json.loads(await store.get_ui_data("chat-1", ref))["rows"] == ROWS
```

这些示例就是本仓库的 `tests/web/test_testing_doc.py`，会随测试一起运行。

- **传 `titles=False`。** 新聊天的标题要多调用一次模型，会占用 script 里的一轮。
- **用 `with` 打开客户端。** 这样才会运行应用的 lifespan：启动调度器，结束时停掉进行中的
  运行，并让所有请求共用一个事件循环。不用 `with` 时，每个请求各有自己的事件循环，比请求
  活得久的工作（比如后台子 agent 任务）会随请求一起结束。
- **一个应用，一个客户端。** 应用的状态属于第一个打开它的客户端的事件循环。同时再开一个
  客户端，它跑在另一个循环上，应用的后台任务会报 "bound to a different event loop"。客户端
  关闭后，应用就已停止，之后的请求得到 503 `shutting_down`。每个测试新建一个应用。
- **测试定时任务？** 传 `scheduler_poll=0.05`。调度器默认每秒检查一次到期任务。
- **默认 Host 可以用。** `TestClient` 发送 `Host: testserver`，`create_app` 建的应用会正常
  响应：回环 Host 检查要等 `serve()` 运行应用时才开始。没有 token 时，`default_app` 的设置
  写入会自己检查 Host，这时用 `TestClient(app, base_url="http://localhost")`。

## 使用建议

- **`ScriptedProvider` 是一次性的。** 它会从共享队列 pop，不可重复，也不并发安全。每次运行都应创建新的
  provider（和 agent）。
- **`supports_json_schema` 为 `False`**，因此[结构化输出](structured-output.md)通过提示词实现：
  scripted 最终 turn 必须是 JSON 文档本身（`text('{"title": "..."}')`），schema instructions 会落在
  `provider.calls[0][0]`，你可以对它断言。
- **异步测试需要异步 runner。** 本仓库使用 `pytest-asyncio`；没有运行中事件循环的普通测试里，
  `Runner.run_sync` 也可以用。

## 延伸阅读

- [Provider](providers.md#自定义-provider)：`ScriptedProvider` 也是一个可参考的 `Provider` 实现
- 示例：[`10_custom_provider.py`](../../examples/10_custom_provider.py)（离线），以及本仓库的 `tests/` 目录
