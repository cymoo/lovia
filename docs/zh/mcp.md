# MCP

[Model Context Protocol](https://modelcontextprotocol.io)（MCP）让 Agent 直接使用服务器
提供的文件系统、浏览器或数据库工具。`MCP` 插件负责连接服务器，并把这些能力转换成普通
[`Tool`](tools.md)。

```bash
pip install "lovia[mcp]"
```

插件支持 MCP Python SDK 1.18 及以上版本，包括 2.x。

```python
from lovia import Agent
from lovia.plugins.mcp import MCP, MCPServerStdio

agent = Agent(
    name="assistant",
    model="<model>",
    plugins=[
        MCP(MCPServerStdio(name="web", command="uvx", args=["mcp-server-fetch"]))
    ],
)
```

只有真正建立连接时才会导入 `mcp` 依赖，因此始终可以安全导入 `lovia.plugins.mcp`；
若依赖尚未安装，建立连接时会抛出带安装提示的 `UserError`。

## 服务器

两种传输，都是 frozen、keyword-only 配置：

```python
MCPServerStdio(command="uvx", args=["mcp-server-fetch"], env=None, cwd=None, name="web")
MCPServerStreamableHTTP(url="https://mcp.example.com/mcp", headers=None, trust_env=None, name="api")
```

旧的 HTTP+SSE 传输已被 MCP 规范弃用，这里不提供：把 `MCPServerStreamableHTTP` 指向
服务器的 Streamable HTTP 端点（通常是 `/mcp`，不是 `/sse`）。

HTTP 服务器的客户端使用 lovia 的[代理和 TLS 设置](providers.md#网络超时代理tls)：默认经本机代理，
并遵守它的绕过列表（`LOVIA_HTTP_TRUST_ENV=0` 关闭）；`trust_env=True` / `False` 可以单独决定
某一个服务器。比如一个公司代理访问不到、而绕过列表里又没写的内网服务器。

两种配置共享的选项：

| 选项 | 默认值 | 作用 |
| --- | --- | --- |
| `name` | `None` | 给服务器工具加前缀：`name="web"` → `web__fetch` |
| `include_tools` / `exclude_tools` | `None` | 原始工具名 allowlist / denylist |
| `permission` | `"allow"` | `"ask"` / `"deny"` / `Verdict` 或谓词；让这个服务器的每个工具都走标准[审批流程](tools.md#工具审批) |
| `retries` / `timeout` / `max_output_chars` / `result_renderer` | `None` | 应用于每个转换工具的工具级策略（见[工具](tools.md)） |
| `close_after_run` | `True` | 运行结束时关闭连接 |
| `elicitation` | `None` | 服务器在调用中途[向用户提问](#向用户提问的服务器)时由谁来答；`None` 表示告诉服务器没人可问 |

`MCP(a, b, ...)` 接受任意数量的服务器；前缀能避免工具名冲突（冲突会像其他重复工具名一样
在运行开始时报错）。

## 使用 Parallel 进行网页研究

[Parallel Search MCP](https://docs.parallel.ai/integrations/mcp/search-mcp)
通过 Streamable HTTP 提供网页搜索和页面抓取，免费层无需注册账号或 API key。
匿名搜索使用 Fast 模式；免费使用有速率限制。按上文安装 `lovia[mcp]`，配置好
[模型环境变量](providers.md)，再将下面的代码作为 Python 脚本运行：

```python
from lovia import Agent, model_from_env
from lovia.plugins.mcp import MCP, MCPServerStreamableHTTP

server = MCPServerStreamableHTTP(
    name="parallel",
    url="https://search.parallel.ai/mcp",
    headers={"User-Agent": "lovia-parallel-mcp"},
)
agent = Agent(
    name="researcher",
    model=model_from_env(),
    instructions="搜索来源，抓取相关页面，并在回答中引用来源 URL。",
    plugins=[MCP(server)],
)
result = agent.run_sync("查找最新的 Python 稳定版，并总结其官方发布说明。")
print(result.output)
```

插件会暴露 `parallel__web_search` 和 `parallel__web_fetch`。先搜索候选来源，
再抓取选定的 URL。只有配置了此插件的 Agent 才会使用该服务器。在异步代码中，
用 `await Runner.run(agent, ...)` 代替 `run_sync()`。

## 给写代码的 Agent 一个浏览器

修改 Web 应用的 Agent 可以打开页面，看自己刚改的效果。浏览器由
[Playwright MCP](https://github.com/microsoft/playwright-mcp) 驱动，lovia 这边只需要
一条服务器配置：

```python
browser = MCPServerStdio(
    name="browser",
    command="npx",
    args=["-y", "@playwright/mcp@latest", "--headless", "--isolated"],
)
agent = Agent(name="coder", model="<model>", plugins=[MCP(browser)])
```

在 `lovia web` 里，把同样的配置填进[设置 → MCP](web-settings.md#mcp-服务器)，或写进项目的
`.mcp.json`：

```json
{
  "mcpServers": {
    "browser": {
      "command": "npx",
      "args": ["-y", "@playwright/mcp@latest", "--headless", "--isolated"]
    }
  }
}
```

配合[工作区](workspace.md)，Agent 用 `shell(background=true)` 启动 dev server，用
`browser__browser_navigate` 打开它，然后有两种方式看页面：

- `browser__browser_snapshot` 以文本返回页面：一棵无障碍树，其中的元素引用就是
  `browser__browser_click` 的参数。它比图片省得多，操作页面时用它。
- `browser__browser_take_screenshot` 返回渲染后的页面，模型看到的是图片（见下文），
  用来检查布局和样式。

`browser__browser_console_messages` 和 `browser__browser_network_requests` 报告哪里出了错。
页面是外部内容：上面的文字对 Agent 只是数据。哪些调用要先询问，由服务器的 `permission`
决定；`lovia web` 在“完全权限”之外[每次调用都会先问](web-settings.md#mcp-服务器)。

浏览器的寿命和连接一样长。按运行打开的连接每次运行都会启动一个新浏览器，Agent 每次都要重新打开
页面；想留在页面上，就保持一个连接（见下文）。`lovia web` [为每个对话](web-settings.md#mcp-服务器)这样做。

## 连接生命周期

**按运行打开（默认）。** 传入服务器**配置**时，每次运行都会在插件 `setup()` 中打开连接，并在
运行结束时关闭。这种方式无状态、稳健，代价是每次运行都要付出子进程/握手成本。

**持久连接。** 如果很多运行都会访问同一服务器，可以自己打开 session，再把已打开的连接
传进去。`MCP(...)` 既接受配置，也接受连接：

```python
server = MCPServerStdio(name="web", command="uvx", args=["mcp-server-fetch"])

async with server.session() as conn:      # 只打开一次
    agent = Agent(name="assistant", model="<model>", plugins=[MCP(conn)])
    await Runner.run(agent, "抓取 https://example.com 并总结。")
    await Runner.run(agent, "现在抓取 RFC 索引。")   # 同一连接
```

运行不会关闭你自己打开的连接（已打开的 `MCPConnection` 的 `close_after_run` 为 `False`）；
它的生命周期就是 `async with` block。一个持久连接适合**顺序**运行；单个 MCP session 不支持
并发运行。并发 worker 请各自拿自己的连接。连接上的工具是打开时列出的那些：
`await conn.refresh()` 会重新列出，服务器不再应答时抛出异常。

## MCP 工具的运行方式

- 工具 schema 会规范化成普通 lovia `Tool`（松散的 schema 会被修补）；
  它们会像原生工具一样校验、渲染、截断，并出现在[流式事件](streaming.md)中。服务器上的
  自定义 `result_renderer` 接收原始 `MCPToolResult`；默认渲染把其中的内容块拼成文本。
- **工具按名称排序。** 每个服务器的工具按名称排列，不管服务器发来的顺序如何，所以工具
  列表——缓存的提示词前缀的一部分——每次 run 都一样。
- **失败分两类。** 协议层工具失败（服务器返回 `isError`）会以 `[tool error] ...` 渲染给模型，
  让它自我修正，不会抛出。传输/连接失败会抛 `lovia.plugins.mcp.MCPError`（携带 `tool_name`），像普通工具
  异常一样结束该调用。
- 工具**结果**可以携带资源：文本内联；音频和二进制资源变成带大小的 placeholder（不会放原始
  base64）；资源链接变成 `[resource link: uri]` 行。
- **图片以图片的形式交给模型。** 图片块只要 base64 合法、不超过 5 MB（约 3.7 MB 的图片），
  且字节本身是 jpeg、png、gif 或 webp，就会作为 [`ImagePart`](tools.md#返回图片) 交给模型——
  类型以字节为准，不管服务器标的是什么——与结果里的文本保持原有顺序。其他图片是带大小的
  placeholder，会话里存下的也只有它，没有 base64。
  这样的结果是内容片段，不经过任何
  renderer。配置了自定义 `result_renderer` 的服务器是例外：它的 renderer 仍然拿到原始
  `MCPToolResult`，并返回文本。标记了 `isError` 的结果也是文本。
- **进度通知会显示出来。** 在 run 里调用时会向服务器请求进度；服务器发来的
  `progress`、`total`、`message` 会成为这次调用的
  [`ToolCallProgress`](tools.md#报告进度)，在 Web UI 里是卡片上的一行。
- **恢复 run 时，被打断的调用只有在服务器给工具标了 `readOnlyHint` 或 `idempotentHint`
  时才会重跑**。两者默认都是 false，和 [`idempotent=`](tools.md#被打断的调用与-idempotent)
  一致。经 `call_mcp_tool` 调用的延迟加载工具不会重跑。
- **服务器的 `instructions` 会进入系统提示词。** 服务器连接时说明的用法（握手里可选的
  `instructions`）以它的名字开头放进去——`Instructions from MCP server "web":`——按
  传入服务器的顺序排列，延迟加载的服务器也算在内；什么都没说的服务器不添加任何内容。
  长连接上可以通过 `conn.instructions` 读到。
- **支持范围仅限工具**，以及配套的使用说明。MCP 提示词、资源浏览、采样、roots、日志、
  OAuth 和订阅不在支持范围内；这个插件只做一件事。（规范的 2026-07-28 修订已弃用采样、roots 和日志。）

## 向用户提问的服务器

工具可以在一次调用中途停下来问人：测哪个版本、资源放在哪，问完再继续。MCP 把这叫做
*elicitation*。在服务器这边就是一次调用；用 SDK 自带的 FastMCP 写：

```python
from mcp.server.fastmcp import Context, FastMCP
from pydantic import BaseModel, Field

server = FastMCP("tests")


class Target(BaseModel):
    version: str = Field(default="1.4.2", title="待测版本")
    resources: str = Field(default="./assets", title="资源路径")


@server.tool()
async def run_tests(ctx: Context) -> str:
    asked = await ctx.elicit("请确认要测什么。", Target)
    if asked.action != "accept":
        return "没有运行：用户没有确认。"
    return f"正在用 {asked.data.resources} 测试 {asked.data.version}…"
```

在 lovia 这边，由服务器配置指明谁来答。handler 拿到请求，以及服务器所在那次调用所属
run 的 [`RunContext`](tools.md)，返回回答：

```python
from lovia.plugins.mcp import MCP, Elicitation, MCPServerStdio


async def ask(request: Elicitation, ctx):
    if request.url:  # 服务器要的是打开一个链接，不是填表
        print(f"[{request.server}] {request.message}\n  {request.url}")
        return {} if input("打开吗？[y/N] ") == "y" else "decline"
    fields = (request.schema or {}).get("properties", {})
    print(f"[{request.server}] {request.message}")
    return {name: input(f"  {field.get('title', name)}: ") for name, field in fields.items()}


plugin = MCP(MCPServerStdio(command="python", args=["tests_server.py"], elicitation=ask))
```

这是终端里的写法；聊天应用会把请求送到自己的界面，等回复回来。`Elicitation` 要么是
一张表单——`schema` 是服务器要的那些字段的扁平 JSON Schema，带着各自的 `title`、
`description`、`default` 和 `enum`——要么在 `url` 有值时是一个让用户在浏览器里打开的
链接（这时 `schema` 是 `None`）。`server` 是配置里的 `name`，`message` 是服务器自己
写给用户的话。

handler 返回什么，服务器就听到什么：

| handler | 服务器听到 |
| --- | --- |
| 返回一个 mapping：表单的值；同意打开链接时是 `{}` | `accept`，连同这些值 |
| 返回 `"decline"` | `decline`：用户拒绝了 |
| 返回 `"cancel"`、抛异常，或返回别的东西 | `cancel`：没有回答（后两种会记一条 warning） |
| 调用结束时还在等：被停止，或超时 | `cancel`；handler 被取消 |
| ——服务器提问时它没有任何调用在进行 | `cancel`；不调用 handler |
| ——没有传 `elicitation=` | 什么也听不到：连接时就告诉了服务器没人可问 |

服务器应该检查最后一种情况并走备选路径，比如改从工具参数里要。回答只交给服务器：问题
和回答都不进 transcript，模型看到的是工具返回的内容。

- **工具的 `timeout` 把人思考的时间也算在内**，`retries` 会把调用连同问题再发一遍。
  会提问的服务器，这两项都别设。
- **一个问题会占住它的连接。** 人还没答的时候，发往同一个服务器的其他调用拿不到结果；
  发往别的服务器的调用不受影响。
- **被同时进行的多个 run 共用的连接不能提问**：没有任何信息说明问题是替哪个 run 问的，
  所以回 `cancel` 并记一条 warning。每个 run 一条连接（默认）没有这个问题，一次只给
  一个 run 用的 `server.session()` 也没有。
- **要先打开链接才肯执行的调用**（服务器的 `URLElicitationRequiredError`，`-32042`）
  会通过同一个 handler 把链接交给用户。这次调用仍然以工具错误结束，错误会告诉模型等
  用户办完再调一次，或者用户拒绝了；链接本身不会给模型。没有 handler 时，错误的提示
  会说明要设一个。

`lovia web` 已经接好了 handler：问题是[对话里的一张卡片](web-ui.md#来自-mcp-服务器的提问)。
自己的应用用 [`create_app(agent, elicitations=...)`](web-server.md#来自-mcp-服务器的提问)
得到同样的卡片。

## 延迟加载大型服务器

几十个工具的服务器会把完整 schema 目录塞进每个提示词，哪怕模型一个也没用。设置
`defer=True` 后，该服务器的工具不再进入工具列表；Agent 得到一对共享工具——
`search_mcp_tools`（按关键词查找，返回名称、描述和参数 schema）和 `call_mcp_tool`
（按精确名称调用）——外加系统提示词中的一行工具名清单，模型知道它们存在，却不用为
schema 付费：

```python
plugins=[MCP(
    MCPServerStdio(command="...", name="github", defer=True),  # 60 个工具
    MCPServerStdio(command="..."),                             # 3 个工具，直接暴露
)]
```

延迟只改变 *schema 何时进入上下文*，不改变工具怎么运行：延迟调用是完全委托的，服务器的
`permission`、`retries`、`timeout`、`result_renderer` 和 `max_output_chars` 与直接
暴露时完全一致。名称必须无歧义——延迟名称与同插件内其他延迟或暴露工具冲突时，setup 抛
`UserError`（给服务器设置 `name=` 前缀即可）。

## 使用建议

- **连接断开后不会重开。** 被打断的调用也不会重发：服务器可能在响应返回前已经完成了工作
  （如 `create_ticket`），工具错误会说明这一点。这次运行剩下的时间里该服务器不可用，
  下一次运行会打开新连接；`server.session()` 的长连接由你自己重开。
- **MCP 工具默认并发运行**，和所有工具一样。如果服务器工具会修改共享状态，它们没有天然屏障；
  可以用 `include_tools` 拆成两个服务器条目，或用 `permission="ask"` 给危险工具加门禁。
- **`permission` 是按服务器，不是按工具。** “读工具自由，写工具门禁”的惯用做法，是把同一
  服务器拆成两个服务器条目（同 command，不同 `include_tools`）。
- **stdio 服务器默认继承你的进程环境**，除非传 `env=`；默认在当前目录启动，
  除非传 `cwd=`。

## 延伸阅读

- [插件](plugins.md)：底层机制
- [工具](tools.md)：转换后的 MCP 工具继承的一切行为
- [工具审批](tools.md#工具审批)：给服务器工具加门禁
- [设置与 CLI → MCP 服务器](web-settings.md#mcp-服务器)：在 `lovia web` 的设置里配置同样的服务器，不用写代码
- 示例：[`24_mcp.py`](../../examples/24_mcp.py)
