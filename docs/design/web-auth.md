# lovia web 鉴权：撤掉配对

> 状态：Neo 于 2026-12-16 批准；取代 #919 的浏览器配对（#905）。

结论先行：**撤掉 #919 的配对，回到“loopback 默认免凭据”，顺手补上一个真实存在的洞（跨站请求的 `Origin` 检查）；不做“扩展提供鉴权”，因为“框架给简单实现、高级实现由外部提供”这件事今天已经成立，接缝就是 `create_app(auth=)` / `default_app(auth=)`。** 净删约 2000 行，新增约 150 行。

## 1. 威胁模型与一句话承诺

| 对手 | 默认（loopback、无 token） | `--token` / `LOVIA_WEB_TOKEN` | `auth=` |
| --- | --- | --- | --- |
| 别的机器（网络） | 防：只绑 loopback；非 loopback 无凭据拒绝启动（现状） | 防 | 由嵌入方负责 |
| 浏览器里的别的网站（DNS rebinding、跨站 POST） | 防：`Host` 检查（现状）+ **`Origin` 检查（新增）** | 防：cookie 是 `SameSite=Strict` | 由嵌入方负责 |
| 同机的其他系统用户 | **不防**（loopback 端口谁都能连） | 防；共享机器请用环境变量而不是 `--token`（argv 在 `ps` 里对所有用户可见） | 由嵌入方负责 |
| 同一系统用户的程序，含 agent 自己的 shell | **不防** | **不防**（argv、`/proc/<pid>/environ`、浏览器 cookie 库都读得到） | **不防** |

文档里的一句话承诺（`docs/*/web-security.md` 开头）：

> lovia web 的鉴权挡的是别的网站、别的机器，加上 token 后还挡同机的其他用户；它不隔离与你同一系统用户运行的程序，agent 自己的命令也在其中。要把 agent 和控制面隔开，用 Docker 或远程 workspace。

审批卡片、权限模式仍然是“防 agent 误操作”的产品功能，不是安全边界，文档里要这样写，不再暗示别的。这与 Jupyter、code-server、OpenCode 的立场一致。

## 2. 改完后的鉴权面

四种模式，全部是现有的，没有新概念：

- **loopback 默认**：浏览器直接打开 `http://127.0.0.1:5683`，任何浏览器都行，不弹任何东西。脚本和 `curl` 不带凭据即可调用。`ctx.api` 不带头（`Extensions(token=None)`，即 #919 之前的行为）。
- **token**（`create_app(token=)`、`--token`、`LOVIA_WEB_TOKEN`，非 loopback 时自动生成并打印）：不变。浏览器走 `/?token=...` 链接或 401 后的输入框，存 `lovia_token` cookie；脚本和 `ctx.api` 发 `Authorization: Bearer`。
- **自定义 `auth=`**：不变。一个 FastAPI dependency 整体替换内置检查，配 `ChatUI(login_url=)`。`~/repo/lovia-multiuser` 就是这么用的（`FormAuth`、`ProxyHeaderAuth`、每租户 `auth=_dispatched`），已核实。
- **desktop**：不变，仍然等于“既无 token 也无 auth”（`deps.desktop = guard is None`）。撤掉配对后浏览器测试不再需要预置配对才能开 desktop 动作。

逐项：

- **`lovia.fetch`**：保留，仍是扩展页面脚本的推荐入口，但只做两件事：加挂载前缀、把 401 交给页面处理。不再读 `localStorage`、不再加 `Authorization`，`ownUrl` 的同源限制一并删掉（它只为防配对密钥外泄而存在）。
- **Host 检查（DNS rebinding）**：`_Serving.check_host` 原样保留。
- **`Origin` 检查（新增，本次唯一的新代码）**：无 guard 的 loopback 应用上，请求带了 `Origin` 且它既不等于请求自己的 `Host`、主机名也不在 `allowed_hosts` / `cors_origins` 里，就 403 `local_origin_required`。放在 `check_host` 旁边，约 20 行，`auth.py` 已有 `host_name` 可复用。
  - 为什么要加：我 grep 过，除了 `pairing.py`，无 guard 路径上没有任何 `Origin` 检查。也就是 #919 之前，任何网站都能对 `127.0.0.1:5683` 发不触发预检的请求（无 body 的 POST，如停止运行、立即执行定时任务；multipart 上传），`Host` 是对的所以放行。配对顺带堵住了它，撤配对会重新打开，所以必须补。
  - 它同时挡住本机其他端口上的页面（`localhost:3000` 的 `Origin` 端口不同），这是 #919 用“cookie 只读白名单”换来的那点保护，现在零密钥、零 UX 成本拿到。读取本来就被同源策略挡着（不发 CORS 头）。
  - `curl`、脚本、`ctx.api` 不带 `Origin`，不受影响。
  - 未核实：是否存在带副作用的 GET 路由（跨站 `<img>` 的 GET 不带 `Origin`）。实现时扫一遍路由表确认。
- **cookie**：默认模式没有 cookie。token 模式的 `lovia_token` 不变。`lovia_session_<port>` 消失。

## 3. #919 里删什么、留什么

**删除**

- `lovia/web/pairing.py` 整个文件（396 行）、`/auth/pair`、`/api/pairing/code`、`features.pairing`、错误码 `pairing_required`、`_Serving.pairing`、`_greet`、`RouterDeps.pairing`。
- 页面：未配对整屏、`pairFromURL`、`pairingSecret` 系列、设置里的“配对另一个浏览器”、相关样式和中英文案。
- 自动打开浏览器、`--no-open`、`LOVIA_WEB_NO_OPEN`、`_uvicorn.Server` 的 `on_start`。#919 之前 lovia 不开浏览器，“启动即打开”如果想要是另一个独立的 UX 决定，不捆在这次里。
- `ctx.api` 的进程内 `extension_token`。
- 基线里的 `~/.lovia/web-pairings-*`，以及 `builder._home_secrets` 里对应那行。
- `tests/web/test_pairing.py`、`tests/web/browser/test_pairing.py`、`tests/web/js/pairing_request.test.mjs`，以及浏览器测试 harness、`scripts/web_ui_screenshot.py`（#924 刚按配对改过）、bench/verify 脚本里预置配对和 `--no-open` 的部分。

**保留**

- **浏览器 profile 的基线拒绝**（`rules.py` 里 Chrome/Firefox/Safari 等路径）。它本身就是合理的凭据库规则，和 `~/.ssh` 同类，零 UX 成本；只把 reason 改成不提配对。
- `lovia.fetch` 作为扩展的统一入口（见上）。
- GuardedRoute“鉴权先于读 body”：`lovia/web/api/routing.py` 不在 #919 的改动里（已核实），原样不动。
- 磁盘上已有的 `~/.lovia/web-pairings-*.json`：不写清理代码，里面只有摘要，升级说明里说可以删。浏览器里残留的 `lovia.pairing:*` 和旧 cookie 同理，无害。

**升级说明**（`docs/*/upgrading.md`，替换 #919 那四行）

- 用户：本机地址在任何浏览器直接打开，不再配对；`--no-open` / `LOVIA_WEB_NO_OPEN` 已移除（脚本里带着会报未知参数）；`~/.lovia/web-pairings-*.json` 可删。
- 脚本：本机无 token 时不再需要凭据，`401 pairing_required` 不会再出现；设了 `LOVIA_WEB_TOKEN` 的照旧。
- 反向代理且未设 token：若代理不转发公网 `Host`（nginx 默认），浏览器的写请求会因 `Origin` 被 403，按提示加 `--allowed-host NAME`（#919 下配对也已要求这一点）。
- 扩展作者：`lovia.fetch` 继续可用，裸 `fetch('/api/…')` 在默认模式下重新可用；`lovia.fetch('//other.host/…')` 不再抛错；`ctx.api` 无变化。
- 嵌入方（`create_app` / `serve()`）：`serve(app)` 在 loopback 不再配对、不再开浏览器；`token=` / `auth=` 无变化。

## 4. “扩展提供鉴权”：不建议

方向是对的，但它已经实现了，只是接缝不叫 Extension：

- **高级鉴权今天就是外部提供的**。`create_app(auth=)` 和 `default_app(auth=)`（`lovia/web/default.py:86`，已核实）接受任意 dependency；想给默认应用加 OAuth，就是一个五行的模块加 `lovia web --app mymod:app`。lovia-multiuser 证明这条路够用。按“十行 recipe 能解决就不建抽象”，这里不该再建。
- **Extension 包不是放鉴权的好地方**，原因按分量排：
  1. 它解决不了 #905。扩展和 agent 同一系统用户，装在 `~/.lovia/extensions`（基线拒绝 agent 工具读写，但和其它启发式一样可绕过）。它能加的只有“网络/多用户登录”，而那正是 `auth=` 的活。
  2. 接缝成本高。`ctx.api` 自己要过这道 guard，进程内 token 又回来了；登录需要公开路由，而今天 `Extension.router` 全在 guard 后面，得加字段；两个扩展都提供鉴权谁赢；`desktop` 和配置写接口的本机检查都挂在 `guard is None` 上。
  3. 失败语义没有好答案。今天扩展加载失败是“列在设置里、服务照常”，对鉴权来说这是 fail-open；改成 fail-closed，坏掉的鉴权扩展会把人锁在卸载它的那个设置页外面。
  4. 目录里一键安装、可更新的包去掌管入口，供应链面比收益大。
- **什么情况下值得做**：出现了具体需求，即有人要在默认 `lovia web` 上做登录，而反向代理和 `--app` 五行模块都不合适。到那时形状也不该是 `Extension.auth` 自动发现，而是操作者启动时显式指名、加载失败即拒绝启动的一个参数，例如 `lovia web --auth pkg.module:dependency`（约 15 行，直接接到现有 `auth=`）；扩展包可以导出这样一个 dependency 供它指向。现在不加。

## 5. 以后可以单独开 issue 的加固（不在本次）

- **基线规则：拒绝指向 lovia 自己端口的 shell 命令**。能挡住随手一条 `curl localhost:5683/api/...`（多半来自提示注入），拒绝理由还能告诉模型“这是控制面”。局限：`CommandRule` 是词前缀匹配，端口是运行时才知道的，需要一种按命令文本匹配的规则并把端口从 web 层传进 policy；`python -c`、换个写法都能绕。建议：能在 30 行内落在现有规则机制里就做，否则不做。是否支持文本匹配规则未核实。
- **shell 命令的可选 OS 沙箱**（macOS Seatbelt、Linux bwrap/Landlock）：禁掉到 lovia 端口的 loopback 和密钥路径，这才是真边界。局限：Windows 没有对应物；`sandbox-exec` 已标记废弃；full access 模式与它矛盾；只罩 shell，MCP 服务器和扩展代码在外面；维护成本不小。今天要真隔离，答案是已有的 Docker / 远程 workspace。

## 6. 测试、规模、放弃的方案

**测试**

- `tests/web/test_auth.py`：无 guard loopback 上，`Origin` 等于 `Host` 放行；别的站点、本机别的端口 403；不带 `Origin`（curl）放行；`allowed_hosts` / `cors_origins` 里的放行；有 token 或 `auth=` 的应用不做此检查；403 发生在读 body 之前。
- 回归：无 token 时 `ctx.api` 可调用（`test_extensions.py`、`test_dev_extension.py` 改回）；`features` 里没有 `pairing`；`--no-open` 不再是参数（`test_web_cli.py`）；基线仍拒绝浏览器 profile、不再提 `web-pairings`（`tests/workspace/test_policy.py`）。
- 浏览器测试只跑受影响的：harness 去掉预置配对后跑 settings、sidebar 两三个文件确认页面直接可用，desktop 动作仍在。

**规模**：以 `git revert ab6e95ff` 为底（要处理与 #923、#924 的冲突），再把浏览器 profile 拒绝、新 `Origin` 检查和文档加回去。约 55 个文件，删约 2200 行、加约 200 行（代码约 40、测试约 80、中英文档约 80）。一个 PR，`fix(web)!:`，patch 版本。

**放弃的方案**

- 保留配对但做成可选开关：多一个要解释的概念，仍挡不住认真的模型。
- loopback 也默认生成 token（Jupyter 式）：每次启动都要带链接，UX 成本和配对同级，对同用户 agent 同样无效；需要的人已有 `LOVIA_WEB_TOKEN`。
- 审批/切换权限模式另设口令或二次确认：又一个概念；口令存哪 agent 都读得到。
- token 模式改 HttpOnly cookie（加一个换 cookie 的端点）：防的是页面内 XSS，不在这次的威胁模型里，且新增路由。
- token 模式也加 `Origin` 检查（挡本机其它端口页面借 cookie 发请求）：nginx 默认 `Host` 的现有 token 部署会被打断；记为已知局限。
- 把打印链接从 `/?token=` 改成 `/#token=`（不进访问日志）：有道理且只有几行，但和撤配对无关，可另开小 issue。
- `Extension.auth` 字段：见第 4 节。
