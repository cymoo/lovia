# 结构化输出

只在提示词里要求“返回 JSON”并不可靠。设置 `output_type` 后，lovia 会按声明的类型解析并
校验最终答案；失败时按配置尝试修复，仍不合格则明确报错。

如果输出只给人阅读，保持默认 `str` 即可；只有下游代码需要稳定字段、类型或约束时，
才设置 `output_type`。外部副作用不应放在输出校验里，应通过 Tool 执行并单独审批。

```python
from pydantic import BaseModel

from lovia import Agent, Runner


class Brief(BaseModel):
    title: str
    bullets: list[str]


agent = Agent(name="summarizer", model="<model>", output_type=Brief)

result = await Runner.run(agent, "给 Python 开发者总结 lovia。")
print(result.output.title)          # 类型化访问：result.output 是 Brief
```

## 接受哪些类型

任何 lovia 能构建 JSON Schema、并能转换为目标值的类型都可以：

- Pydantic model（能力最强：约束、自定义 validator）
- dataclass 和 `TypedDict`
- 普通类型和容器，如 `list[str]`、`dict[str, int]`、`Literal[...]`、union、
  `int`、`bool` 等
- `str`：默认值，表示自由文本，不做任何解析

运行过程中模型仍然可以调用工具；契约只作用于结束运行的**最终**消息。

## 每次运行覆盖

agent 上的 `output_type` 是默认值；某次运行也可以覆盖：

```python
result = await Runner.run(agent, "返回一份发布 checklist。", output_type=list[str])
```

覆盖项只作用于本次运行；如果没有覆盖，使用 agent 自己声明的 `output_type`。

## 如何向模型提供 Schema

两种策略，每次运行开始时选定一种：

- **原生接口**：provider 在请求里收到 JSON Schema，并由服务端约束（OpenAI 是带
  `strict: true` 的 `response_format`，Anthropic 是 `output_config.format`）。两个条件
  都满足才走这条路：
    - provider 支持：OpenAI 和 Anthropic 的官方 API 支持。兼容端点和网关默认当作不支持，
      除非你给 provider 传 `supports_json_schema=True`。
    - 类型有严格形式（见下）。
- **Prompt fallback**：其余情况下，lovia 在 system prompt 后追加一个
  “Output format” 块，要求模型只回复一个符合 schema 的 JSON 文档。它放在 system
  prompt 中，而不是合成工具里，所以不管上下文长度和工具数量如何，这个要求都能保持可见。

### 原生接口发出的 schema

strict mode 接受的 schema 比 Pydantic 写出来的窄，所以 lovia 发出的是它的严格副本：

- 每个对象都封闭（`additionalProperties: false`），每个字段都必填。有默认值的字段也由
  模型填写。
- `default` 和 strict mode 没有的限制（`ge=`、`le=`、`min_length=`、`max_length=` 等）
  写进字段的描述。

你的类型不变，回复仍按它校验，限制也照常检查。

没有严格形式的类型在任何 provider 上都走 Prompt fallback：

| 没有严格形式 | 例子 |
| --- | --- |
| 根不是对象 | `list[Item]`、`int`、`A \| B` |
| 键事先不知道 | `dict[str, X]` 字段 |
| 没有写类型 | `Any`、不带类型参数的 `list` 或 `dict` |
| 递归 model | `class Node: children: list["Node"]` |
| tuple 或 discriminated union | `tuple[int, str]`、`Field(discriminator=...)` |

想让这类类型走原生接口，就包一层或换个形状：用带 `items: list[Item]` 字段的 model，
用键值对 model 的列表代替 dict。

无论哪种方式，解析都会先宽松、再严格：先尝试原始文本，再剥掉 markdown code fence，
再从周围说明文字中提取第一个平衡的 JSON object/array。之后才按你的类型校验。

## 自动修复

最终消息解析或校验失败时，由 Agent 的 `output_repair` 策略决定后续处理方式：

- **`True`（默认）**：Runner 追加一条包含校验错误的用户提示词，让模型重新生成
  一次。第二次失败才抛异常。
- **`False`**：快速失败，立即抛 `OutputValidationError`。
- **一个 `OutputRepairStrategy`**：你自己的策略：

  ```python
  class PatientRepair:
      def build_prompt(self, exc, attempt):
          if attempt > 3:
              return None            # 放弃：重新抛出错误
          return f"第 {attempt} 次失败：{exc}。只回复 JSON。"

  agent = Agent(..., output_type=Brief, output_repair=PatientRepair())
  ```

  `build_prompt` 接收 `OutputValidationError` 和 1-based 尝试次数；返回 `None`
  表示停止重试。每次修复都会消耗一个正常 turn（计入 `max_turns` 和预算）。

`OutputValidationError` 携带 `raw`（模型实际输出的片段）和 `output_type_name`，
通常足够你只靠日志定位长期不匹配的问题。

## 使用建议

- **`output_type=str` 表示“没有契约”**，不是“校验它是字符串”。此时一切都是字符串，
  修复永远不会触发。
- **schema 越复杂，模型越容易不稳定。** 深层嵌套 union 和开放式
  `dict[str, Any]` 字段会在解析器出问题前就降低模型遵从度。扁平、明确、带字段描述的
  model 最容易通过校验。
- **空回复也会进入修复流程**（因为没有内容可解析）。如果你看到修复循环最后以
  `OutputValidationError` 结束，且 `raw` 为空，请检查 `finish_reason`，通常是
  `max_tokens` 截断，不是模型不听话。

## 延伸阅读

- [Agent](agents.md)：`output_type` 和 `output_repair` 放在哪里
- [Provider 与模型](providers.md)：哪些 provider 走原生接口
- 示例：[`04_structured_output.py`](../../examples/04_structured_output.py)
