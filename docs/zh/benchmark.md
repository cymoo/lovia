# 评测

我们从 Terminal-Bench 2.1 里选了 20 道题，用同一个模型，让 `lovia web` 的助手、mini-swe-agent、OpenCode 和 Pi 各做三遍。

- **通过率**：60 次里 lovia 通过 50 次，另外三个分别是 54、53 和 49 次。次数不多，这点差距可能只是偶然。
- **费用**：lovia 平均每次比 mini-swe-agent 便宜 39%，但比 OpenCode 贵 52%，比 Pi 贵 38%。

## 结果

| | lovia | mini-swe-agent | OpenCode | Pi |
| --- | --- | --- | --- | --- |
| 通过次数 | 50 / 60 | 54 / 60 | 53 / 60 | 49 / 60 |
| 三次全过的题 | 14 / 20 | 14 / 20 | 16 / 20 | 14 / 20 |
| 平均每次费用 | $0.030 | $0.048 | $0.019 | $0.021 |
| 平均每次模型调用 | 23.4 | 32.3 | 13.1 | 14.3 |
| 输入 token 合计 | 9130 万 | 1.549 亿 | 4460 万 | 5140 万 |
| 输出 token 合计 | 221 万 | 353 万 | 139 万 | 149 万 |
| 平均用时 | 265 秒 | 349 秒 | 214 秒 | 132 秒 |
| 用时中位数 | 104 秒 | 184 秒 | 173 秒 | 76 秒 |
| 超时次数 | 5 | 6 | 0 | 0 |

- **差距是否可靠**：按 20 道题配对做随机化检验，lovia 的通过次数与另外三个都没有显著差异（p 值为 0.38、0.69 和 1.0），费用与三个都有显著差异（p < 0.01）。
- **费用**：按 DeepSeek 2026 年 12 月的非高峰价由 token 用量算出。每百万 token 的价格是：缓存命中的输入 $0.003，其他输入 $0.15，输出（含思考）$0.60。
- **用时**：只供粗略参考。各个 Agent 运行的时段不同，而接口的快慢随时段变化。

## 每道题通过的次数

| 题目 | lovia | mini-swe-agent | OpenCode | Pi |
| --- | --- | --- | --- | --- |
| `adaptive-rejection-sampler` | 3 | 3 | 3 | 3 |
| `cancel-async-tasks` | 2 | 3 | 2 | 2 |
| `configure-git-webserver` | 2 | 2 | 1 | 0 |
| `db-wal-recovery` | 2 | 2 | 3 | 1 |
| `feal-differential-cryptanalysis` | 3 | 3 | 3 | 3 |
| `feal-linear-cryptanalysis` | 3 | 3 | 3 | 3 |
| `git-multibranch` | 3 | 3 | 3 | 3 |
| `large-scale-text-editing` | 0 | 2 | 3 | 2 |
| `llm-inference-batching-scheduler` | 3 | 3 | 3 | 3 |
| `make-doom-for-mips` | 0 | 2 | 1 | 0 |
| `model-extraction-relu-logits` | 2 | 2 | 1 | 2 |
| `modernize-scientific-stack` | 3 | 3 | 3 | 3 |
| `password-recovery` | 3 | 3 | 3 | 3 |
| `path-tracing` | 3 | 3 | 3 | 3 |
| `path-tracing-reverse` | 3 | 3 | 3 | 3 |
| `polyglot-rust-c` | 3 | 3 | 3 | 3 |
| `regex-log` | 3 | 3 | 3 | 3 |
| `sanitize-git-repo` | 3 | 2 | 3 | 3 |
| `sparql-university` | 3 | 3 | 3 | 3 |
| `write-compressor` | 3 | 3 | 3 | 3 |

## lovia 失败在哪里

| 题目 | 失败次数 | 原因 |
| --- | --- | --- |
| `large-scale-text-editing` | 3 | 有两次，宏在样本上已经可用，却一直在想办法提速，直到超时也没有保存脚本。第三次的脚本能得到正确结果，但结尾写成了 `wq`，题目要求的是 `:wq`。 |
| `make-doom-for-mips` | 3 | 三次都用满了 15 分钟。两次画出了游戏的标题画面，但输出里缺少判分要找的一行文字；另一次判分时没有任何输出。 |
| `configure-git-webserver` | 1 | 判分脚本推送了一个网页，Web 服务器却返回 404。 |
| `model-extraction-relu-logits` | 1 | 还原出的矩阵有两行对不上。 |
| `db-wal-recovery` | 1 | 没有先备份就用 SQLite 打开了损坏的数据库，SQLite 随即删掉了本来要恢复的日志。最后的回复如实说明了这一点。 |
| `cancel-async-tasks` | 1 | 判分脚本在程序启动半秒后发出中断，而此时程序还没有任何输出。我们在另一台机器上用同一份代码重做这项检查，结果正常，所以多半是当时测试服务器太慢。OpenCode 和 Pi 各有一次以同样的方式失败，这三次都按失败计。 |

## 评测方法

| | lovia | mini-swe-agent | OpenCode | Pi |
| --- | --- | --- | --- | --- |
| 版本 | 1.5.3 | 3.1.0 | 1.19.6 | 1.12.0 |
| 测试日期（UTC+8） | 2026-12-31 | 2026-12-28 至 29 | 2026-12-29 | 2026-12-29 |

- **模型**：四个 Agent 都用 `deepseek-flash`，推理强度为 high。
- **限制**：只受每道题自带的时限约束。任务和判分都由 Harbor 在同一台 2 核、4 GB 内存的 Linux 服务器上运行，同时跑两道题。
- **选题**：题单在开跑前定好，之后没有换过。每道题最多需要 1 核和 2 GB 内存，时限不超过 30 分钟，而且标准答案在这台服务器上能通过。需要看图、下载大量数据或判分太慢的题没有选；试跑时 lovia 和 mini-swe-agent 每次都能通过的四道题也没有选。剩下的题里，难题全收，共 13 道；中等题按题目给出的专家预计用时，从长到短取 7 道。其中最后一道有几题并列，我们选了安全类的那道。
- **lovia 的配置**：沿用助手平时的提示词和工具，只有三处不同：没有人在场批准命令，所以用信任模式；不能向用户提问；关闭了联网搜索。
- **计数**：上表每个版本的 60 次运行都判了分，也都计入结果。

我们还检查了各个 Agent 执行过的命令，看有没有绕过题目的做法。lovia 和 Pi 各有两次试图读取宿主机的磁盘来找回已删除的数据，都被容器拦下。mini-swe-agent 有一次下载了题目的判分脚本，那次仍然没有通过。

## 这份评测不能说明什么

- 一个模型加 20 道小题，不能代表整个 Terminal-Bench，也不能代表其他模型或日常使用。这些数字不能和官方排行榜直接比较。
- 每道题只跑三次，多过或少过一两次说明不了什么。
- OpenCode 的费用可能略微偏低：它为会话生成标题的调用，可能没有计入它自己的记录。

## 自己跑一遍

脚本在 [`scripts/bench`](https://github.com/cymoo/lovia/tree/main/scripts/bench)。`harbor_agent.py` 开头的注释写明了每个 Agent 的运行方法。设置 `LOVIA_BENCH_WEB=1`，测的就是这里用到的助手。
