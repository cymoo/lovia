# 工作区

`Workspace` 为 Agent 提供文件和 Shell 工具，并用同一套 `allow` / `ask` / `deny` 策略
约束路径与命令。开放这些能力前，应先确定根目录和权限边界。

```python
from lovia import Agent
from lovia.workspace import CommandRule, Workspace

agent = Agent(
    name="coder",
    instructions="做小而明确的代码修改。",
    model="<model>",
    plugins=[
        Workspace.local(
            ".",
            mode="coding",
            readable=("~/reference-docs",),  # 根目录外的额外读取范围
            denied_paths=(".env*",),
            command_rules=(
                CommandRule("pytest", "allow"),
                CommandRule("rm -rf", "deny"),
            ),
        ),
    ],
)
```

工作区是一个[插件](plugins.md)。它会在运行时提供一组工具，并向系统提示词注入自动生成的 `## Workspace` 章节。该章节根据策略生成，
因此不会向模型承诺当前 Session 无法完成的操作。自定义工具还可以通过 `ctx.workspace` 访问当前的工作区会话。
请把它放在 `plugins` 的第一位：插件按列表顺序初始化，在自己的 `setup` 里读取 `ctx.workspace` 的插件，
只有排在工作区之后才读得到。一个 Agent 只能有一个工作区，放两个会抛 `UserError`。
`mode` 接受 `"readonly"`、`"coding"` 或 `"trusted"`；拒绝操作会抛
`PermissionDeniedError`，关闭 session 后使用会抛 `WorkspaceClosedError`（两者都是
`WorkspaceError`，而它本身是 `ToolError`，所以模型会看到并调整）。

## 模式

`mode` 用来选择预设策略；所有模式都允许读取根目录内部：

| 模式 | 根目录内写入 | 根目录外读取 | 根目录外写入 | Shell |
| --- | --- | --- | --- | --- |
| `readonly` | deny | deny | deny | none |
| `coding`（默认） | allow | allow | deny | 不可撤回的带理由问，其余**问**（可按对话记住） |
| `trusted` | allow | allow | allow | allow |

每种模式之下都有一条**底线**（baseline）：危险命令拒绝（`git push --force`、`rm -rf /`、`mkfs` 等），
凭据库禁止读写（`~/.ssh`、`~/.aws`、`*.pem`、lovia 自己的 `~/.lovia/config.*`、`/proc/*/environ` 等），
`lovia web` 的扩展目录（`~/.lovia/extensions`、`~/.lovia/dev-extensions`：lovia 以自己身份运行的代码，以及存着扩展 token 的数据）和常见浏览器的配置目录（Chrome、Edge、Firefox、Safari 等：存着你的登录状态）同样禁止读写，写 `.git`、`.github/workflows`、`.vscode`、`.husky`、
`.lovia` 每次都问，`.env*` 文件不论在工作区内外，读取前都会问。所有*保护*都在底线里——它只会加严，用户层的
任何规则都不会无意间撤掉一条；底线内部也是集合而非顺序表，命中的每条规则都算、最严者胜，所以
规则包怎么拼都不会互相遮蔽。

可以用 `readable=` / `writable=`（授权）、`denied_paths=`（硬阻断）、完整的 `path_rules=` /
`command_rules=`（你的规则排在预设规则前面）、`shell_default=`（`coding` 下传 `"allow"` 就是
“只拦危险的”姿态）、`baseline=`（`DEFAULT_BASELINE`，或 `()` 关掉）细化预设；也可以用
`policy=WorkspacePolicy(...)` 完全替换（与简写配置项互斥）。

`coding` 自己**不为任何命令担保**：路径守卫是词法的，审计不了程序的选项，所以哪些命令免问是一个选择——
部署方启用规则包（`lovia web` 默认启用 `READ_ONLY` + `DEV_TOOLS`，在设置 → 助手里调整），或用户在审批卡片上按对话决定（“本对话中总是允许 `ls`”；没有规则命中的命令，卡片
提供的范围就是它的命令词，串起来的命令每个命令各一个）。规则包从 `lovia.workspace` 导入：`READ_ONLY`（`ls`、`du`、`stat`、`tree`、
`git status`、`git log` 等；Windows 上是 `dir`、`where` 等——只收录**不打印文件内容**的检查命令：每个
内容读取器都有自己不点名就读到文件的办法，`grep -r`、`sort --files0-from`、`git diff --no-index`、通配符，
所以 `cat` 之类留在灰区，逐文件判定的 `read_file` / `grep_files` 才是读取器；git 自己的命令打印的是*已跟踪*
内容，提交进仓库的密钥是仓库卫生问题，不归底线管——例外是 `git diff`，在非仓库目录里它会像写了
`--no-index` 一样比较任意两个路径，所以同样留在灰区）、`DEV_TOOLS`（`pytest`、`ruff`、`mypy`、`npm test`、
`cargo test` 等）、`IRREVERSIBLE`（`git push`、`git reset --hard`、`rm -r`、`sudo`、`docker` 等——要问），
以及 `DEFAULT_BASELINE`，也就是上面的底线。每个规则包里列出的内容可能随版本增加。放行 `DEV_TOOLS`
就是信任项目自己的代码在宿主上执行——这是 coding agent 的前提；这类工具的写入不经路径判定，底线管的
是模型亲手写的命令，不是沙箱。

## ACL

ACL 有三个决策值，分别作用于两个执行环节：

- **`deny` 在 session 层执行**：这是每个文件操作和命令都会经过的唯一关口，不管调用者是内置工具、
  你的自定义工具，还是你自己的代码。拒绝会抛 `PermissionDeniedError`（一种 `ToolError`，模型会看到并调整）。
- **`ask` 在工具层解决**：内置工具带 `permission` 谓词并咨询策略，所以 `ask` 判定会通过标准
  [审批通道](tools.md#工具审批)出现，和任何带门禁的工具一样，并带着策略给出的理由
  （`Outside the workspace root (~/notes).`；没有规则命中的命令不带理由——要审批本身就说明了一切）
  和授权范围（`read:~/notes`）。
  `deny` 在调用前就被拒绝并附上理由，模型不用执行就知道为什么。

**路径规则。** `PathRule(pattern, action, ops={"read","write"})`；pattern 是 glob，有三种寻址形式：
绝对路径/`~`（含 Windows 的 `C:/data`、`C:\data`；匹配解析后路径及其子树）、包含 `/`（工作区相对路径；
`**/.env*` 表示根目录内任意深度的该文件，根层也算），或纯文件名
（`.env*`：gitignore 风格，匹配 basename 或任意祖先片段，根内外都适用）。优先级：
`denied_paths` 最先，然后第一条匹配的 path rule，最后是 mode 默认：根目录内读取总是允许，写入按
`WorkspacePolicy.write`；根目录外由 `read_outside` 和 `write_outside` 决定（`coding`：允许和拒绝）。

**命令规则。** `CommandRule(pattern, action)` 按**词边界前缀**匹配：`"git push"` 会匹配
`git push origin`，不会匹配 `git pushx`。`flags=` 列出的词必须*另外*出现在该段的任意位置——
`CommandRule("git push", "deny", flags=("--force",))` 也能拦下 `git push origin main --force`；
单字母的 `-f` 被 `-fu` 满足，更长的旗标要整词出现，裸 `--` 之后的词不算。复合命令会按
`&&`、`||`、`;`、`|`、`&` 拆段；每段分别判断，取**最严格**决策。shell 留给自己的东西（重定向及其目标、括号、
命令前的 `!` / `if` / `while` / `do`）都不是程序的：`(ls)` 就是 `ls`，`! git push --force` 或
`git > /dev/null push --force` 照样撞上拒绝。归一化到此为止——规则拦的是此后它点名的拼法；存心藏命令的
模型有 `bash -c`，而 `coding` 下规则漏掉的拼法仍会问，拼法就在卡片上。allow 规则只覆盖**字面参数**——
路径守卫能逐个判定的那种——所以三种情况会把一段封顶在 ask，不管它命中了什么规则：段首的 `VAR=value`
或薄包装（`command`、`exec`、`env`、`nice`、`nohup`、`time`、`timeout N`——`PATH=…` 会改变实际运行的程序）；看起来像输出
选项的参数（`-o …`、`-oPATH`、`-ro`、`-sLo …`、`--output=…`、`--log-file`、`--junitxml`——命令可能写到它指向的
任何地方；带 `o` 的单横线词都算，因为选项字母在哪里结束、粘连的文件名从哪里开始无法从词法上判断（`-foid_rsa`）；
指向 `/dev/null` 的不算）；以及会被 shell 展开的参数
（`cat *`、`cat $F`、`$(…)`——守卫看不到它展开成的路径）。allow 降为 ask，deny 照样生效
（`env git push --force`）；这种 ask 不可记忆。本来就要问的命令只是不再提供“总是允许”。两种情况卡片上都不写原因——
守卫的内部记账不是需要人权衡的东西。单独的赋值或重定向（`f="$dir/x"`、`> $F`）不运行程序，但其中有 shell 展开时同样会问。用引号挡住 shell 的词（`find . -name '*.py'`、`echo "done?"`）和其他字面参数一样，
allow 规则和授权都照常覆盖：shell 在那里什么都不展开。命令在哪里结束也按这种读法判断：
引号里或转义的 `|`、`;`、`&` 只是文本（`jq '.[] | .name'`、`git commit -m "a; b"`），所以提供的每个授权都对应真实命令开头的程序。
只有普通的引号会这样读：命令里有引号外的 here-document（`<<`）、注释（位于词首的 `#`）或嵌套上下文（`$(`、反引号、`${`）时，
按原样判断，只能批准这一次，不提供授权。按原样切分会拒绝的命令（拒绝规则、底线），无论哪种读法都仍然拒绝。
定界符带引号的 here-document（`cat > notes.md <<'EOF'`）的正文是数据：其中的行不当作命令判断，其中的词也不算路径——
除非它是喂给 shell 的（`bash <<'EOF'`）。模式默认值
`shell_default="allow"` 不是规则、不为任何命令担保，所以 `trusted` 下 `cat *` 直接运行——这正是 trusted 的意思。

底线还会看穿段首的 `sudo` / `doas`（跳过它们自己的选项），所以凡是拒绝 `rm -rf /` 的地方，`sudo rm -rf /` 也会被拒绝。

**底线**（`WorkspacePolicy.baseline`）单独判定——命中的每条规则都算、最严者胜——再与上面所有规则取
最严格者合并，所以用户规则、`command_decider` 或记住的授权都放松不了它，底线规则之间也互不遮蔽。
规则的 `reason` 就是审批卡片上显示的理由（拒绝时模型
也会读到）；`grant=False` 让前缀过宽的规则（`sudo`、`ssh`）不提供“总是允许”。

**批量遍历**（`list_files`、`grep_files`）会跳过任何非 `allow` 的条目——`ask` 没法在遍历中回答——
所以 `.env` 永远不会出现在搜索结果里；点名读取它会问。列出一个你批准过的*根目录外*目录时能看到
其中的条目（那次批准覆盖了整棵子树），但其中被规则门禁的文件仍会跳过。

**搜索遵守 Git 忽略规则。** 在 Git 工作树里，`grep_files` 和带 `pattern` 的 `list_files` 只覆盖
Git 看得到的文件：已跟踪的，加上没被忽略规则排除的未跟踪文件，submodule 和嵌套仓库也算在内——所以
`node_modules/`、`dist/` 不会出现在结果里。把被忽略的目录作为 `path` 点名就会搜它；要连同忽略文件
一起搜，用 shell。不在工作树里，或者没有 `git`、`git` 出错时，按目录树遍历。Git 不跟踪目录，所以
带 pattern 的列表里不会出现空目录。不带 `pattern` 的 `list_files` 和 web 的 Files 面板不过滤。

**符号链接不作特殊处理**：每个路径都会先完成解析（跟随符号链接、展开 `~`，并将相对路径定位到根目录），
再根据最终指向的位置应用策略。因此，当 `.venv/bin/python` 指向系统解释器时，只要策略允许访问目标
即可执行；指向根目录之外的符号链接会按工作区外路径处理。文件系统不区分大小写的地方（macOS、
Windows），规则也不区分：`~/.SSH/config` 就是 `~/.ssh/config`。

**`ask` 由正在聊天的人回答。** 在你自己的机器上这正是它的用意；但如果聊天的人并不是这些文件的
主人——托管的多用户服务——它就不构成任何保护。而且 `coding` 读取根目录外不再询问：在你自己的机器上，
那里要紧的东西由底线守着；在共享主机上，那是所有人的文件。这种场景请把边界设成 `deny`，并且不要把密钥放在
agent 够得着的文件系统上（或者让它跑在容器里）：

```python
from dataclasses import replace

policy = replace(WorkspacePolicy.coding(), read_outside="deny", allow_shell=False)
```

## 工具

工具包会按策略调整（readonly 工作区没有写工具；禁用 shell 时没有 `shell`）：

| 工具 | 说明 | 并发？ |
| --- | --- | --- |
| `read_file` | 1-based `start`/`end` 行分页；拒绝二进制 / 非 UTF-8 文件 | 是 |
| `list_files` | glob 过滤、是否包含隐藏文件 | 是 |
| `grep_files` | regex，每文件和总匹配数上限 | 是 |
| `write_file` | `create_only=True` 拒绝覆盖 | **屏障** |
| `edit_file` | 精确子串替换；0 或 >1 匹配时失败，除非 `replace_all`；兼容 CRLF | **屏障** |
| `shell` | `cwd` 和每次调用 `timeout`（默认 300s；届时仍在运行的命令转入后台）；`background=true` 改为启动后台进程；可选 `description` —— 给用户看的一句话说明，UI 展示、策略忽略 | **屏障** |
| `read_process_output` | 增量读取后台进程输出及状态 | 是 |
| `kill_process` | 杀掉后台进程的整个 process group | **屏障** |

会修改状态的工具默认 `parallel=False`（[执行屏障](tools.md#并发执行与屏障)），避免文件和进程副作用在同一轮
里互相竞态；只读工具保持并发。

会话上次读取或写入某个文件之后，它在磁盘上变了（用户改过、`shell` 里跑了格式化、被人删了），
`write_file` 和 `edit_file` 就拒绝改动，提示重新读取；读过的文件被删除后，即使这次写入是“创建”也拒绝，
直到重新读取确认它已不在。会话从没读过的文件照常写入，所以服务重启、恢复 run 之后不会误报。
检查只比对修改时间和大小，属于尽力检测；它放在会话里（`write_text` / `write_bytes` / `edit_text`），
自定义工具和远程工作区同样生效。它只覆盖一个会话看到的内容：能发现此前的变化，不对其他聊天加锁。

输出在工具层由 `WorkspaceLimits` 限制（传 `limits=WorkspaceLimits(...)`）。所有截断都会在输出中说明。

| 字段 | 默认值 | 限制的是 |
| --- | --- | --- |
| `max_file_read_chars` | `50_000` | 一次读取返回的字符数（用 `start`/`end` 分页） |
| `max_file_read_bytes` | `10_000_000` | 从一个文件读入的字节数；更大的文件只读这么长的开头 |
| `max_shell_output_chars` | `30_000` | 命令 stdout 和 stderr 各自保留的字符数（保留头尾）；也是后台进程一次读取返回的上限 |
| `max_process_buffer_chars` | `1_000_000` | 每个后台进程保留的输出字符数，到它结束并关闭输出一分钟后为止 |
| `max_grep_file_bytes` | `5_000_000` | 超过这个大小的文件，grep 直接跳过 |
| `max_grep_line_chars` | `400` | 每条匹配行保留的字符数 |
| `max_grep_matches` | `100` | 一次 grep 返回的匹配数 |
| `max_list_results` | `500` | 一次列目录返回的条目数 |

shell 执行细节：命令通过系统 shell 运行，默认使用**最小环境**（`PATH`、`HOME`、locale，不传 secrets；
`inherit_env=True` 才继承完整环境，`env=` 可加特定变量）。一条命令最多运行 `shell_timeout` 秒
（`Workspace.local(shell_timeout=300)`；`None` 表示不限），调用时自带 `timeout` 的除外。超时报告 `timed_out=True`，
并连同后代进程一起终止：POSIX 下终止新建的整个 process group，Windows 下终止整棵进程树
（`taskkill /T`）。`shell` 工具请求的是另一种结果 `run(..., on_timeout="background")`：
超时时仍在运行的命令转为[后台进程](#后台进程)继续运行（同一个进程，输出完整保留），结果给出它的
`process_id` 和到此为止的输出（stdout 与 stderr 合并，计为已读）。
命令运行期间，`run(..., on_output=fn)` 会把陆续到达的输出交给 `fn`：stdout 与 stderr 合并、按读到的顺序、
在事件循环上调用，直到 `run` 返回或命令转入后台为止。它只用于展示：会合批（远程主机最多每四分之一秒一次，
一批只保留最新的 16,384 个字符），不保证送达每一段。`shell` 工具把最后 16,384 个字符作为这次调用的
[进度](tools.md#报告进度)上报，Web UI 据此显示运行中命令的最后几行。自定义 session 要实现这两个参数
（它们属于 `WorkspaceSession.run`）；自定义 `ShellExecutor` 仍在超时时终止命令，也不提供实时输出。
前台命令在 shell 退出时也随之结束：如果它启动的进程（`server &`、守护进程）
两秒后仍占着输出，调用会停止读取、终止命令剩下的进程，并在 `stderr` 中注明；长期运行的进程请用
`background=true` 启动。重定向了输出的残留进程（`nohup x >log 2>&1 &`）不受跟踪，会继续运行，
`close()` 之后也不例外。

Windows 下还会保留宿主环境中已有的以下变量：系统路径（`SYSTEMROOT`、`WINDIR`、`SYSTEMDRIVE`）、
命令解释器（`COMSPEC`、`PATHEXT`）、临时目录（`TEMP`、`TMP`）、用户目录与用户名
（`USERPROFILE`、`USERNAME`、`HOMEDRIVE`、`HOMEPATH`、`APPDATA`、`LOCALAPPDATA`）和标准安装目录
（`PROGRAMDATA`、`PROGRAMFILES`、`PROGRAMFILES(X86)`），相当于 POSIX 下的 `HOME`/`USER`。
其中 Winsock 需要 `SYSTEMROOT` 才能加载 provider DLL；缺少它时，
仅创建 socket 就可能报 `WinError 10106`。前台和后台命令遵循相同的环境规则。
API key、代理配置和自定义 CA 变量仍需通过 `env=` 显式传入
（`lovia.http_config.proxy_env()` 会把本机代理写成这些变量）。`lovia web` 会替你传：
设置 → 通用 → 系统代理开着时，命令会拿到 `HTTP(S)_PROXY` 和 `NO_PROXY`——
取已设置的变量，没有就取系统代理——和 lovia 自己的请求走同一条路。
工作区提示词会告诉模型，命令跑在这个最小环境里。

## 后台进程

`shell(command, background=true)` 会把命令作为 **session 拥有的后台进程**启动，并立即返回
process id —— 这是运行 dev server、watcher、长构建/长测试的方式：启动后用后续命令验证它
（用 `curl` 访问 server，用 `read_process_output` 看测试尾部输出）。启动经过与前台命令
**完全相同的策略与审批门禁**；backgrounding 绝不会让判定变松。

语义：

- stdout 和 stderr **合并**后写入每进程的有界缓冲；`read_process_output(process_id)` 返回
  自上次读取以来的新输出，附带状态（`running` / `exited` 及退出码 / `killed`）。一次读取
  最多返回最新的 `max_shell_output_chars` 个字符——更早的未读输出被丢弃，丢弃会在结果中说明。
- 缓冲保留最新的 `max_process_buffer_chars` 个字符。进程结束并关闭输出一分钟后，缓冲缩到模型还没读的那一段，
  所以内存只和正在运行的进程有关，和跑过多少无关。
- 读取永远不会变成错误：轮询一个已退出的进程会报告退出码并排空剩余输出。*未知* id 才会报错，
  错误信息里列出当前存活的 id（没有单独的 list 工具）。
- `kill_process(process_id)` 杀掉整个 process group（包括子进程）并返回最后的输出尾部。
  后台进程没有超时；它们随 session 一起消亡（`close()` 收割所有 process group）。
- 超过超时仍在运行的前台 `shell` 命令也会成为后台进程（见上文）：结果写作
  `moved to background as process <id> (pid …) after 300s: still running…`，后面是到此为止的输出；
  之后的读取、终止和退出通告都与其他后台进程相同。
- 每一轮都有一条临时**状态提醒**（与 todo 重新展示相同的视图注入机制——不落 transcript、
  不累积）：让运行中的进程保持在模型视野里，并持续通告某次退出，直到
  `read_process_output`/`kill_process` 把结果交付给模型为止。于是 dev server 崩溃后
  下一轮就会被注意到，无需轮询。
- 进程是**短暂的**：checkpoint 恢复不会还原它们。重启后 `read_process_output` 会明确说明，
  解法是照 transcript 里的启动命令重跑一次。
- 配置了自定义 `ShellExecutor` 时 `spawn` 会拒绝执行，而不是悄悄绕过其 sandbox
  （executor 的后台支持尚未接入）。

同一套能力也在 session 上供库用法和自定义工具使用：`spawn` / `read_process_output` /
`kill_process`。另有三个不消费任何输出的调用，供模型之外的 UI 使用：

- `background_processes()` 返回被动的状态列表（起止时间、目录、最后一行输出），状态提醒也用它；
- `peek_process_output(process_id, after=0, limit=…)` 按字符偏移量读缓冲的一页：`text`、下一页的
  偏移量 `next`、缓冲里最早的偏移量 `base`，以及 `eof`；
- `stop_process(process_id)` 杀掉整个 process group，但把没读过的输出和退出状态留给模型读。

**session 的生命周期由服务层决定。**默认情况下工作区每次 run 打开新 session、run 结束即关闭——
对一次性的 `Runner.run` 脚本正合适（run 就是整个对话）。持有长对话的服务层应该用
`LocalWorkspace.bind(session)`（或 `.session()` 上下文管理器）绑定一个自管的 session 来拉长作用域：
`lovia web` 给每个**聊天**绑定一个 session（自定义后端也一样），所以某一轮启动的 dev server 在下一条消息到来时仍然活着，
直到聊天被删除或服务停止（Ctrl+C 会收割全部进程；`kill -9` 跳过清理，进程会成为孤儿）。
自定义后端的 session 用同样的方式绑定：`WorkspaceSessionBinding(config, session)`（在 `lovia.workspace.workspace` 中）。
两次运行之间可以用 `session.set_policy(policy)` 改变一个已持有 session 的权限，而不必关闭它。

自定义后端（`lovia.workspace.protocol` 里的 `WorkspaceLike`；实验性：可能在任何版本中变化）和内置后端一样是插件：给它 `name = "workspace"`，再写一个返回
`await setup_workspace(self, ctx)`（`lovia.workspace.workspace.setup_workspace`）的 `setup`，它会打开 session、
设置 `ctx.workspace`，并提供该后端的工具、指令和提醒。`workspace_of(agent)` 返回 Agent 的工作区，
没有则返回 `None`。

工作区根目录下的 virtualenv（优先 `.venv`，也识别 `venv`）会对每条命令**自动激活**：其 bin 目录被前置到
`PATH`、并设置 `VIRTUAL_ENV`，于是 `python`/`pip` 解析到工作区自己的环境，而不是 lovia 运行所在的那个。
检测按命令进行——agent 刚创建的 venv 立即生效——且只在目录里确实有解释器时才激活（仅仅叫 `venv`
的目录不会）。显式传入的 `env={"PATH": ...}` 仍然优先。工作区的 system prompt 片段会告诉模型：安装
Python 包之前先创建 `.venv`，永远不要装进全局环境。

可写 Workspace 的自动指令让临时产物不进项目：放在主机临时目录下、这个工作区专用的文件夹里
（`/tmp/lovia-<uid>/scratch/<根目录的哈希>/`；macOS 在 `$TMPDIR` 下，Windows 在 `%TEMP%\lovia\…`）。
这个文件夹可读，写入权限与根目录相同：根目录写入要审批，这里也要审批；只读工作区没有这个文件夹。
lovia 不删除它，交给系统清理临时目录（Windows 只在开了"存储感知"时才会清）。交付物仍遵循现有仓库布局。

## 命令执行控制

静态命令规则看不到路径，所以 session 还会从每条命令里**词法**提取路径声明：重定向目标算写入，
其余参数（包括 `id_rsa` 这样的裸文件名；命令词本身只在写成路径时才算）算读取。它会把这些路径 ACL
判断和静态命令判断合并，取最严格结果。命令只要提到被 deny 的路径（包括重定向），即使命令本身被 allow，
也会被 deny：`cat id_rsa` 和 `read_file("id_rsa")` 过的是同一条凭据规则。守卫不知道程序通过哪个
*选项*写文件；策略从另一头堵上：带输出样子选项的段永远不会直接放行（见上）。Windows 上反斜杠是路径分隔符，
不是转义符，所以 `C:\data\a.txt` 会按原样判断。

这个门禁是**启发式的，而且只会收紧权限**：它看不到 `python -c` 里的代码或 `$(...)` 命令替换，
漏掉的路径会退回到静态规则。它只能增加限制，不能放宽。本地 shell 仍然以宿主用户身份运行。
真正的强隔离请接入 `ShellExecutor` 这个扩展点（在 `lovia.workspace.protocol` 中；实验性：可能在任何版本中变化），它正是为 OS sandbox 准备的：

```python
class ShellExecutor(Protocol):
    async def run(self, command, *, cwd, env, timeout, policy, root) -> CommandResult: ...
```

Executor 在策略检查和审批完成**之后**运行。它只决定命令**如何执行**，无权决定命令
**是否允许执行**。它可以根据收到的 policy 派生 Seatbelt、bubblewrap 或 Landlock 范围。用法：
`Workspace.local(..., executor=my_sandbox)`。

## 在代码和自定义工具中使用

工作区也可以脱离 Agent 单独使用，所得 Session 与内置工具使用的完全相同：

```python
async with Workspace.local("./project", mode="trusted").session() as ws:
    session = await ws.open()
    content = await session.read_text("hello.txt")
    matches = await session.grep("TODO", glob="*.py")
    result = await session.run("pytest -q")
```

自定义工具可以通过 `ctx.workspace` 访问当前运行的工作区 Session，所有操作仍会经过同一套权限检查：
`read_text` / `read_bytes`（整个文件，或用 `offset=` / `length=` 读其中一段）/ `stat` /
`write_text` / `write_bytes` / `edit_text` / `list_files` /
`grep` / `run` / `spawn` /
`read_process_output` / `peek_process_output` / `kill_process` / `stop_process`，以及
`decide_path(path, write=...)` 和 `decide_command(command)`，供工具在行动前检查。两者都返回
`Verdict`（`action`、`reason`、`scopes`）；文件和命令方法遇到 `deny` 会抛异常，你自己的
`permission` 谓词可以把判定原样返回。
（`Workspace.local(...)` 返回 `LocalWorkspace`，其 `open()` 产出 session；
调用返回类型化结果，是 `lovia.workspace.types` 里普通的 frozen dataclass：读取它们的字段即可，类名可能变化；
`PathRule.ops` 接受 `"read"`/`"write"`。）

接收 `path` 参数的自定义工具，可以用 `path_permission` 套上和内置文件工具同样的检查：工具运行前，
先按策略判定这个路径。`ask` 会带着策略给的理由去问人，`deny` 直接告诉模型、什么都不执行。
`read_file` 读不到的 `~/.ssh/...`，你的工具也发不出去：

```python
from lovia import RunContext, tool
from lovia.workspace import path_permission


@tool(permission=path_permission("read"))
async def send_file(ctx: RunContext, path: str) -> str:
    """把工作区里的文件发给用户。"""
    file = await ctx.workspace.read_bytes(path)
    ...
```

会写这个路径的工具传 `"write"`，两者都传时取最严格的判定。参数名必须是 `path`。

默认每次运行都会打开一个新 session，并在运行结束时关闭；上面的 `.session()` context manager 可以把一个
session 跨运行保持打开（`close_after_run=False`），适合启动成本重要的场景；把它产出的对象
代替工作区放进 `plugins` 即可：`Agent(plugins=[ws])`。

## 远程工作区

工作区可以不在本机：在一个运行中的容器里，或者在一台通过 SSH 访问的主机上。

```python
from lovia.workspace import RemoteHost, Workspace

box = RemoteHost.ssh("box")                    # ~/.ssh/config 里的 Host，或 user@host
api = RemoteHost.docker("my-api", user="dev")  # 运行中的容器

agent = Agent(
    name="coder",
    model="<model>",
    plugins=[Workspace.remote(box, "/srv/project", mode="coding")],
)
...
await box.aclose()
```

`Workspace.remote` 接受和 `Workspace.local` 相同的策略参数，智能体拿到的是同一组工具，决定它们能做什么的也是
同一套规则。变的只是位置：session（策略、路径解析、命令执行）跑在主机上、文件旁边，本机只负责把每次调用转发过去。
所以规则里的 `~` 和绝对路径指的是主机上的路径，符号链接在那边解析，`env=` / `inherit_env=` 说的是主机的环境。
系统提示词也会写明主机名，智能体会直接在上面干活，而不是先尝试 `ssh` 过去。

**主机只需要 `python3` 3.10 或更新版本，别的都不需要。**不用装 lovia，不用 `pip install`，也不往它的磁盘上写
任何东西：每次建立连接时引擎随连接送过去，所以两端运行的永远是同一份代码。要换解释器，写
`RemoteHost.ssh("box", python="/opt/py/bin/python3")`。

- **SSH** 始终是非交互的（`BatchMode`）：先配好密钥或 agent 认证，密码提示只会让连接卡住。端口可以直接写在
  主机后面（`RemoteHost.ssh("user@host:2222")`，v1.6.0 起支持；IPv6 地址这时要加方括号：`[::1]:2222`），密钥、跳板机
  写在 `~/.ssh/config` 里。
- **容器**默认以镜像的默认用户进入，通常是 root；传 `user=`，让智能体写出的文件有合适的属主。另一台机器
  Docker 上的容器加 `ssh=`：`RemoteHost.docker("my-api", ssh="box")` 经 SSH 在 `box` 上执行 `docker exec`，
  本机不需要 Docker。
- **其他**任何能带着标准输入输出执行命令的东西也可以作为主机：
  `RemoteHost("pod", command=("kubectl", "exec", "-i", "pod", "--"))`。如果这条命令会把参数交给一个 shell
  （`ssh` 就是这样），设 `quote=True`。

一个 `RemoteHost` 持有一条连接，上面可以开任意多个 session；建立连接要花一点时间，之后开 session 几乎不花时间。
每次工具调用多一次网络往返。

**连接断开时**，正在进行的操作以 `WorkspaceDisconnectedError` 失败：它的结果未知，也不会替你重试。主机一发现
断线就关闭自己的 session，后台进程随之结束；下一次运行会重新连接并开一个新的 session。取消一次运行会杀掉它正在
等待的命令，和本地一样。

远程策略带不走两样东西，因为它们是 Python 可调用对象，而策略是在主机上判定的：`command_decider`（改用
`command_rules`）和 shell 的 `executor`。自定义工具调用 `ctx.workspace.decide_path(...)`、
`decide_command(...)` 或 `background_processes()` 时，远程 session 返回的是 awaitable：
`inspect.isawaitable` 为真时 `await` 它。

`lovia web` 对远程工作区同样按对话持有 session，也能列出它的后台进程。Files 面板和附件在远程工作区同样可用：
页面通过同一条连接上自己的只读 session 读取主机上的文件；对话的附件则用 `RemoteHost.attachments_list` /
`attachments_put` 复制到主机上——不在根目录里，而是在一个只有主机账号能进入的临时目录。

## 使用建议

- **命令门禁不是 sandbox。** 它是尽力而为的词法门禁；解释器和命令替换可以绕过它。任何安全关键场景
  都需要 `ShellExecutor` 或隔离主机。文档和生成的 system prompt 都会明确说明这一点。
- **`denied_paths` 胜过一切，包括你自己的 `readable=` 授权。** 调试“为什么读不了”前，先看优先级。
- **被取消的 `shell` 调用可能留下半完成状态。** 取消时会杀掉 process group（超时则改为转入后台），但运行级取消如果发生在审批后、
  完成前，就和任何[同步工具取消](tools.md#使用建议)一样：副作用可能仍然发生。恢复时不会再执行它，
  模型会被告知结果未知（见[被打断的调用](tools.md#被打断的调用与-idempotent)）。
- **后台进程随 session 存亡。** `close()` 时被杀掉，checkpoint 恢复也不会还原——用
  `background=true` 启动的 dev server 应当被视为需要重启的东西，而不是会一直活着的东西。
  Session 本身活多久由服务层决定：默认随 Run 存亡；在 `lovia web` 中则随聊天存亡（见上文）。
- **[Skills](skills.md#使用建议) 文件 IO 不受此 ACL 管理**：Skill 目录由插件自行读取，不经过工作区。

## 延伸阅读

- [工具审批](tools.md#工具审批)：`ask` 决策去哪里
- [工具](tools.md)：屏障、截断、错误语义
- 示例：[`19_workspace.py`](../../examples/19_workspace.py)（库用法），
  [`20_workspace_agent.py`](../../examples/20_workspace_agent.py)（coding agent）
