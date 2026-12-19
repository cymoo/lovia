# 扩展页面

你自己的脚本通过 `window.lovia` 在聊天页面上扩展：工具卡片、消息操作、斜杠命令、视图，以及工具结果的
渲染器。脚本周围的文件、设计变量和模板 block 见[定制页面](web-customizing.md)。

## 扩展脚本

`ChatUI(scripts=[...])` 列出的 ES 模块会在页面**启动之前**导入，所以它们注册的内容（比如
[组件渲染器](#ui-组件)、[工具卡片](#工具卡片)）在首次渲染时就已就位。脚本通过 `window.lovia`
和页面打交道，这是页面唯一公开的脚本接口；其余模块都属于内部实现，版本之间可能挪动位置。

| `window.lovia` | 说明 |
| --- | --- |
| `version` | 提供页面的 lovia 版本，用于特性检测 |
| `ready` | 应用启动结束时兑现的 promise：页面已就绪，首次的对话列表请求和 URL 指定的对话都已加载完（或失败），URL 指定的[视图](#视图)已打开。页面发现用户未登录时一直挂起 |
| `state` | 冻结的快照：`sessionId`（新对话为 null）、`agent`、`theme`、`lang`、`busy`（是否有运行正在流式输出）、`view`（打开的[视图](#视图)，没有时为 null）、`workspaceRoot`（对话的[目录](web-server.md#每个对话的目录和权限模式)，新对话为它选定的目录；对话没有目录时为 null）、`mode`（对话运行所用的[权限模式](web-server.md#每个对话的目录和权限模式)：`"readonly"`、`"coding"`、`"trusted"`，未知时为 null）、`model`（对话运行所用的模型 id，未知时为 null）。需要最新值时重新读取；字段不变时读到的是同一个对象，变了会有 `state` [事件](#事件) |
| `on(event, fn)` | 监听[事件](#事件)；返回一个取消监听的函数 |
| `send(text)` | 以用户身份发送 `text`；有运行在进行时，会排队到下一轮 |
| `setDraft(text)` | 把 `text` 放进输入框，由用户修改后发送 |
| `newChat()` / `openChat(id, { entry, latest })` | 打开一个新对话 / 打开对话 `id`，并关闭视图；带 `entry` 时[打开到那条消息](#打开到某条消息)；带 `latest: true` 时打开到末尾 |
| `toast(text, { type, timeout, action })` | 短暂提示；`type` 为 `"info"`（默认）或 `"error"`；`timeout` 为 1–2147483647 毫秒，`0` 表示一直显示到被点掉；`action: { label, run }` 加一个按钮，点击时运行 `run` 并关闭提示 |
| `fetch(path, init)` | 用来请求应用路由（你自己的，或 [HTTP API](http-api.md) 的）的 `fetch`：`path` 以 `/` 开头，会加上[路径前缀](web-security.md#部署在路径前缀下)；遇到 401 时走页面的登录处理 |
| `url(path)` | 应用内路径对应的 URL，已加上路径前缀，用于 `<img src>`、`EventSource`、链接 |
| `t(key, params)` | 当前语言下的界面文案，包括你[自己的 key](web-customizing.md#文案与语言) |
| `addMessages(lang, strings)` | 由脚本为 `lang` 添加或覆盖界面文案，效果同 [`ChatUI(messages=)`](web-customizing.md#文案与语言)，但不会新增语言：页面没有的语言，文案会被保留但不会显示。带标记（`data-i18n` 等）且 key 在其中的元素会立即换上新文案；其他已经画出的文字不变，所以请在脚本顶层调用 |
| `registerRenderer(kind, renderer)` / `getRenderer(kind)` | [UI 组件](#ui-组件) |
| `registerToolCard(name, card)` | [工具卡片](#工具卡片) |
| `registerMessageAction(id, action)` / `refreshMessageActions()` | [消息操作](#消息操作) |
| `registerCommand(name, command)` | [命令](#命令) |
| `registerView(id, view)` / `openView(target)` / `closeView()` | [视图](#视图) |
| `registerPalette(id, { label })` | [配色](#配色) |
| `provideContext(key, fn)` | 把 `key` 加进运行开始时的上下文，发送时读取 `fn()` 的值，见[运行依赖](web-server.md#运行依赖) |
| `preact` | 页面自带的 Preact 和 htm，用来写函数组件，见[用页面自带的 Preact](#用页面自带的-preact) |

所有 `register*` 调用、`provideContext` 和 `addMessages` 都会返回一个撤销函数，用法和 `on` 一样。撤销后，会恢复同一个
key 下被它替换掉的那一项（比如你包装过的内置渲染器、更早注册的视图）；不管按什么顺序撤销，结果都对。

所有 `register*` 调用都按同一规则检查传入的对象：不认识的字段会抛出 `TypeError` 并指出字段名（像
`snapshop` 这样的拼写错误会立刻报错，而不是被悄悄忽略）；保存的是一份冻结的浅拷贝，之后再改你的对象
不会有任何影响，`getRenderer` 返回的也是这份冻结的拷贝。请传普通对象（类的实例会被拒绝），状态放在闭包里，
不要放在对象上。

```js
// ui/acme.js
const { lovia } = window;

lovia.ready.then(() => {
  console.info(`Acme extensions on lovia ${lovia.version}`);
});

// 模板在 composer_actions block 里放的按钮。
document.getElementById('acme-summarize')?.addEventListener('click', () => {
  lovia.send(lovia.t('acme.summarizePrompt'));
});
```

不要在脚本顶层 `await lovia.ready`：页面要等你的脚本加载完才启动，两边会互相等待，直到下面说的
5 秒上限。加载失败的脚本会弹出带原因的错误提示，页面不带它照常启动。5 秒后仍在加载的脚本不再阻塞启动，
它会继续加载，加载完再注册。脚本是你自己的代码，拥有页面的全部权限，所以第三方代码请放进
`assets` 自托管，不要直接引用别人的 CDN。

想要编辑器补全和类型检查，可以引用 lovia 自带的类型声明。`lovia web init-ui` 会把它复制到你的
目录里，名为 `lovia.d.ts`，所以引用用的是相对路径，提交到仓库后在哪台机器上都有效；升级 lovia 后，
用 `lovia web init-ui ui --types` 更新这份副本。它和 `assets` 里的其他文件一样会被公开访问，这没有
影响：lovia 自己的静态文件里本来就公开了同一个文件。

```js
// @ts-check
/// <reference path="./lovia.d.ts" />
```

这个文件把每个公开类型都声明为以 `Lovia` 为前缀的全局类型——`LoviaApi`、`LoviaRenderer`、
`LoviaToolCard`、`LoviaView`、`LoviaCommand` 等——而且不依赖别的文件，所以 TypeScript 项目
（strict、不开 `allowJs`）也可以直接把它加进来。

### 打开到某条消息

`openChat(id, { entry })` 打开对话并定位到其中一条消息：页面会加载更早的历史直到这条消息画出来，
把它滚动到视野中，并闪烁一次。侧边栏搜索点开内容命中时也是这样。`entry` 按消息在对话记录中的位置
指明它：`{ run, index }`，即所在运行的 id 和它在该运行条目中的位置。回退只截掉运行，不会重新编号，
所以存下来的 entry 不会落到别的消息上；对话里已经没有的 entry（被回退掉了，或所在的运行还没结束）
只是照常打开对话。格式不对的 entry 会抛出 `TypeError`。

```js
await lovia.openChat(todo.chat, { entry: todo.entry }); // 例如 { run: '9f2c…', index: 3 }
```

entry 从哪里来：搜索结果（`GET /api/sessions?q=`）带有它的 `entry`，[消息操作](#消息操作)的 `msg`
也带；工具也可以从自己的 `RunContext` 得出它被调用时针对的那条消息：`ctx.run_id`，加上该条目在 `ctx.run_entries`（本次运行自己的条目）中的
位置：

```python
@tool
async def note(ctx: RunContext[Any], text: str) -> str:
    """Note what the user just asked for."""
    entries = ctx.run_entries
    said = max(
        i for i, e in enumerate(entries)
        if isinstance(e, InputEntry) and e.role == "user"
    )
    save(text, chat=ctx.session_id, entry={"run": ctx.run_id, "index": said})
    return "Noted."
```

要把用户带到刚发生的事，或正等待处理的卡片，就改传 `{ latest: true }`：打开到对话末尾，并跟随新的输出。
其他对话本来就打开在末尾；已经在屏幕上的那个，不传时会停在用户看到的位置。同时传了 `entry` 时，`latest` 不起作用。

## 事件

事件描述的是屏幕上这个页面的动静，`lifecycle` 则转述服务端的通知。抛出异常的监听器会被记录下来，不影响其他监听器。

| 事件 | payload | 触发时机 |
| --- | --- | --- |
| `chat` | `{ sessionId }` | 屏幕上换了一个对话（`null` 表示新对话）；新对话首次保存时也会触发 |
| `run-start` | `{ sessionId }` | 一次运行开始在对话里流式输出：用户发送，或刷新后重新接上 |
| `run-end` | `{ sessionId, status, usage }` | 对话不再流式输出这次运行。`status`：`done`（已回答）、`error`、`cancelled`（用户停止）、`detached`（用户切换了对话或连接断开，服务端可能还在运行）或 `waiting`（运行因审批卡片而暂停，回答卡片即可续跑）。`usage` 是已回答运行的 token 用量，否则为 `null` |
| `theme` | `{ theme }` | 页面的颜色变了：浅色或深色主题（`theme`）生效，或用户在设置 → 外观里选了配色、强调色或背景色调。用设计变量画的内容要重画 |
| `state` | 新的 `lovia.state` | `lovia.state` 的某个字段变了，包括 agent 和打开的[视图](#视图)——它们没有单独的事件。一起发生的变化只触发一次，在页面当前任务结束后发出——排在这次变化引起的上述事件之后 |
| `lifecycle` | `{ event, data }` | 服务端[生命周期事件流](http-api.md#生命周期事件)的一个事件，在页面自己处理完之后转发：`event` 是事件名（`run_finished`、`session_created` 等；不认识的请忽略），`data` 是它的 payload。`event: 'open'`（`data: null`）表示事件流（重新）连上了，断开期间发生的事没有补发——请重新拉取你展示的数据。事件流断开时不会有事件；页面改用轮询时（没有 `EventSource`，或浏览器放弃了事件流）也不会有 |

```js
lovia.on('run-end', ({ status, usage }) => {
  if (status === 'done') analytics.track('reply', { tokens: usage?.total_tokens });
});
lovia.on('lifecycle', ({ event }) => {
  if (event === 'open' || event === 'run_finished') refreshDashboard();
});
```

## 工具卡片

每次工具调用都显示为一张卡片：一行写着名字和参数，展开后是参数和结果。`registerToolCard`
可以改变某个工具卡片的呈现方式——适合你无法控制的工具（比如 MCP 服务器），也适合面向终端用户的
部署：`order_status(id: …)` 对他们没有意义。lovia 自带的工具已经这样显示——「读取文件 a.md」
「$ ls -la」「搜索网页 “…”」——你注册的卡片（包括 `'*'` 兜底）优先于它们：

```js
// 代替 name(args) 的一行摘要，作用于所有没有专属卡片的工具；返回 null 交给下一层
// （lovia 自带工具有自己的一行），最后才是 name(args)。
const labels = { order_status: '正在查询订单' };
lovia.registerToolCard('*', { summary: (tool) => labels[tool.name] ?? null });

lovia.registerToolCard('web_search', {
  summary: (tool) =>
    tool.status === 'done' ? `已搜索「${tool.args?.query}」` : `正在搜索「${tool.args?.query}」…`,
  // 绘制卡片主体；`tool` 每次变化都会重新调用。
  render(el, tool) {
    if (tool.status !== 'done') return;
    const list = document.createElement('ol');
    for (const hit of JSON.parse(tool.result).results ?? []) {
      const link = document.createElement('a');
      link.href = hit.url;
      link.target = '_blank';
      link.textContent = hit.title; // 不要用 innerHTML：工具输出不可信
      const item = document.createElement('li');
      item.append(link);
      list.append(item);
    }
    el.replaceChildren(list);
  },
});
```

| `card` 字段 | 说明 |
| --- | --- |
| `summary(tool)` | 代替 `name(args)` 的一行摘要；返回 `null` 或 `undefined` 时依次交给 `'*'` 卡片、lovia 自带的一行、`name(args)`。鼠标悬停时显示它代表的调用 |
| `render(el, tool, ctx)` | 把卡片主体画进 `el`。约定和[组件渲染器](#ui-组件)相同（`ctx`、可选的清理函数），原始结果仍可通过 "Source" 开关查看 |
| `snapshot(tool, ctx)` | 用于对话 HTML 导出的静态 HTML |

- `tool` 是这次调用的冻结快照：`id`、`key`（这张卡片自己的编号，在页面内唯一——有的服务商会复用 `id`）、`name`、`args`（已解析；超过 256 KB 或无法解析时没有）、
  `status`（`running`、`awaiting` 等待用户、`done`、`error`）、`result`（结束后的输出文本）、
  `isError`、`images`，以及 `progress`（运行中调用最新[报告的进度](tools.md#报告进度)，
  即 `{ message, progress, total }`，没有时为 `null`）。它每次变化，卡片的函数都会重新调用。
- 工具名的专属卡片优先于 `'*'` 卡片，而且逐个字段回退：只有 `summary` 的卡片仍会用 `'*'` 卡片的
  `render`。
- 结果本身是 [UI 组件](#ui-组件)的，仍按那个组件绘制；卡片的 `summary` 照样生效。
- 隐藏某个工具的卡片是 CSS 的事（`[data-part="tool"][data-tool="…"]`，见[样式](web-customizing.md#样式)），
  不归注册的卡片管。
- 以 `lovia.` 开头的 kind 归 lovia 自己使用：`registerRenderer` 和 `ui_result` 都会拒绝。

## 消息操作

`registerMessageAction(id, action)` 在消息底部的复制按钮旁加一个按钮：给回答评分、举报、存到笔记……
lovia 不保存这些数据，由操作去调用你自己的路由：

```js
const ratings = new Map(); // ref → 'up' | 'down'，屏幕上这个对话的评分

lovia.registerMessageAction('rate-up', {
  label: '回答得好',
  icon: '👍',
  when: (msg) => msg.role === 'assistant' && msg.ref !== null,
  pressed: (msg) => ratings.get(msg.ref) === 'up',
  async run(msg) {
    const res = await lovia.fetch('/feedback', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: msg.sessionId, ref: msg.ref, rating: 'up' }),
    });
    if (!res.ok) throw new Error('评分保存失败'); // 以提示框显示
    ratings.set(msg.ref, 'up');
    lovia.refreshMessageActions(); // 画成按下状态
  },
});
```

| `action` 字段 | 说明 |
| --- | --- |
| `label` | 悬停提示和无障碍名称 |
| `icon` | 你自己的 SVG 标记、emoji 之类的文字，或内置图标名（`copy`、`list`、`braces` 等）；不提供时显示 `label`。全小写的单词如果不是内置图标名，会被当作拼错的名字：抛出错误，错误信息里列出全部名字 |
| `when(msg)` | 这条消息是否显示该操作；不提供时所有消息都显示 |
| `pressed(msg)` | 按钮是否画成按下状态（`aria-pressed`），比如已经给过的评分。按下的按钮一直显示，排在这一行的边上（回复在最左，你的消息在最右） |
| `run(msg)` | 点击时调用；可以是 async，结束前按钮处于禁用状态。抛出的错误以提示框显示 |

- `msg` 是冻结的快照：`sessionId`、`role`（`user` 或 `assistant`）、`text`（Markdown，即复制得到的
  内容）、`ref` 和 `entry`。
- `ref` 标识一条用户消息，形如 `"<run_id>:<n>"`，`run_id` 是它所在 Run 的那一[段](http-api.md#运行记录)的 id，
  与钩子里的 `ctx.run_id` 相同；回复沿用它所回答的那条消息的 `ref`，所以
  `(sessionId, ref)` 就是你为某条消息保存数据时的键。它在刷新后不变，也绝不会指向别的消息：回退会
  让一条消息的 `ref` 永久作废，修改后的问题、重新生成的回答都会拿到新的 `ref`，旧评分不会落到新内容上。
- 服务端给消息命名之前，`ref` 为 `null`：运行结束时命名；运行失败或被停止的，在下次加载这个对话时
  命名（对话存储不保存 checkpoint 时，所有运行都是如此）。用 `when: (msg) => msg.ref !== null`
  可以让操作等到那时再出现；不需要 `ref` 的操作（引用、翻译）立即显示。
- `entry` 是这条消息所在的位置，供
  [`openChat(msg.sessionId, { entry: msg.entry })`](#打开到某条消息) 使用：用户消息是它自己的条目，
  回复是它的第一条回答。它和 `ref` 一起出现，`ref` 为 `null` 时它也是 `null`（回复里没有回答时也是）。
  收藏可以两个都存：`ref` 作键，`entry` 用来回到那条消息。
- 操作只显示在已经定稿的消息上：还在流式输出的回复、还在排队的消息都没有。
- `when` 和 `pressed` 在绘制消息底部时调用。它们依赖的状态变化后（保存了评分、为刚打开的对话取回了
  评分），调用 `lovia.refreshMessageActions()`。用同一个 `id` 再次注册会替换原来的操作；调用
  `registerMessageAction` 返回的函数会移除它，并恢复被它替换的那个操作。

完整示例见 `examples/35_web_feedback.py`：回答上的 👍 / 👎 由示例自己的路由存进 SQLite，另有报表
页面和一个"引用"操作。

## 命令

`registerCommand(name, command)` 给输入框加一个斜杠命令。以 `/name` 开头的消息由页面执行，不会发给模型；
`/` 菜单里命令排在技能前面。

```js
lovia.registerCommand('ticket', {
  description: '为这个对话创建工单',
  argument: '主题',
  when: () => lovia.state.sessionId !== null,
  async run({ args, sessionId }) {
    const res = await lovia.fetch('/tickets', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, subject: args }),
    });
    if (!res.ok) throw new Error('工单创建失败'); // 以 toast 显示
    lovia.toast('工单已创建');
  },
});
```

| `command` 字段 | 说明 |
| --- | --- |
| `description` | 一行说明，在菜单里显示在名字旁边 |
| `argument` | 名字后面要填的内容，是占位提示（如“主题”）。有它时，从菜单选中只会留下 `/name `，补完再发送；没有时，选中即执行，名字后面的文字留在输入框里；而名字后面还带着文字的消息不算命令，会照常发出 |
| `when()` | 现在是否提供这个命令；不写则始终提供 |
| `run({ args, sessionId })` | `args` 是名字后面的文字（已去掉首尾空白）；新对话里 `sessionId` 为 `null`。可以是 async；抛出的错误以 toast 显示 |

- `name` 只能是小写字母、数字和 `-`，并以字母开头。再次注册同名命令会替换原来的——内置命令也可以替换（`/branch`、`/goal`，
  各自只在适用时出现）——`registerCommand`
  返回的函数会把之前的那个恢复回来。
- 需要对模型*说*点什么的命令调用 `lovia.send(text)`——`/goal` 就只做了这件事，发的是它自带的提示词。
  需要预填输入框的命令调用 `lovia.setDraft(text)`。
- 命令和技能重名时命令优先：消息不会到达模型。不是命令的 `/name` 会原样发出，模型可能把它当作
  [技能名](skills.md#按名字调用-skill)。

## 视图

视图是你自己的页面，显示在主区域、替代聊天：仪表盘、配置表单、记录列表……注册它；带上 `nav`，
侧栏里就有一个指向它的链接：

```js
const chartIcon =
  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.75"><path d="M5 20V10M12 20V4M19 20v-7"/></svg>';

lovia.registerView('dashboard', {
  title: '仪表盘',
  nav: { icon: chartIcon },
  async render(el, ctx) {
    const res = await lovia.fetch('/acme/stats');
    el.replaceChildren(drawStats(await res.json(), { tab: ctx.path }));
    const off = lovia.on('theme', redrawCharts);
    return off; // 视图关闭或重新绘制前调用
  },
});
```

| `view` 字段 | 说明 |
| --- | --- |
| `title` | 视图打开时顶栏显示的标题 |
| `nav` | `{ icon, label, pinned }`，都可省略：在侧栏放一个指向该视图的链接，样式和内置导航项一样，排在内置项和模板 `sidebar_nav` 里的链接之后，按视图注册的先后排列。`label` 默认取 `title`。`icon` 是你自己的 SVG 标记、emoji 之类的文字，或内置图标名（`nav: { icon: 'list' }`），规则同[消息操作](#消息操作)；没有图标的项在侧栏收起时不显示。侧栏放三个这样的链接：再多时显示两个，其余收进**更多**，在那里点图钉可以放回侧栏（右键侧栏里的链接 → **取消固定**可以移过去）。`pinned: false` 表示这个视图一开始就待在“更多”里（不论一共有几个），适合不常打开的页面。用户的选择存在浏览器里，之后以它为准；收起的侧栏显示全部图标。撤销注册时链接一并移除 |
| `render(el, ctx)` | 把视图画进 `el`，每次打开、子路径每次变化时调用。可以是 async，可以返回清理函数。`ctx.path` 是 `?view=<id>/<path>` 里 id 之后的部分（没有时为 `''`） |

不用 `nav` 时自己放链接：任何普通链接都能打开视图，比如放在 `sidebar_nav` block 里：

```html+jinja
{% block sidebar_nav %}
<a href="?view=dashboard">仪表盘</a>
{% endblock %}
```

- **视图盖在对话上面，而不是离开对话。** 对话仍是当前对话（`state.sessionId`），运行照常流式
  输出；视图的状态和对话一起放在 URL 里：`?session=…&view=dashboard`。
- **链接。** 普通点击指向 `?view=<id>[/<path>]` 的链接，就在原地打开视图；中键或 ⌘/Ctrl 点击
  会在新标签页打开，新页面启动后直接显示该视图。`?view=`（空值）回到对话。请写成上面的相对形式，
  这样部署在[路径前缀下](web-security.md#部署在路径前缀下)也成立。消息里的链接不会被拦截：模型输出不能驱动导航。
- **回到对话。** 点击任意对话（包括当前对话）、开始新对话、`lovia.openChat`、`lovia.newChat`
  和 `lovia.closeView()` 都会关闭视图。`lovia.send` 不会：消息照常发到下面的对话。视图打开期间
  如果对话开始等用户（审批、提问），页面会提示。在手机上，打开视图或对话都会收起侧栏抽屉。
- **显示什么。** 顶栏保留，显示视图的标题和你在 `topbar_actions` 里放的内容；属于对话的部分会隐藏。
  视图画在 `[data-part="view"]` 里，可以给它加样式。它给内容留了内边距：左右 20px，和顶栏一样，
  文字正好从顶栏标题下方开始；底部 40px，视图滚到底时内容不会贴着窗口边缘。要贴边的视图（地图、宽表格）用
  `[data-part="view"] { padding: var(--lv-topbar-h) 0 0; }` 去掉它。`sidebar_nav` 里指向当前视图的链接带有
  `aria-current="page"`（按 id 比较，所以打开 `exec/perf` 时 `?view=exec` 仍显示选中）。
- **生命周期。** 每次绘制前先执行上一次的清理函数。`render` 抛错时视图里显示一条提示，带上错误信息；异步
  `render` 完成时视图已被切走，就立即调用它返回的清理函数。用同一个 `id` 再次注册，正打开的视图
  会重新绘制；调用 `registerView` 返回的函数会移除它，正打开的视图随之换成被它替换的那个，没有则关闭。
  切换主题不会重新绘制视图（会丢掉表单输入和滚动位置），需要跟随
  主题时监听 `theme` 事件。
- `openView(target)` 遇到没有注册的 id 会抛错；链接指向这样的 id、或启动时 URL 里是这样的 id，
  则只显示一条提示。id 只能用 `a-z`、`0-9` 和 `-`，以 `lovia` 开头的留给 lovia 自己。

### 用页面自带的 Preact

`lovia.preact` 就是页面自己在用的 Preact（11），附带 [htm](https://github.com/developit/htm)，可以在纯 JS
里写类似 JSX 的模板：不用自带文件，不用 import map，也不用构建。它提供写函数组件需要的东西——`html`、`h`、
`render`、`Fragment`、`createContext`、`createRef`、`createPortal`，以及 hooks `useState`、`useReducer`、
`useEffect`、`useLayoutEffect`、`useRef`、`useMemo`、`useCallback`、`useContext`、`useId`——行为都和
Preact 的同名函数一样。`ChatUI(scripts=)` 的脚本和[可安装扩展](web-writing-extensions.md)里都能用。

```js
const { html, render, useState } = lovia.preact;

function Counter() {
  const [n, setN] = useState(0);
  return html`<button class="acme-count" onClick=${() => setN(n + 1)}>${n}</button>`;
}

lovia.registerView('counter', {
  title: 'Counter',
  render(el) {
    render(html`<${Counter} />`, el);
    return () => render(null, el); // 卸载：组件的 effect 会清理
  },
});
```

组件树只放在 lovia 交给你的元素里，并在清理函数里卸载。样式用你自己的类名加[设计变量](web-customizing.md#样式)
来写——`.acme-count { border: 1px solid var(--lv-border); }`——再加上页面的[表单控件](#表单控件)；
别用页面其余的 `lv-` 类名，那是内部实现。
这个成员不在 1.0 的[承诺范围](stability.md#不作承诺)内：它跟着页面所用的 Preact 走，Preact 升大版本时会随之变化。

### 用组件框架绘制

`render(el, ctx)` 交给你一个元素、收回一个清理函数，所以任何能挂载到元素上的库都可以用来画视图，
而且依然不需要构建。把库的 ES module 文件放进 `assets` 目录，在 `head` block 里用 import map
映射它们的模块名，然后在脚本里 import。以 Preact 和 [htm](https://github.com/developit/htm)
（在普通 JS 里写类似 JSX 的模板）为例：

```html+jinja
{% block head %}
<script type="importmap">
{ "imports": {
  "preact": "{{ url_for('ui-assets', path='vendor/preact.js').path }}",
  "preact/hooks": "{{ url_for('ui-assets', path='vendor/preact-hooks.js').path }}",
  "htm": "{{ url_for('ui-assets', path='vendor/htm.js').path }}",
  "htm/preact": "{{ url_for('ui-assets', path='vendor/htm-preact.js').path }}"
} }
</script>
{% endblock %}
```

```js
import { html, render as mount } from 'htm/preact';
import { useState } from 'preact/hooks';

function Stats({ stats }) {
  const [tab, setTab] = useState('day');
  return html`…`;
}

lovia.registerView('dashboard', {
  title: '仪表盘',
  async render(el) {
    const res = await lovia.fetch('/acme/stats');
    mount(html`<${Stats} stats=${await res.json()} />`, el);
    return () => mount(null, el); // 卸载：组件里的 effect 随之清理
  },
});
```

- `url_for('ui-assets', …)` 让这些 URL 在[路径前缀下](web-security.md#部署在路径前缀下)也正确。
- 在 `render` 里加载数据再传下去：加载失败时视图照常显示提示，和不用框架时一样。
- 框架只管 `el`：页面其他部分通过 `window.lovia` 操作，不要渲染进 lovia 的元素里。
- Lit、Vue 的 `vue.esm-browser.prod.js` 用法相同。需要编译器的框架（Svelte、JSX）也可以用，
  只要你自己构建，再把产物列进 `scripts`。
- 视图可以用 Tailwind（或基于它的 shadcn/ui）写样式：lovia 的 `lv-` 类名和变量不会与它的工具类、
  主题变量撞名。不要引入它的全局重置 Preflight（会改掉整个页面的样式），需要时把重置限定在视图元素内。

[`examples/33_web_extensions.py`](../../examples/33_web_extensions.py) 的文档视图就是这样画的。

### 配合打包工具

`ChatUI(scripts=[...])` 的条目可以是 URL，所以开发时可以指向 Vite 开发服务器，生产时指向构建产物：

```python
def ui(dev_server: str | None) -> ChatUI:
    if dev_server:  # Vite serves the source with HMR and injects the CSS
        return ChatUI(assets="ui", scripts=[f"{dev_server}/src/dev.ts"])
    return ChatUI(assets="ui", scripts=["dist/app.js"], styles=["dist/app.css"])
```

宿主页面是 lovia 的页面，而不是 Vite 的 `index.html`，因此 Vite 配置里要改三处，并多加一个文件：

```ts
// vite.config.ts
export default defineConfig(({ command }) => ({
  plugins: [react()],
  // Library mode leaves process.env.NODE_ENV for a consumer to replace;
  // here the browser is the consumer.
  define:
    command === 'build' ? { 'process.env.NODE_ENV': JSON.stringify('production') } : {},
  // No index.html to crawl: name the entry, or the first request fails
  // (504 Outdated Optimize Dep) while Vite re-bundles the dependencies.
  optimizeDeps: { entries: ['src/dev.ts'] },
  // Asset URLs must point back at Vite, not at the lovia page's origin.
  server: { port: 5173, strictPort: true, origin: 'http://localhost:5173' },
  build: {
    outDir: '../ui/dist',
    lib: { entry: 'src/main.tsx', formats: ['es'], fileName: () => 'app.js', cssFileName: 'app' },
  },
}));
```

```ts
// src/dev.ts: the dev entry. Vite's index.html would install React
// Refresh's preamble; here it must come before any component module.
import '@vitejs/plugin-react/preamble';
import './main';
```

- `vite build` 产出一个 ES 模块（外加它的 CSS），页面像导入其他脚本一样导入它；视图在
  `src/main.tsx` 里注册。
- 页面从另一个源（`localhost:5173`）导入开发入口。Vite 默认的 `server.cors` 允许 `localhost` 和
  `127.0.0.1` 上的页面；lovia 页面放在其他主机上时，要把它加进去。
- 加载超过 5 秒的脚本不再阻塞页面启动（见[扩展脚本](#扩展脚本)），所以开发时首次加载较慢，
  视图会晚一些注册。

[lovia-react](https://github.com/cymoo/lovia-react) 是完整的示例：用 Tailwind 和 shadcn/ui 写样式的
React 视图，以及一个从 Vite 加载它们的 `--dev` 参数。

## 表单控件

视图里的表单可以直接用页面自己的控件，和设置页一个样子，并跟随主题和配色。这些类名和其他写进文档的接口
一样保持稳定；页面其余的 `lv-` 类名属于内部实现。

| 类名 | 用在 | 样子 |
| --- | --- | --- |
| `lv-btn` | `<button>` | 按钮；再加 `lv-btn-primary`（实底）、`lv-btn-danger`（红色描边）、`lv-btn-ghost`（低调）之一，`lv-btn-sm` 是小号 |
| `lv-input` | `<input>`、`<select>`、`<textarea>` | 占满整行的输入框；select 带页面的下拉箭头 |
| `lv-switch` | `<button type="button" role="switch" aria-checked="true">`，里面放 `<span class="lv-switch-knob"></span>` | 开关；它按 `aria-checked` 显示，切换时更新这个属性 |

```html
<input class="lv-input" placeholder="名称"> <button class="lv-btn lv-btn-primary lv-btn-sm">保存</button>
```

带 `disabled` 时，它们都显示为不可用。

## 配色

配色是一整套颜色，用户可以在设置 → 外观里选它，和 lovia 自己的并列。在脚本里登记它的名字，
在样式表里把它的[设计变量](web-customizing.md#样式)写在 `data-lv-palette` 下，浅色、深色各一份：

```js
lovia.registerPalette('folio', { label: '书页' });
```

```css
[data-lv-palette="folio"] {
  --lv-bg: #f7f3ea;
  --lv-accent: #a4471f;
  /* … */
}
[data-theme="dark"][data-lv-palette="folio"] {
  --lv-bg: #1c1915;
  --lv-accent: #e08a5c;
  /* … */
}
```

- id 只能用 a-z、0-9 和 `-`；`default` 是 lovia 自己的。`label` 原样显示，需要翻译就自己按
  `lovia.state.lang` 给。
- 登记了配色，这一行才出现。每个配色的卡片用它自己的设计变量画，所以选择器要像上面这样写在属性上，
  不要写在 `:root` 或 `html` 上，卡片才显示你的颜色。
- 选中一个配色时，颜色由它决定：外观里的强调色和背景色调不生效，这两行会说明由配色决定。字号、
  字体和宽度照常生效。
- 选择保存在浏览器里，首帧前就生效。配色不再登记（扩展被移除）时不生效，强调色和背景色调恢复；
  扩展回来，选择也跟着回来。
- 调用 `registerPalette` 返回的函数会移除这个配色；正在用它的话，页面回到 lovia 的颜色。
- 换配色会发出 [`theme` 事件](#事件)：用设计变量画的内容要重画。

## UI 组件

工具结果可以渲染成 UI（可排序的表格、指标卡片等），而不只是文本。工具返回
`ui_result(kind, props)`，前端由注册给该 `kind` 的渲染器把它画在工具卡片里；实时对话和重新
打开会话时都一样。

```python
from lovia import tool
from lovia.web import ui_result

@tool
def top_products(n: int = 10) -> str:
    """畅销商品，以表格形式展示给用户。"""
    rows = query_top_products(n)
    return ui_result("table", {"columns": ["sku", "units"], "rows": rows})
```

内置了三种 kind：`table`（上例，见[表格](#表格)）、`chart`（见[图表](#图表)），
以及在沙箱中运行的页面 `html`（见[页面](#页面)）。
上面表格里的数字直接来自查询，模型不需要把它们写出来。

这个信封就是工具的输出，所以模型同样能看到 props。如果调用参数本身就是要展示的数据（纯展示型
工具），就用 `from_args=True`（或某个字段名）代替 `props`，数据就不会再回传一遍。大块数据可以用
[`put_ui_data`](#大块数据) 挡在模型上下文之外。信封超过这次调用的输出上限（工具的
`max_output_chars`，否则是 Agent 的 `max_tool_output_chars`，默认 20 万字符）时不会被截断：
`ui_result` 抛出一个模型能看到的 `ToolError`，提示缩小结果或把大块数据交给 `put_ui_data`。
仍然被截断送达的信封（旧对话、MCP 服务器的结果）在卡片上显示为一条提示，原文在“查看原始数据”后面。

自定义的 kind（比如 `return ui_result("kpis", {"items": [...]})`）需要你写一个渲染器：一个通过
`ChatUI(scripts=[...])` 加载的 JS 模块：

```js
// ui/kpis.js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) {
    for (const item of props.items) {
      const card = document.createElement('div');
      card.className = 'kpi';
      card.textContent = `${item.label}: ${item.value}`; // 不要用 innerHTML
      el.append(card);
    }
    // 可以返回一个清理函数（释放 observer、定时器、图表实例等）。
  },
});
```

```python
app = create_app(agent, ui=ChatUI(assets="ui", scripts=["kpis.js"]))
```

渲染器收到三个参数：要绘制的元素、props 和一个上下文：

| `ctx` 字段 | 说明 |
| --- | --- |
| `kind` | 正在绘制的 kind |
| `theme` / `lang` | `'light'` 或 `'dark'`；页面的语言代码（`'en'`、`'zh'`，或通过 [`messages`](web-customizing.md#文案与语言) 添加的语言）。切换主题时，组件会先清理再重新渲染 |
| `basePath` | 挂载前缀，用于请求你自己的接口 |
| `sessionId` / `callId` | 组件所属的会话和工具调用 |
| `live` | 结果刚刚到达时为 `true`，重新打开聊天回放时为 `false`，可用于把开销大的操作推迟到用户点击之后 |
| `send(text)` | 以用户身份发送一条消息，例如"下钻 3 月"按钮。只在真实的点击或按键中生效，其他情况返回 `false` |

`render` 可以是 async 函数。渲染出错时卡片会提示，原始输出仍可通过卡片上的"查看原始数据"按钮
查看。某个 kind 还没有渲染器时先显示提示，等渲染器注册后自动补上，所以加载顺序无所谓。重复
注册同一个 kind 会替换原来的渲染器。

导出的 HTML 是不含脚本的独立文件，`render` 在那里用不上。可以再提供一个
`snapshot(props, ctx)`，把组件返回成静态 HTML（同步或 async 均可；`ctx` 相同，只是没有
`send`），导出时会对它做净化。没有 snapshot 的组件，导出时显示原始输出。内置表格会导出成
包含全部行的普通表格，图表导出成 SVG 图片。

```js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) { /* … */ },
  snapshot(props) {
    const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
    return props.items.map((i) => `<p><b>${esc(i.label)}</b>: ${esc(i.value)}</p>`).join('');
  },
});
```

!!! warning "props 不可信"
    props 可能来自模型、工具、MCP 服务器或远程内容。请用 `textContent` 输出（或用页面上的
    `DOMPurify` 过滤），不要当作 HTML 插入。

注册内置的 kind 会替换它：比如注册你自己的 `chart` 渲染器，就能换一个图表库来画图。
`examples/31_web_components.py` 把内置的 `table` 换成了自己的版本，给每一行加了一个"追问"
按钮，通过 `ctx.send` 发出后续问题。

### 大块数据

信封是模型上下文的一部分，每一轮都会带上。结果太大时（比如一万行的查询结果），可以把完整
props 随聊天存起来，信封里只放一份预览：

```python
from lovia import tool
from lovia.web import put_ui_data, ui_result

@tool
async def run_query(sql: str) -> str:
    """执行只读查询，并以表格展示结果。"""
    columns, rows = await db.fetch(sql)
    ref = await put_ui_data({"columns": columns, "rows": rows})
    preview = {"columns": columns, "rows": rows[:20], "row_count": len(rows)}
    return ui_result("table", preview, data=ref)
```

模型只看得到预览，所以要在预览里放上它谈论那些没看到的行时需要的信息，比如总行数或合计。
页面会通过 `GET /api/sessions/{id}/ui-data/{ref}` 取回完整 props（与其他 API 使用同样的
鉴权），再交给渲染器。内置的和你自己的 kind 都能这样用，渲染器无需任何改动；导出的 HTML
也会画出完整数据。

- 数据与所属聊天同生命周期：删除聊天时一并删除。数据不在了，卡片会先显示提示，再显示预览
  （预览为 `None` 时只显示提示）。
- 在 `lovia web` 之外运行时（比如脚本或评测），`put_ui_data` 返回 `None`，信封就只是预览。
  放在 `with keep_ui_data(store, session_id):` 里运行，它会像服务器那样把数据存进这个聊天：
  测试存储路径就靠它（见[测试 Web 应用](testing.md#测试-web-应用)）。
- 单份数据上限为 8 MiB 的 JSON。超出时抛出工具错误，模型可以据此缩小查询范围。

### 包装已有的渲染器

`window.lovia.getRenderer(kind)` 返回当前注册给 `kind` 的渲染器，即它的
`{ render, snapshot }`（没有则为 `undefined`），于是一个渲染器可以建立在另一个之上。内置渲染器
在你的脚本运行之前就已注册。例如，你自己定义的一个精简 kind 可以交给内置的 chart 来画，实时
对话和导出中都能显示：

```js
const chart = window.lovia.getRenderer('chart');
// {label, points: [[x, y], ...]} → 一个 ECharts option。
const option = (p) => ({
  title: { text: p.label },
  dataset: { source: p.points },
  xAxis: { type: 'category' },
  yAxis: {},
  series: [{ type: 'line' }],
});

window.lovia.registerRenderer('trend', {
  render: (el, props, ctx) => chart.render(el, option(props), ctx),
  snapshot: (props, ctx) => chart.snapshot(option(props), ctx),
});
```

拿到的是调用那一刻注册的渲染器，所以包装渲染器也可以替换它所包装的 kind（比如围绕内置的
`chart` 重新注册 `chart`），而不会调用到自己。

#### 在视图里画

[视图](#视图)也可以用渲染器来画：用一个元素和 props 调它的 `render`，不传 `ctx`。内置的 `chart`、`table`
和 `html` 这时按页面的主题和语言绘制，卡片和工具卡片里的一样——工具栏、下载、全屏都在。切换主题不会重新
绘制视图，所以要在 `theme` 事件里重画，图表才会跟着变：

```js
lovia.registerView('signups', {
  title: 'Signups',
  async render(el) {
    const res = await lovia.fetch('/acme/signups');
    const option = await res.json(); // 一个 ECharts option
    let stop;
    const draw = async () => {
      stop?.();
      el.replaceChildren();
      stop = await lovia.getRenderer('chart').render(el, option);
    };
    await draw();
    const off = lovia.on('theme', draw);
    return () => { off(); stop?.(); };
  },
});
```

图表渲染器对这个 option 的清洗和对工具给的一样：只保留它认识的组件，去掉会发请求或打开链接的内容
（`image://` 图标、`url(…)` 颜色、`link`），提示框按富文本而不是 HTML 绘制。函数会原样保留，所以视图自己的
option 可以用 `formatter` 函数。

### 图表

`show_chart` 工具可以在聊天中绘制交互式图表，支持折线、柱状、饼图、散点、热力图、K 线、
桑基图等 [Apache ECharts](https://echarts.apache.org/) 的系列类型。模型把 ECharts option
写成调用参数，卡片负责渲染；实时对话和重新打开会话时都会显示。`lovia web` 的默认 Agent
已带有这个工具；使用自己的 Agent 时，把工具加进去：`tools=[show_chart]`（从 `lovia.web` 导入）。任何工具也都
可以产出图表：`return ui_result("chart", option)`，直接用真实数据作图，不需要模型抄写数字
（见[UI 组件](#ui-组件)）。如果工具的 option 来自模型（比如执行查询后把结果行放进
option 的 `dataset`），先用 `validate_chart_option(option)` 检查：它抛出与 `show_chart` 相同的
工具错误，模型可以据此修正 option 后重试。

图表标题显示为卡片标题，位于图表上方，不会与图例重叠。标题旁的工具栏（鼠标悬停时显示）可以
把图表下载为 PNG 或 SVG（包含标题）、把数据下载为 CSV（树图、桑基图、关系图没有表格结构，
下载为 JSON），也可以全屏查看。

须知：

- ECharts（约 1 MB，已随包内置）在出现第一张图时才加载，没有图表的会话不会请求它。
- 把聊天导出为 HTML 时，每张图表以 SVG 图片的形式包含在内。
- option 在绘制前会经过过滤：图片、链接、`graphic` 和 `toolbox` 组件、HTML 形式的
  tooltip 都会被去掉；需要代码或地图数据的系列类型（`custom`、`map`）也不支持。
- 团队的作图约定（偏好的图表类型、单位、标题写法等）写进 instructions 或一个 Skill 即可，
  不需要写代码。
- 配色和文字颜色都是 CSS 变量（`--lv-chart-1` … `--lv-chart-8`、`--lv-chart-text`、
  `--lv-chart-title`、`--lv-chart-axis`、`--lv-chart-grid`），在[自定义模板](web-customizing.md)
  的 `head` 块中覆盖即可匹配品牌风格。

### 表格

`show_table` 工具用交互式表格代替 Markdown 表格展示给用户：点击表头排序（再点一次倒序，第三次
恢复原顺序），行数较多时可以输入关键字筛选，每页 20 行翻页浏览。数字右对齐并按数值排序。
工具栏可以复制表格（制表符分隔，可直接粘贴到表格软件）、下载 CSV，或全屏查看；导出的都是当前
视图，也就是筛选、排序之后的结果。把聊天导出为 HTML 时，表格会以包含全部行的普通表格形式
包含在内。

`lovia web` 的默认 Agent 已带有这个工具；使用自己的 Agent 时，把工具加进去：`tools=[show_table]`
（从 `lovia.web` 导入）。更常用的做法
往往是让自己的工具返回 `ui_result("table", {"title": ..., "columns": [...], "rows": [[...], ...]})`：
行数据直接来自你的数据源（查询、API），模型不必逐个写出数字，更快、更省，也不会出错。单元格可以是
字符串、数字、布尔值或 null，按原样显示。表格不认识的键会被忽略，所以同一份 props 里还可以附带
给模型看的信息，比如总行数或生成这些数据的 SQL。结果很大时，可以用 `put_ui_data` 把行数据挡在
模型上下文之外：模型只看预览，表格仍显示全部行（见[大块数据](#大块数据)）。

**数字格式。** `columns` 里的一项可以写成 `{"name": ..., "format": {...}}`，这一列的数字就按
`format` 显示——它就是浏览器 `Intl.NumberFormat` 的参数：`{}` 加千分位，`{"style": "percent"}`
把 0.25 显示为 25%，`{"style": "currency", "currency": "USD"}`、`{"notation": "compact"}`、
`{"maximumFractionDigits": 1}` 等等。只作用于数字单元格；浏览器不接受的参数按原值显示。排序、复制和
CSV 用原始数字，筛选时显示的写法和原始数字都能匹配，导出的 HTML 用显示的写法。模型调用
`show_table` 时也可以这样写。

**行点击。** 在扩展页面里用 `lovia.getRenderer('table').render(el, props)` 画表格时，props 可以带
`onRow(row, index)`：点击某一行，或用 Tab 选中后按回车或空格，就会调用它，`row` 是这一行的值，
`index` 是它在 `rows` 里的位置（与排序、筛选无关）。函数只能从页面脚本传入，模型或工具给出的表格没有这项。

```js
lovia.getRenderer('table').render(el, {
  columns: ['城市', { name: '人口', format: {} }],
  rows,
  onRow: (row) => lovia.openView(`cities/${row[0]}`),
});
```

### 页面

`show_html` 工具可以在聊天中直接显示一个交互式页面：计算器、模拟、自定义可视化，凡是图表和表格
做不到的都可以。模型写出一个自包含的页面（CSS 和 JavaScript 都内联），卡片在沙箱中运行它。
`lovia web` 的默认 Agent 已带有这个工具；使用自己的 Agent 时，把工具加进去：`tools=[show_html]`
（从 `lovia.web` 导入）。你自己的工具也可以返回 `ui_result("html", {"html": page, "title": ...})`。

页面能做什么、不能做什么：

- 访问不到应用，也连不上网络。页面运行在不透明源中（没有 cookie、存储，也碰不到聊天内容），
  其安全策略拦下所有请求：没有 `fetch`、CDN 脚本、网络字体和远程图片。链接不会跳转。
- 可以通过 CSS 变量和聊天界面保持一致：`var(--lv-ink)`、`var(--lv-surface)`、`var(--lv-border)`、
  `var(--lv-accent)`、`var(--lv-chart-1)` … `var(--lv-chart-8)`，浅色和深色主题都适用。
- 按钮可以以用户身份追问：`lovia.send("按地区拆开看")`。只有在页面内真实点击时才会生效。
- 卡片随页面内容变高，最多占据大半个屏幕；支持全屏查看和下载 HTML。
- 重新打开聊天时，页面要点击 **运行** 才会启动，这样陷入死循环的页面不会在每次打开时卡住聊天。
  切换主题会重新加载页面。
- 导出的 HTML 不含脚本，因此只显示页面的源码。

## 延伸阅读

- [定制页面](web-customizing.md)：模板 block、设计变量、`data-part`、文案
- [聊天桥](web-bridges.md)：把助手带进聊天应用的扩展
- `lovia/web/static/lovia.d.ts`：`window.lovia` 的类型
