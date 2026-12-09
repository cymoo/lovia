# 在 git worktree 里开始对话

> 状态：第四稿，形态已定（Neo，2026-12-09） · 经过两轮 astra 评审和一轮定夺，变化见文末"修订记录"。 · 范围：只改 `lovia/web`：`scheduling.py` 的 `start_session` 工具加一个参数，`AgentInfo` 加一个布尔字段，页面加一个内置命令、在新对话出现时多刷新一次文件夹列表。没有新路由、新模块、新配置、新状态；core、workspace 引擎、`store.py` 的表结构、`RouterDeps`、对话绑定都不改。
>
> 代码引用指向 `main`（`a80eefb9`，v0.9.423）。相关：#428、[coding-features.md](coding-features.md)、[web-workspace-switching.md](web-workspace-switching.md)。

## 结论

**lovia 不管理 worktree，助手管。** 建 worktree 是一条 `git worktree add`，助手用 shell 就能做，并且自然走现有的审批、执行器和权限模式。lovia 只缺一步：让助手把新对话开在另一个文件夹里。

分两步：

1. **`start_session` 加一个可选参数 `workspace`**。助手开新对话时可以指定一个本机目录。这是通用能力，不只为 worktree。
2. **内置命令 `/worktree <任务>`**。和 `/goal` 一样只是替用户发一段写好的提示词：建 worktree，再用上面的参数在里面开对话。

用户看到的是：输入 `/worktree 重构配置加载`，侧栏多出一个文件夹和一个正在运行的对话。coding 模式下中间批准一次 shell 命令和一次"在另一个文件夹开对话"（后者可以勾"总是允许"）；完全访问模式下一次都不问。之后它就是普通文件夹。

删除、合并、PR、装依赖、复制 `.env` 都没有界面，都是对助手说一句话的事，或用户自己用 git。

## 目标

按优先级：

1. **二八**：只补上"一步开到另一个文件夹里"这一件事。
2. **低耦合、可插拔**：`workspace` 参数不知道 worktree；命令只是一段提示词，删掉就没有了。
5. **不烦人**：对用户可见的只有审批，能不问就不问。其余的检查都在用户看不见的地方。
3. **不入侵 web 核心**：对话绑定、run、store、`RouterDeps`、侧栏分组不动。
4. **不记状态**：lovia 不为 worktree 存任何记录。

## 现状

- 同一文件夹里的两个对话、定时任务、子任务同时改文件，彼此没有协调。过期编辑检查（#433）只防止静默覆盖，diff 和测试仍然混在一起。
- 手动做法今天就能用：`git worktree add` 之后把那个目录加为文件夹。Git 根识别认 `.git` 文件（`workspace/local.py:257`），Changes 面板在 worktree 里照常工作。
- 对话存的是一个目录字符串（`workspace_root`，`workspaces.py:194`），run、Files、Changes、审批都只认它。worktree 对 lovia 只是一个文件夹。
- 助手已经有 `start_session(instruction, title)`（`scheduling.py:394`）：开一个新对话并立刻运行，新对话继承这次 run 的目录和权限模式。它不能指定别的目录。
- 实测（临时仓库，`Workspace.local(<worktree>, mode=...)`）：worktree 里 `git add` / `git commit` 的裁决和普通检出里一样（coding 下 `ask`，trusted 下 `allow`），提交正常写进源仓库的 `.git`。coding 模式下文件工具写源检出被拒。

## 设计

### 1. `start_session` 的 `workspace` 参数

```python
workspace: Annotated[
    str | None,
    "An absolute path of an existing directory on this machine for the new "
    "chat to work in. Omit it to work in this chat's directory.",
] = None
```

**不给参数时走今天的路径，一个字节不变。** 给了参数时：

| 规则 | 内容 | 原因 |
| --- | --- | --- |
| 只收绝对路径 | 不接受文件夹的显示名，不接受远程位置 | 显示名可以改，审批等待期间可能指向别处；远程位置会用到服务器账号的 SSH / Docker 权限，第一版不开 |
| 必须能换目录 | 部署没有 `WorkspaceSwitch`，或 agent 没有可移动的本机工作区时，直接报错 | `new_chat_binding` 在这两种情况下会不经准入就返回 agent 自己的目录（`deps.py:456`），助手会以为换了目录，实际在原检出里干活 |
| 准入 | 现有的 `admit`，然后核对得到的绑定确实是请求的目录，不是就报错 | 同上 |
| 审批 | 目标和当前目录相同，或对话在完全访问模式（`shell_default == "allow"`）时不问；否则问一次，理由里写完整路径，授权范围是 `start_session:elsewhere`，勾了"总是允许"后这个对话不再问 | 和 MCP 工具的规则（#439）一致：完全访问模式下 shell 已经能到任何地方，再问保护不了什么。coding 模式下问，是因为不问就能靠"到别处开对话"绕过"根之外要问" |
| 理由里是解析后的路径 | 审批卡片显示的是符号链接解析之后的目录，不是助手写的字符串 | 用户批准的是真实位置。实现时没有做"执行时复核与审批时一致"：审批和执行之间不传状态，而要利用它得有人在卡片等待期间换掉符号链接 |
| 任务对话不能用 | 子任务的对话调用时带 `workspace` 报错 | 没有人在看它的审批；fork 本来就禁了 `start_session` |
| 权限模式 | 继承这次 run 的，包括 `None`，不能指定 | 只读对话开不出能写的对话，这条不变 |

没人看着的 run（定时任务、被别的对话开出来的对话）遇到这张审批，按现有规则等待、到期挂起，不做豁免。

**让新文件夹出现在侧栏**需要两处小改动（评审指出只有对话行不够）：

- 工具在启动成功后调一次现有的 `store.touch_workspace(目标)`，文件夹列表才会列出它（`api/workspaces.py:109`）。
- 页面收到 `session_created` 时，如果新对话的目录不在已缓存的文件夹列表里，重新加载一次列表（`sidebar/run-watch.js`）。否则侧栏会把这个对话丢掉，直到刷新页面。

上表里只有"审批"一行是用户看得见的。其余几行都是防止助手"以为换了目录、其实没换"的正确性检查，不产生任何提示。

### 2. `/worktree` 命令

在 `chat/composer/builtin-commands.js` 里，和 `/goal` 并列：

```js
registerCommand('worktree', {
  description: t('command.worktree'),          // "在新的 git worktree 里做这件事"
  argument: t('command.worktreeArgument'),     // "任务"
  when: () => !!agent()?.start_session && localWorkspace() && takesMessages(),
  run: ({ args }) => sendText(worktreePrompt(args)),
});
```

`when()` 需要知道 agent 有没有 `start_session`。`AgentInfo` 已经用同样的办法报告 `goal`（`api/agents.py:73`，看 agent 有没有挂 Goal 插件），这里加一个 `start_session: bool`，看有没有挂带这个工具的 Scheduling 插件。远程工作区和任务对话里不出现。

提示词要点（英文，定稿在实现时写）：

1. 先检查，任何一条不满足就说明原因并停下，什么都不创建：
   - 有 `start_session` 工具；
   - 用户给了任务；
   - 当前工作区在本机（不是远程位置，不是容器执行器）；
   - 当前目录在 git 仓库里，且 `HEAD` 是一个提交。
2. 起一个没用过的短名字：任务概括加 4 位随机字符。
3. `git worktree add -b lovia/<名字> <仓库顶层>.worktrees/<名字> HEAD`。
4. 当前对话开在仓库子目录时，新对话的目录是 worktree 里的同一个子目录；它在已提交的内容里不存在就用 worktree 顶层。
5. 调 `start_session(instruction=…, workspace=<绝对路径>)`。`instruction` 要自成一体，开头说明：这是 `<源目录>` 的一个 worktree，分支 `lovia/<名字>`，从已提交的 `HEAD` 开始；未提交的改动、`.env` 之类被忽略的文件和已安装的依赖都不在这里。
6. `start_session` 返回成功后才告诉用户"已开始"，并给出路径和分支。它失败时（被拒、目录不被允许、并发上限）给出已经建好的路径和分支，让用户手动加文件夹，然后停下。
7. 自己不动手做任务（写在提示词最前面）。

定下的选择：

| 选择 | 定为 | 理由 |
| --- | --- | --- |
| 分支还是 detached | 分支 `lovia/<名字>` | 助手的提交要有归属；worktree 删掉后提交仍然可达 |
| 起点 | 当前检出的 `HEAD` | 包含未推送的提交；不联网 |
| 名字 | 带随机后缀，不复用 | 路径复用会让旧对话、旧定时任务接到另一份文件上 |
| 未提交的改动、被忽略的文件 | 不带，无条件说明 | 用户在开始前就知道；真要带，对助手说一句 |

| 位置 | 仓库旁边的 `<仓库>.worktrees/<名字>` | 最可能和仓库在同一个允许的目录范围里，不依赖 lovia 的 home 在哪；在仓库之外，不会被搜索和 Files 面板看到。代价是项目目录旁边多一个文件夹 |

### 3. 之后它就是一个文件夹

没有专门的逻辑，下面都是现有行为：

- 侧栏显示成一个文件夹（名字是目录名，可以改名），可以在里面开任意多个对话，定时任务也可以选它。
- Files、Changes、撤销改动、`@` 文件、`AGENTS.md`、`.agents/skills`、`.mcp.json` 都从这个目录读，入了库的文件都在。
- 审批、项目记忆、项目 MCP 的开关都按目录记，所以 worktree 里从零开始。这是更安全的一侧，不改。
- 不要了：对助手说"把这个 worktree 删掉"，或自己 `git worktree remove`；侧栏文件夹用现有的"移除"从列表去掉。

## 不做

| 不做 | 理由 |
| --- | --- |
| 每次换目录都问、完全访问模式也问 | 第二轮评审的建议。换目录确实会换掉项目记忆和项目 MCP，但完全访问模式下助手用 shell 已经能做到同样的事，多问只会让人烦 |
| 服务端创建 worktree 的接口 | 页面直接跑 `git worktree add` 会绕过审批、执行器和只读部署，而检出会触发仓库里的 `post-checkout` 钩子和 filter 程序 |
| 界面上的删除 | 做对需要按检出协调所有对话、定时任务、子任务、挂起的 run 和后台进程，必然动到核心路径；git 的拒绝规则也不保证不丢东西 |
| 项目记忆跟着源文件夹 | `project_of` 同时决定项目 MCP 从哪读 `.mcp.json`，改它会让 worktree 对话启动源检出里的 MCP 服务 |
| `workspace` 接受远程位置或显示名 | 见 §1 |
| 合并、PR、Apply 按钮；Hand off | 没有哪家做自动合并；助手用 shell 就能合并或开 PR |
| setup 脚本、`.worktreeinclude` | 助手可以装依赖、复制文件，规则写进 `AGENTS.md` |
| 数量上限、清扫、快照 | lovia 不记录 worktree，也就没有可清扫的东西 |
| 子任务各自一个 worktree | 改动怎么合回父对话没有好答案 |
| 定时任务的 worktree 开关 | 定时任务可以直接选这个文件夹 |
| core 或 workspace 层的 worktree 概念 | 对它们只是一个目录 |

## 实现时要确认

- 审批卡片上理由和参数是否足够让人判断（完整路径、继承的模式）。
- "是否当前目录"的比较和 `admit` 用同一种解析。
- 提示词在两三个模型上各跑几次：是否先检查再创建、名字是否带随机后缀、子目录是否算对、`start_session` 失败时是否如实报告、是否不自己动手。
- coding 模式下 `git worktree add` 把目录建在根之外，审批提示读起来是否清楚。

## 已定（Neo，2026-12-09）

- worktree 放在仓库旁边的 `<仓库>.worktrees/`。
- `/worktree` 做成内置命令：它很轻，不必先当 recipe。
- `workspace` 参数的审批不要让人烦：完全访问模式不问，其余模式问一次并可以"总是允许"。

## 修订记录

**第四稿（2026-12-09，Neo 定夺后）。** 第三稿把命令降为 recipe，并要求每次换目录都问。改回内置命令（页面算不出 `canStartSessions()` 的问题，用 `AgentInfo.start_session` 解决，和 `goal` 同一个做法）；审批放宽为上面的规则。评审指出的其他几条（显式目标不被悄悄丢掉、只收绝对路径、执行时复核、任务对话禁用、侧栏刷新）都保留，它们对用户不可见。


**第三稿（2026-12-09，第二轮评审后）。** 第二稿是"`workspace` 参数 + 内置 `/worktree` 命令"。接受的意见：

| 评审意见 | 处理 |
| --- | --- |
| trusted 模式豁免审批不安全：换目录会换掉项目记忆、项目 MCP、部署按目录配的 agent 和策略 | 目录不同就问，没有豁免 |
| `new_chat_binding` 在没有 switch 或 agent 不可移动时不经准入就返回自己的目录，显式给的目标会被悄悄丢掉 | 显式目标必须核对绑定结果，不符就报错 |
| 审批和执行各解析一次，显示名或符号链接在等待期间可能变；照搬 MCP 的授权范围会让"总是允许"盖到别的目录 | 只收绝对路径，执行时复核，`scopes=()` |
| 远程 shell 或容器执行器建的目录，在服务器本机可能是另一个同名目录；`~/.lovia` 可能不在允许范围内 | recipe 限定本机工作区；位置列为待定；失败时如实报告已建的路径 |
| 只有对话行，侧栏不会出现新文件夹 | `touch_workspace` 加页面刷新一次文件夹列表 |
| 任务对话和无人值守的 run 遇到审批 | 任务对话禁用；其余按现有规则 |
| 页面算不出 `canStartSessions()`；命令更适合做成 recipe | 第 2 步改为 recipe，内置命令推后 |

**第二稿（2026-12-09，第一轮评审后）。** 第一稿是内置的管理功能：`POST` / `DELETE /api/worktrees` 两个接口，靠路径前缀判断归属，第 2 步让项目记忆跟着源文件夹，第 3 步读 `.worktreeinclude`。评审给出 6 条 P1：

| 评审意见 | 处理 |
| --- | --- |
| 接口用子进程跑 git，绕过审批和执行器；只读部署下 `roots()` 仍是 `"any"`（`builder.py:132`），检出会运行仓库的钩子和 filter | 创建改由助手用 shell 做 |
| `project_of` 的值也用于项目 MCP（`mcp.py:323`），别名会让 worktree 对话启动源检出的 `.mcp.json` | 去掉记忆别名 |
| 路径前缀证明不了归属；解析 `.git` 文件在相对路径、`--separate-git-dir`、裸仓库、嵌套仓库下都会错 | 不再需要归属和来源 |
| 删除时按对话加锁挡不住新开的草稿、定时任务和子任务；先关会话再发现 git 拒绝，会白白杀掉后台进程 | 不做界面删除 |
| git 不保证"没提交的不删"；`git branch -d` 检查的是上游或发起检出的 `HEAD` | 不做界面删除，不自动删分支 |
| 名字复用会让旧对话接到新目录 | 名字带随机后缀 |
