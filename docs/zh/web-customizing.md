# 定制页面

把自己的文件放进一个目录，用 `ChatUI(assets=...)` 指向它。`lovia web init-ui ui` 可以生成一个起步
目录：列出全部 block 的 `index.html`、列出全部设计变量及默认值的 `theme.css`，以及带类型检查的
`extension.js`——内容都是注释掉的，生成后页面不会有任何变化——另有它的[类型声明](web-extensions.md#扩展脚本)
`lovia.d.ts`。

```text
ui/
├── index.html    # 可选：继承内置页面，填写其中的 block
├── theme.css
├── logo.svg
├── favicon.png
└── acme.js
```

```python
from lovia.web import ChatUI, create_app

app = create_app(
    agent,
    title="Acme",
    ui=ChatUI(
        assets="ui",
        styles=["theme.css"],
        logo="logo.svg",
        favicon="favicon.png",
        scripts=["acme.js"],
    ),
)
```

lovia 把这个目录挂在 `<app>/ui/` 下。除模板（`*.html`）和以点开头的文件外，目录里的
文件都是公开的；浏览器每次加载都会重新验证，所以改完文件刷新即可看到，不用重启服务。
`scripts`、`styles`、`logo` 和 `favicon` 里的每一项可以是：

- `assets` 里的文件：`"theme.css"`；
- 应用上的路径：`"/brand/theme.css"`，用于你自己提供的文件；部署在
  [路径前缀下](web-security.md#部署在路径前缀下)时依然有效；
- URL：`"https://cdn.example.com/theme.css"`。

除了这些文件，在内置页面的基础上扩展还靠下面几种公开接口，各管一件事：

| 接口 | 用途 |
| --- | --- |
| [模板 block](#模板-block) | 在固定位置放入自己的内容：链接、输入框旁的控件、公告 |
| [设计变量](#样式) | 颜色、字体、圆角、阴影、间距 |
| [`<html>` 上的 `data-theme`](#样式) | `"light"` 或 `"dark"`，即当前显示的主题：把你的变量和样式限定在某个主题下 |
| [`data-part` 属性](#样式) | 在自己的 CSS 里定位某个区域：隐藏它，或改它的样式 |
| [`data-i18n` key](#文案与语言) | 文案与语言 |
| [`window.lovia`](web-extensions.md#扩展脚本) | 你的脚本；调用 API |

其余一切——CSS 类名（[表单控件](web-extensions.md#表单控件)除外）、元素 id、JavaScript 模块——都属于内部实现，
可能随版本变化。
`lovia web contract` 以 JSON 输出这些接口的名字；其中哪些由 1.0 保持不变，见[稳定性](stability.md#承诺范围)。

两个可运行的示例把这些串了起来：`examples/32_web_branding.py` 给页面换上品牌（logo、设计变量、
block、文案、新增语言），`examples/33_web_extensions.py` 通过 `window.lovia` 扩展页面行为
（工具卡片、事件、页面动作）。

## 模板 block

`assets` 里的 `index.html` 会替换内置页面。继承内置页面，只填写需要的 block 即可：

```html+jinja
{# ui/index.html #}
{% extends "lovia/index.html" %}

{% block sidebar_nav %}
<a href="/help" data-i18n="acme.help">Help center</a>
{% endblock %}

{% block welcome %}
{{ super() }}
<p class="acme-notice">今晚 22:00 例行维护。</p>
{% endblock %}

{% block sidebar_footer %}
<a class="signout" href="/logout">退出登录</a>
{% endblock %}
```

| Block | 渲染位置 |
| --- | --- |
| `head` | `<head>` 末尾：meta 标签、预加载 |
| `sidebar_header` | 侧栏顶部；它包住了标题（或 `logo`），填写后两者都会被替换，比如放一个 logo 再配上名字 |
| `sidebar_nav` | 侧栏导航末尾、"定时任务"下方：你自己的链接 |
| `sidebar_footer` | 侧栏底部、"设置"下方：用户菜单、退出登录链接 |
| `topbar_actions` | 顶栏按钮组的最左侧 |
| `composer_actions` | 输入框下方的工具栏里、附件按钮旁：模式切换、选择器 |
| `welcome` | 空白聊天页的内容；`{{ super() }}` 保留默认的标题、说明和示例问题。点"新对话"时页面会恢复它 |
| `body_end` | 应用脚本之后：你自己的脚本 |

直接放在 `topbar_actions` 或 `composer_actions` 里、不带 class 的 `<button>`、`<a>`、`<select>`，
会画成页面在那里自带控件的样子：顶栏里是低调的按钮，输入框下方是 chip。给元素加上 class，样式就由你自己决定。

页面没有的 block（比如拼错成 `composr_actions`）不会渲染到任何地方，所以 `create_app`
会拒绝它，错误信息里列出全部 block。服务运行期间加进去的，会在浏览器控制台里记一条警告。

`sidebar_nav` 里的链接按内置导航项的样式绘制，指向当前[视图](web-extensions.md#视图)的那一个显示为选中。
侧栏折叠后是一列图标：链接里带 `<svg>` 的会作为图标留在那里（加上 `title` 就有悬停提示），
不带的和 `sidebar_header`、`sidebar_footer` 一样，等侧栏展开后再显示。
在模板里引用 `assets` 中的其他文件，用
`{{ url_for('ui-assets', path='banner.png').path }}`，它会带上路径前缀。

## 样式

内置的 `styles.css` 放在名为 `lovia` 的 cascade layer 里。你自己的样式表（不放进任何
layer）中的规则总会压过内置规则，不管选择器的优先级如何，不需要 `!important`。

更换主题时，覆盖 `styles.css` 开头的设计变量。颜色在两个主题下各有一套取值，所以浅色、深色要各设一遍。
因为你的样式表在 layer 之外，写在 `:root` 上的颜色也会压过 lovia 深色主题的取值，不管选择器优先级如何：
深色模式下显示的就成了你的浅色值。其余变量（字体、圆角）写在 `:root` 上；`lovia web init-ui`
生成的 `theme.css` 已经把每个变量分好了。`--lv-accent-hover`、`--lv-accent-soft`、
`--lv-accent-text` 由 `--lv-accent` 推导，换品牌色通常只需设 `--lv-accent`，需要时再单独覆盖：

```css
/* ui/theme.css */
[data-theme="light"] { --lv-accent: #6d28d9; }
[data-theme="dark"]  { --lv-accent: #a78bfa; }
:root { --lv-sans: "Inter", system-ui, sans-serif; --lv-radius: 8px; }
/* 不要写 :root { --lv-accent: #6d28d9; }——深色模式也会用上它。 */
```

你设的颜色是用户的起点：用户在设置 → 外观里选的强调色或背景色调会压过它们。

`data-theme` 不只能写在 `<html>` 上：在带 `data-theme="light"` 或 `"dark"` 的任何元素内部，
所有设计变量（包括你设的）都取那个主题的值——比如在深色页面里放一块浅色预览。这个元素本身没有背景，
需要的话用设计变量给它设一个。设置 → 外观里的强调色和背景色调设在 `<html>` 上，不会延伸到它内部。

| 变量 | 作用 |
| --- | --- |
| `--lv-bg`、`--lv-surface`、`--lv-surface-2`、`--lv-surface-3`、`--lv-border`、`--lv-border-strong` | 画布、面板、卡片、悬停态及其边框 |
| `--lv-sidebar-surface`、`--lv-sidebar-edge`、`--lv-sidebar-hover`、`--lv-sidebar-active` | 侧栏背景、分隔线，及其列表行悬停、选中时的底色 |
| `--lv-ink`、`--lv-ink-2`、`--lv-muted`、`--lv-muted-2` | 文字，由深到浅 |
| `--lv-accent`、`--lv-accent-hover`、`--lv-accent-soft`、`--lv-accent-text` | 品牌色及其衍生色（后三个默认由 `--lv-accent` 推导） |
| `--lv-on-accent` | 品牌色底上的发送图标颜色。自定义品牌色时，可以按主题调整图标颜色以保证对比度。 |
| `--lv-user-surface`、`--lv-user-border`、`--lv-user-shadow` | 用户消息气泡 |
| `--lv-diagram-paper` | 图表（diagram）底下那张浅色纸，两个主题都用它 |
| `--lv-chart-1`、`--lv-chart-2`、`--lv-chart-3`、`--lv-chart-4`、`--lv-chart-5`、`--lv-chart-6`、`--lv-chart-7`、`--lv-chart-8` | 图表系列颜色 |
| `--lv-chart-text`、`--lv-chart-title`、`--lv-chart-axis`、`--lv-chart-grid` | 图表的标签、标题、坐标轴线和网格线（默认取文字和边框变量） |
| `--lv-code-keyword`、`--lv-code-string`、`--lv-code-number`、`--lv-code-title`、`--lv-code-attr`、`--lv-code-builtin`、`--lv-code-comment` | 代码的语法高亮颜色（消息、工具结果、文件查看器）：关键字和类型、字符串、数字和字面量、函数名和类名、属性、内置名、注释（默认是 `--lv-muted-2`）。其余部分用文字变量；对话导出的 HTML 有自己的一套颜色 |
| `--lv-warn`、`--lv-warn-soft`、`--lv-warn-border`、`--lv-danger`、`--lv-danger-hover`、`--lv-danger-soft`、`--lv-danger-border`、`--lv-ok` | 状态色；`-soft` 和 `-border` 是警告、错误的浅色底和边框，`--lv-danger-hover` 是危险按钮的悬停色 |
| `--lv-shadow-xs`、`--lv-shadow-sm`、`--lv-shadow-md`、`--lv-shadow-lg` | 阴影，从轻微浮起到浮层面板 |
| `--lv-float-bg`、`--lv-float-border` | 菜单和弹出层的磨砂底色与边框 |
| `--lv-sans`、`--lv-mono`、`--lv-serif` | 字体（设置 → 外观里选衬线时，消息正文用 `--lv-serif`） |
| `--lv-radius-xs`、`--lv-radius-sm`、`--lv-radius`、`--lv-radius-lg`、`--lv-radius-xl` | 圆角 |
| `--lv-t-fast`、`--lv-t-med`、`--lv-t-slow`、`--lv-ease` | 过渡时长及其缓动曲线 |
| `--lv-sidebar-w`、`--lv-rail-w`、`--lv-topbar-h`、`--lv-content-w` | 侧栏宽度、侧栏收起成图标栏时的宽度、顶栏高度、对话区的阅读宽度 |
| `--lv-z-float` | 你自己[浮在页面上的元素](web-writing-extensions.md#页面)用的 `z-index` |

要定位某个区域，就选它的 `data-part`：

```css
[data-part="welcome"] { display: none; }                                  /* 新对话不显示欢迎内容 */
[data-part="tool"][data-tool="read_process_output"] { display: none; }   /* 隐藏某个工具的卡片 */
[data-part="turn"][data-role="user"] { --lv-user-surface: var(--lv-accent-soft); } /* 给用户消息气泡染色 */
```

页面自己的类名都以 `lv-` 开头、变量都以 `--lv-` 开头，所以扩展里的工具类框架（比如 Tailwind 的
`.table`、`--radius-sm`）不会误改页面样式。类名本身仍是内部实现（[表单控件](web-extensions.md#表单控件)除外），
定位区域请用 `data-part`。

结构性的 part 在 1.0 的[承诺范围](stability.md#承诺范围)内。更细的 part 跟着页面功能走，任何版本都可能
改名或移除：`lovia web contract` 会把它们全部列出，升级时比对一下就知道哪些变了。

| 区域 | 承诺范围内 | 可能变化 |
| --- | --- | --- |
| 侧栏 | `sidebar`、`sidebar-header`、`sidebar-nav`、`new-chat`、`sessions` | `sidebar-toggle`、`schedules`、`settings`、`update-tag`（有新版本时显示在“设置”旁；仅 `lovia web`）、`extensions-tag`（有扩展等待重启时显示在同一处）、`sessions-label`、`sessions-search` |
| 顶栏 | `topbar`、`topbar-actions` | `chat-title`、`origin`（分支对话里回到它分出来的那个对话）、`chat-schedules`（接着这个对话运行的定时任务；有才显示）、`parent`（子任务的对话里返回主对话）、`chat-menu`（当前对话的置顶 / 重命名 / 分支 / 导出 / 删除）、`files-toggle` |
| 视图 | `view`（打开的[视图](web-extensions.md#视图)画在这个容器里） | — |
| 对话区 | `transcript`、`welcome`、`turn`（带 `data-role="user"` 或 `"assistant"`）、`tool`（带 `data-tool="<工具名>"` 和 `data-status`：`running`、`awaiting`（等待用户，比如在提问），之后是 `done` 或 `error`） | `activity`（连续的思考 / 工具步骤折叠成的一行摘要，运行中显示最新的工具调用；始终折叠，除非用户展开）、`message-actions`（一条消息的[操作](web-extensions.md#消息操作)；每个按钮带 `data-action="<id>"`）、`files-changed`（回复末尾的卡片：这条回复的调用写过的文件） |
| 输入框 | `composer` | `todo-panel`（输入框上方的计划行：Agent 当前在做的一步，点开是完整的 [todo 列表](todo.md)）、`task-approvals`（这个对话的子任务在等的审批，在这里回答）、`mcp-pending`（项目自带、还待开启或关闭的 MCP 服务器）、`background-strip`（输入框上方的一行字：后台任务的状态，点击打开后台任务页签）、`read-only-note`（子任务的对话里，代替输入框的那行说明）、`composer-tools`（输入栏左端：`attach` 和 `composer_actions` 块）、`attach`、`agent-chip`（新对话用哪个 Agent；多于一个时才显示）、`composer-end`（输入栏右端：上下文圆环、停止和发送）、`context-ring` |
| 其他 | 设置面板里的 `language`（语言那一行） | `files-panel`、`background-list`（面板的后台任务页签：这个对话的任务和命令） |

隐藏某个工具的卡片不会连带隐藏它的审批请求：审批卡片是单独渲染的。

## 文案与语言

界面自带英文和中文。`ChatUI(messages=...)` 可以修改文案、新增语言，也可以给自己模板里的
元素提供文案：

```python
ui = ChatUI(
    default_lang="zh",
    messages={
        "en": {"composer.placeholder": "Ask Acme anything…", "acme.help": "Help center"},
        "zh": {"composer.placeholder": "问问 Acme…", "acme.help": "帮助中心"},
        "ja": {"composer.placeholder": "何でも聞いてください…", "nav.newChat": "新しいチャット"},
    },
)
```

- key 见 `lovia/web/static/js/core/i18n/en.js`（`nav.newChat`、`composer.placeholder` 等）。如果在界面
  自带的前缀下写了一个界面没有的 key（拼错了，或者新版本改了名），浏览器 console 里会有警告。界面自己的 key 名不在 1.0 的
  [承诺范围](stability.md#承诺范围)内：新版本可能改名，`lovia web contract` 会列出它们，升级时比对即可发现。
- 界面没带的语言（上例的 `ja`）会出现在设置的语言列表里；缺少的文案回退到英文。
- 自己前缀下的 key（`acme.help`）通过 `data-i18n`（文本）、`data-i18n-title`、
  `data-i18n-aria` 和 `data-i18n-placeholder` 给模板里的元素提供文案。当前语言没有对应
  文案时，元素保留自己原本的文字。
- `default_lang` 在用户于设置里选择语言之前生效，选"自动"即回到它。想让用户固定使用一种
  语言，就设置它并隐藏语言选项：`[data-part="language"] { display: none; }`。
- 脚本自带的文案改用 [`lovia.addMessages`](web-extensions.md#扩展脚本) 添加。

## 延伸阅读

- [扩展页面](web-extensions.md)：`window.lovia`，包括脚本、事件、工具卡片、视图、UI 组件
- [Web 服务端](web-server.md)：`create_app()` 及其 `ChatUI` 选项
