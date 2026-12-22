# 订阅用户流失分析

[English](README.md)

用 [README 截图](../../README-zh.md)里的 6 月数据回答「6 月流失的用户中，基础版用户占多少？」
模型调用 `cancellations` 分别查询 Basic（基础版）和 Pro（专业版），再计算
108 ÷ (108 + 36) = **75%**。[churn.py](churn.py) 里的两个数字是示例数据，接入业务系统时可以把字典查询换成服务调用。

## 连接模型

从仓库根目录开始，使用 Python 3.10 或更新版本，选择支持工具调用的模型。
下面的命令适用于 POSIX shell。请在运行脚本的终端设置环境变量，这组示例直接读取环境变量，不会自动加载 `.env`。

```bash
pip install -e .
cd examples/subscription_analysis
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
python churn.py
```

使用其他兼容 OpenAI 的服务时，还要将 `OPENAI_BASE_URL` 设为 API 根地址。
使用 Anthropic 时，改用 `ANTHROPIC_API_KEY` 和 `LOVIA_MODEL="anthropic:<model-id>"`。
[查看模型配置](https://cymoo.github.io/lovia/zh/quickstart/#2-配置模型)

以下脚本会再次向模型提问，可能产生调用费用。

| 命令 | 运行方式 |
| --- | --- |
| [python async_run.py](async_run.py) | 在异步函数里等待完整回答。 |
| [python stream.py](stream.py) | 逐段打印回答。重试导致部分输出作废时，会提示忽略之前的内容。 |

## 试用两种 Web 应用

在同一个环境中运行 `pip install "lovia[web]"`。任选一个脚本运行，打开[聊天页面](http://127.0.0.1:5683)，
试着问开头的问题。切换应用前，按 Ctrl+C 停止上一个服务。

- [python app.py](app.py) 只托管分析 Agent，沿用上面配置的模型。聊天记录保存在当前目录下的 `tmp/analyst.db`。
- [python assistant.py](assistant.py) 把查询工具加到完整的本地助手中。助手使用 `~/.lovia` 中的设置，
  如有提示，请在浏览器里添加模型。助手可以在当前目录编辑文件和运行命令。提问时可以指定用 `cancellations` 查询两个套餐。

## 可选的工具检查

运行 [python check_churn.py](check_churn.py) 验证工具返回给模型的数据。脚本用预设响应模拟模型，无需 API 密钥。
这一步检查两个套餐的查询结果，模型的计算能力需另行评估。

```text
Basic: 108 cancellations
Pro: 36 cancellations
```
