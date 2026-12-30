# Benchmark

We ran the assistant behind `lovia web`, mini-swe-agent, OpenCode and Pi on the
same 20 tasks from Terminal-Bench 2.1, three times each, with the same model.

- **Passes.** lovia passed 50 of 60 runs, against 54, 53 and 49 for the others.
  With this few runs, those gaps could be chance.
- **Cost.** A lovia run cost 39% less than mini-swe-agent, but 52% more than
  OpenCode and 38% more than Pi.

## Results

| | lovia | mini-swe-agent | OpenCode | Pi |
| --- | --- | --- | --- | --- |
| Runs passed | 50 / 60 | 54 / 60 | 53 / 60 | 49 / 60 |
| Tasks passed all three times | 14 / 20 | 14 / 20 | 16 / 20 | 14 / 20 |
| Cost per run | $0.030 | $0.048 | $0.019 | $0.021 |
| Model calls per run | 23.4 | 32.3 | 13.1 | 14.3 |
| Input tokens, all runs | 91.3M | 154.9M | 44.6M | 51.4M |
| Output tokens, all runs | 2.21M | 3.53M | 1.39M | 1.49M |
| Time per run, mean | 265 s | 349 s | 214 s | 132 s |
| Time per run, median | 104 s | 184 s | 173 s | 76 s |
| Runs that hit the time limit | 5 | 6 | 0 | 0 |

- **How sure the gaps are.** In a paired randomization test over the 20 tasks,
  lovia's pass count does not differ significantly from any of the others
  (p = 0.38, 0.69 and 1.0). Its cost differs from all three (p < 0.01).
- **Cost** is token usage at DeepSeek's off-peak prices in December 2026. Per
  million tokens that is $0.003 for cached input, $0.15 for other input and
  $0.60 for output, which includes reasoning.
- **Time** is a rough guide only. The agents ran at different hours, and the
  API's speed varies through the day.

## Passes by task

| Task | lovia | mini-swe-agent | OpenCode | Pi |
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

## Where lovia failed

| Task | Failures | What happened |
| --- | --- | --- |
| `large-scale-text-editing` | 3 | Two runs had macros that worked on a sample, kept trying to make them faster, and ran out of time without saving the script. The third script produced the right output but ended with `wq` where the task asks for `:wq`. |
| `make-doom-for-mips` | 3 | All three hit the 15-minute limit. Two drew the game's title screen but lacked a line of text the grader looks for. In the third, the graded run printed nothing. |
| `configure-git-webserver` | 1 | The grader pushed a page, and the web server answered 404. |
| `model-extraction-relu-logits` | 1 | Two rows of the recovered matrix did not match. |
| `db-wal-recovery` | 1 | The agent opened the damaged database with SQLite before making a copy, and SQLite deleted the log it was meant to recover. The final reply said so. |
| `cancel-async-tasks` | 1 | The grader interrupts the program after half a second, and nothing had been printed by then. The same code worked when we replayed the check on another machine, so a slow test server is the likely cause. One OpenCode run and one Pi run failed in the same way. All three count as failures. |

## How it was run

| | lovia | mini-swe-agent | OpenCode | Pi |
| --- | --- | --- | --- | --- |
| Version | 1.5.3 | 3.1.0 | 1.19.6 | 1.12.0 |
| Test date (UTC+8) | Dec 31, 2026 | Dec 28–29, 2026 | Dec 29, 2026 | Dec 29, 2026 |

- **Model.** All four used `deepseek-flash` with high reasoning effort.
- **Limits.** Only each task's own time limit applied. Harbor ran the tasks and
  the graders on one Linux server with 2 cores and 4 GB of memory, two tasks at a time.
- **Tasks.** We fixed the list before the first run and replaced none. Each task
  needs at most 1 core and 2 GB of memory and has a time limit of 30 minutes or
  less, and its reference solution passed on this server. We left out tasks that
  need image input, large downloads or very slow grading, and four that lovia
  and mini-swe-agent always passed in a trial. The list holds every remaining
  task rated hard (13), then the 7 medium ones with the longest expert time
  estimates. One of those 7 tied with others, and we picked it to cover security.
- **lovia's setup.** The assistant had its usual prompt and tools, with three
  changes. It ran in trusted mode because nobody was there to approve commands,
  could not ask questions, and had web search off.
- **Counting.** All 60 runs of each version above were graded, and all of them count.

We also searched every agent's commands for attempts to get around a task. Two
lovia runs and two Pi runs tried to read the host's disk to recover deleted
data, and the container blocked them. One mini-swe-agent run downloaded its
task's grading script and still failed.

## What this does not show

- One model and 20 small tasks cannot stand for all of Terminal-Bench, for other
  models or for everyday use. These numbers are not comparable with the official
  leaderboard.
- With three runs per task, one or two passes either way mean little.
- OpenCode's cost may be slightly low. The calls it makes to title a session may
  be missing from its own records.

## Run it yourself

The scripts are in [`scripts/bench`](https://github.com/cymoo/lovia/tree/main/scripts/bench).
The comment at the top of `harbor_agent.py` explains how to run each agent. Set
`LOVIA_BENCH_WEB=1` to test the assistant used here.
