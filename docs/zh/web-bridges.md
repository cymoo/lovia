# 聊天桥（Beta）

聊天桥让人在聊天应用里和助手对话：Telegram、微信、Slack、飞书、邮件。它是一个[可安装扩展](web-writing-extensions.md)：
在 `lifespan` 里或某条路由上收应用的消息，通过 [HTTP API](http-api.md) 和 lovia 说话。

这件事里有两段每个应用都不一样：收一条消息，以及把要回的内容画出来。中间的部分对所有应用都相同，
由 `lovia.web.bridge` 负责：

- 每个对端（peer）同一时间在一个 lovia 对话里；一条消息开始一次运行，或者引导正在进行的那次；
- 助手的每一轮回答、审批请求和 `ask_human` 提问都发回去，各一次，不管其间连接断过没有；
- `/new` 开新对话，沿用上一个对话的权限模式；`/stop` 停止运行；
- 新对话在桥接设定的目录里工作，可选的是页面上列出的那些；没设定时用服务器自己的目录；
- 文件变成附件；服务端配置了[语音输入](web-ui.md#语音输入)时，语音消息转成文字；
- lovia 自己在这个对话里启动的运行（定时任务、后台任务的报告）也会转发；
- 对端的对话和还没关闭的请求在重启后仍然有效。

它处于 Beta 阶段，还不属于[稳定 API](stability.md)。

## 一个完整的桥

假设有个应用把每条消息 POST 到 webhook，回复通过一个 REST 调用发出，没有按钮，也不能编辑消息：

```python
from contextlib import asynccontextmanager

import httpx
from fastapi import APIRouter, Request
from lovia.web.bridge import Ask, Bridge, File, Notice, Text
from lovia.web.extensions import Extension, ExtensionContext

ALLOWED = {"alice"}


def extension(ctx: ExtensionContext) -> Extension:
    acme = httpx.AsyncClient(base_url="https://api.acme.example")

    async def say(peer: str, words: str) -> None:
        (await acme.post("/messages", json={"to": peer, "text": words})).raise_for_status()

    async def send(peer: str, out: object) -> None:
        match out:
            case Text(text=words) | Notice(text=words):
                await say(peer, words)
            case Ask(outcome=None):
                await say(peer, out.text)

    bridge = Bridge(ctx.api, ctx.data, send, typed=True, interim=False)
    router = APIRouter()

    async def fetch(url: str) -> bytes:
        return (await acme.get(url)).content

    @router.post("/hook")
    async def hook(request: Request) -> dict[str, bool]:
        event = await request.json()
        if event["from"] not in ALLOWED:
            return {"ok": False}
        files = [File(f["name"], lambda u=f["url"]: fetch(u)) for f in event.get("files") or []]
        bridge.receive(str(event["from"]), str(event.get("text") or ""), files)
        return {"ok": True}

    @asynccontextmanager
    async def lifespan(app):
        async with bridge, acme:
            yield

    return Extension(router=router, lifespan=lifespan)
```

这就是全部：引导运行、`/new`、`/stop`、用打出的数字回答审批和提问、附件，以及定时任务的报告自己送达。

## 归你管的部分

- **谁可以说话。** 交给桥的对端它都会服务。配对一个主人、维护白名单、丢掉群聊，都在调用 `receive` 之前做。
- **对端。** 任何能标识应用里一个会话的字符串：用户 id、聊天 id、`channel:thread`。一个对端同一时间只有一个
  lovia 对话。
- **把消息变成文字和文件**，以及把应用拆开的内容（分成几条消息到达的相册）合成一次 `receive`。
- **绘制** `send` 收到的内容：标记语言、消息长度上限、按钮。
- **应用自己的状态**：token、游标。`Bridge` 只在给它的目录里存自己的一个文件 `bridge.json`。

## `Bridge`

```text
Bridge(api, data, send, *, partials=False, interim=True, typed=False)
```

| 参数 | |
| --- | --- |
| `api` | 连着服务的 `httpx.AsyncClient`：扩展的 `ctx.api`。不在扩展里时，任何带服务 `base_url` 和 token 的客户端都行 |
| `data` | 桥自己的目录：`ctx.data` |
| `send` | `async def send(peer, out)`：发给对端的一切，见下文 |
| `partials` | 一轮回答还在写的时候也发，给能编辑消息的应用用 |
| `interim` | 发送接下来还要调用工具的那些轮（“我看一下……”）；`False` 只发答案 |
| `typed` | 应用没有按钮：打出的数字回答未关闭的请求 |

| 成员 | |
| --- | --- |
| `async with bridge:` | 运行它：在扩展的 `lifespan` 里进入。退出时停掉所有任务 |
| `receive(peer, text="", files=())` | 收进一条消息，立即返回。同一对端的消息按顺序处理 |
| `await decide(ask_id, approve)` | 回答一个审批：按钮被点了。它已经不在等时返回 `False` |
| `await answer(ask_id, text)` | 回答一个提问：选项按钮被点了 |
| `asks(peer)` | 对端未关闭的请求，最早的在前；`/new` 之前的对话也可能还在等其中一个 |
| `await post(peer, out)` | 把你自己的东西经 `send` 发出去，和其它内容保持顺序；返回 `send` 的返回值，抛出它抛出的异常 |
| `peer_of(session_id)` · `chat_of(peer)` | lovia 对话对应的对端，对端对应的对话；没有时是 `None` |
| `await forget(peer=None)` | 丢掉一个对端，或者全部：登出。对话仍留在 lovia 里 |
| `await folders()` | 对话可以工作的目录，和页面上列的一样：`Folder(root, name, kind)`，`kind` 是 `"default"`（服务器自己的目录）、`"general"`（页面上不属于任何项目的对话所在的目录）或 `"added"`（页面上添加的项目）。对话不能选目录的服务器上为空 |
| `folder` · `await set_folder(root)` | 对端接下来的对话（第一个，或 `/new` 之后的）在哪个目录工作：某个 `Folder.root`，`None` 表示服务器自己的目录。已有对话留在开始时的目录；不在列表里的目录抛 `UserError` |
| `watching` | 是否正在读服务的生命周期事件 |

整条文字是 `/new` 或 `/stop` 时，`receive` 把它当命令；应用自己的后缀（`/stop@my_bot`）先去掉。应用有真正的斜杠
命令时，调用 `receive(peer, "/new")`。`/help` 由你自己回答。

## `send` 收到什么

`send(peer, out)` 对每个对端一次只调用一个、按顺序，由桥自己的任务调用：应用再慢也不会拖住运行。它抛出的错误
会记进日志，对话继续。`out` 是下面几种之一；不画的种类就忽略，以后可能会加新的。

| `out` | |
| --- | --- |
| `Text(text, markdown, final, ref)` | 助手的一轮。`markdown=False` 是工具自己的输出，原样显示 |
| `Ask(id, kind, title, detail, reason, options, typed, outcome, answer, ref)` | 一个审批（`kind="approval"`：`title` 是工具名，`detail` 是参数，`reason` 是为什么要问）或一个提问（`title` 是问题，助手没写问题时为空；`options` 是选项）。打开时发一次，`outcome=None`；关闭时再发一次：`approved`、`denied`、`answered`、`stopped`，或者在别处结束时的 `gone` |
| `Notice(code, text, detail)` | 桥自己说的话。`text` 是一句英文；要用自己的文案就按 `code` 映射 |
| `Typing(on)` | 助手正在工作（每隔几秒重复），或者不再工作了。不在顺序之内 |
| 其它 | 你交给 `post` 的东西 |

`send` 的返回值在两处有用：打开的 `Ask`，和未完成的 `Text`。它会作为下一个关于同一件事的 `out` 的 `ref`
回来，适合用来存消息 id。请求的 `ref` 会存到磁盘，所以必须是 JSON。

`Notice.code` 是下面之一：

| Code | 什么时候说 |
| --- | --- |
| `new_chat` | `/new` 开了新对话 |
| `stopped` · `idle` | `/stop` 停掉了运行 · 没有可停的 |
| `empty` | 消息里既没有文字也没有文件 |
| `error` | 运行失败，或者一条消息没处理成；`detail` 说明原因 |
| `file_unread` | `File.read` 抛了异常；`detail` 是文件名，下面三个也是 |
| `file_too_large` · `file_unsupported` · `file_failed` | 服务端没有收下这个文件 |

### 流式输出

`partials=True` 时，一轮回答先以不断变长的 `Text`（`final=False`）到达，最后以 `final=True` 到达一次：

```python
async def send(peer: str, out: object) -> object:
    match out:
        case Text(ref=None):
            return await app.send_message(peer, out.text)      # 它的 id
        case Text(ref=message_id):
            await app.edit_message(peer, message_id, out.text)
            return message_id
```

一次 `send` 还没返回时，新的文字会替换掉正在等的那份：为了遵守限速而在 `send` 里 sleep 的应用，得到的是
更少、更大的编辑，最后一次一定会送到。`final` 的 `Text` 文字为空且带着 `ref`，表示这一轮被收回了：删掉那条消息。

### 审批和提问

有按钮时，把 `ask.id` 放进每个按钮的 payload（它是 8 个十六进制字符），从 `send` 返回卡片的消息 id，
按钮被点时调用 `decide` 或 `answer`。`Ask` 带着 `outcome` 回来时，它的 `ref` 就是那个消息 id：把按钮去掉。

```python
async def on_tap(peer: str, ask_id: str, choice: str) -> None:
    ask = next((a for a in bridge.asks(peer) if a.id == ask_id), None)
    if ask is None:
        return await app.toast(peer, "这个请求已经结束了。")
    if ask.kind == "approval":
        await bridge.decide(ask_id, choice == "yes")
    else:
        await bridge.answer(ask_id, ask.options[int(choice)])
```

提问未关闭时打出的回复就是它的答案，有没有按钮都一样。

没有按钮时传 `typed=True`。这时 `receive` 还会读数字：`1` 同意、`2` 拒绝最早的未关闭审批；数字选中最早的
未关闭提问的对应选项，从 1 数起。`Ask.hint` 用英文说明这一点（“Reply 1 to approve, 2 to deny.”），
`Ask.text` 是整个请求的纯文本，选项带编号。英文不合适时，按 `kind`、`options` 和 `typed` 写自己的文案；
规则仍然由桥决定。回复一个已经不在等的请求，会作为普通消息发给对话。

未关闭的请求存在磁盘上：重启后按钮仍然有效；回答一个其间已经[暂停](http-api.md#聊天-sse-流)的运行会让它继续。

### 文件和语音

```text
File(name, read, mime="", voice=None)
```

`read` 是返回字节的 `async` 函数；轮到这条消息时调用一次，所以下载慢也不会拖住别的对端。`voice` 标记这是一条语音，
并给出它的秒数：服务端配置了语音输入时，语音会被转写，文字并入消息；否则像其它文件一样作为附件。
应用自己转写语音的，把文字作为 `text` 传进来。

## 把文件发回去

助手没有往应用里发文件的工具；用扩展的 `customize` 加一个。这个插件只在来自该应用的对话里给出说明和工具，
`post` 让文件和前后的文字保持顺序：

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from lovia import Agent, RunContext, ToolError, tool
from lovia.plugins import PluginInstance
from lovia.workspace import path_permission

NOTE = """\
## This chat is on Acme
The user reads your answers in the Acme app, often on a phone: keep them \
short. They cannot open files on this machine: to give them a file, send it \
with `send_acme_file`."""


@dataclass(frozen=True)
class Upload:
    name: str
    data: bytes
    caption: str


@tool(
    description="Send a file to the user on Acme, with an optional caption.",
    permission=path_permission("read"),
)
async def send_acme_file(
    ctx: RunContext[Any],
    path: Annotated[str, "Workspace-relative or absolute path of the file."],
    caption: Annotated[str, "A line of text shown with the file."] = "",
) -> str:
    peer = bridge.peer_of(ctx.session_id)
    if peer is None:
        raise ToolError(
            "this chat did not come from Acme, so there is nobody to send the file to",
            hint="tell the user where the file is instead",
        )
    if ctx.workspace is None:
        raise ToolError("this run has no workspace to read the file with")
    file = await ctx.workspace.read_bytes(path, max_bytes=20 * 1024 * 1024)
    name = Path(file.path).name or "file"
    try:
        await bridge.post(peer, Upload(name, file.data, caption))
    except Exception as exc:
        raise ToolError(f"Acme did not take the file: {type(exc).__name__}") from exc
    return f"Sent {name} to the user on Acme."


@dataclass(frozen=True)
class OnAcme:
    name: str = "acme"

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        if bridge.peer_of(ctx.session_id) is None:
            return PluginInstance()
        return PluginInstance(tools=[send_acme_file], instructions=NOTE)


def customize(agent: Agent[Any]) -> Agent[Any]:
    return agent.clone(plugins=[*agent.plugins, OnAcme()])
```

然后由 `send` 把它画出来（`case Upload(): await app.upload(peer, out.name, out.data, out.caption)`），
`Extension(customize=customize, ...)` 把它装上。文件按这次运行自己的文件权限读取。

## 延伸阅读

- [编写扩展](web-writing-extensions.md)：聊天桥所在的那个包
- [HTTP API](http-api.md)：桥调用的接口
- [lovia-extensions](https://github.com/cymoo/lovia-extensions)：Telegram 和微信的桥
