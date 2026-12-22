# Subscription analysis

[简体中文](README-zh.md)

Use the June figures from the [README screenshot](../../README.md) to answer
“What share of June cancellations came from Basic?” The model calls
`cancellations` for Basic and Pro, then calculates 108 / (108 + 36) = **75%**.
These two counts are sample data. You can replace the dictionary in
[churn.py](churn.py) with a query to your subscription service.

## Run with a model

From the repository root, use Python 3.10+ and a model that supports tool
calling. The commands below use a POSIX shell. Set the variables in the shell
that runs the scripts. These scripts use the core library and read the
environment directly, without loading a `.env` file.

```bash
pip install -e .
cd examples/subscription_analysis
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
python churn.py
```

For another OpenAI-compatible endpoint, also set `OPENAI_BASE_URL` to its
API base URL. For Anthropic use `ANTHROPIC_API_KEY` and
`LOVIA_MODEL="anthropic:<model-id>"`.
[Model configuration](https://cymoo.github.io/lovia/quickstart/#2-configure-a-model)

Each script below runs the question again and may incur model charges.

| Command | What changes |
| --- | --- |
| [python async_run.py](async_run.py) | Await the complete answer inside an async function. |
| [python stream.py](stream.py) | Print text as it arrives and flag discarded output if the run retries. |

## Try the two web apps

Install the web extra with `pip install "lovia[web]"` in the same environment.
Run one app at a time and open [the chat page](http://127.0.0.1:5683).
Ask the question above. Stop the server with Ctrl+C before switching apps.

- [python app.py](app.py) serves just the analyst with the model you set above.
  Chat history goes to `tmp/analyst.db` in the current directory.
- [python assistant.py](assistant.py) adds the lookup tool to the full local
  assistant. It uses the assistant’s settings in `~/.lovia`. Add a model in
  the browser if prompted. The assistant can edit files and run commands in
  the current directory. Ask it to use `cancellations` for both plans.

## Optional tool check

Run [python check_churn.py](check_churn.py) to verify the data the tool sends
back to the model. This uses scripted model responses and needs no API key.
It checks the lookup results, not the model’s arithmetic.

```text
Basic: 108 cancellations
Pro: 36 cancellations
```
