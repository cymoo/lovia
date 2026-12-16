---
name: write-lovia-extension
description: >
  Create, test, or modify an installable lovia web extension: sidebar pages,
  tools for the assistant, skills, approval reviewers, chat-app bridges.
  Use when asked to write, make or fix a lovia web extension or plugin.
  为 lovia web 编写、测试或修改可安装的扩展（插件）。
---

# Write a lovia web extension

An extension is a Python package with one entry point in the
`lovia.web.extensions` group. `lovia web` imports it at start and calls its
function with an `ExtensionContext`; the `Extension` it returns adds pages,
tools, routes, skills. It runs in lovia's process, unsandboxed.

## Never

- Install, update, remove or restart extensions yourself: no
  `/api/extensions` calls, no Settings clicks, no `pip install` or `uv pip`
  into the environment lovia runs in, no files written into
  `~/.lovia/extensions` or `~/.lovia/dev-extensions` (your tools are denied
  there anyway). The person installs what you hand over.
- Test against the server you run in, or read its `config.json`, token,
  extension data or browser credentials. Tests run their own offline server.
- Message real people to test a chat-app bridge.
- Take a shell that reaches a local lovia server as permission to use it.

## 1. Check what you are building on

- Call `lovia_status`: the lovia version that serves you, this chat's
  workspace and permission mode.
- Run `lovia web contract` (or `python -m lovia.web contract` with the Python
  that has lovia). Its JSON is the source of truth for names: `extensions`
  (`fields` of `Extension`, `context` members, `entry_point`, `testing`,
  `bridge`), `api.members` of the page's `window.lovia`, `tokens` (`--lv-`
  CSS variables). If its `version` differs from `lovia_status`'s, the shell
  has another lovia: find the one that serves you, or say what you used.
- Is an extension needed? A page script in an app the person builds is
  `ChatUI(scripts=)`; tools any client can use are an MCP server, which
  Settings → MCP adds without code. Offer the smaller thing when it fits.
- The workspace must be writable and able to run tests. If it isn't, give
  the files' content and say plainly what was not run; don't change modes.

## 2. Start the project

- New: `lovia web init-extension <dir>` (or `init-extension . --id <id>` in
  an empty directory). The id is lowercase letters and digits joined by
  single `-`, not starting with `lovia`. It writes a tool, a route, a page,
  a test, `lovia.d.ts` and a README, and prints the test command with the
  right Python: use that command.
- Existing: read its `pyproject.toml`, entry point, README and tests first;
  never overwrite them.
- Work in the workspace, never in an installed copy. Keep only the fields you
  need; prefer the standard library and what lovia already brings.

## 3. Read the reference you need

With `read_skill_file`, one or two of:

| File | When |
| --- | --- |
| `references/extension.md` | the Python side: entry point, `customize` and tools, `ctx`, data, skills, reviewers, bridges |
| `references/page.md` | a page in the sidebar: `registerView`, `lovia.fetch`, styles |
| `references/testing.md` | tests with `serve_extension`, the wheel, handing it over |

## 4. Verify

Test what the extension does, offline, with `serve_extension` and a scripted
model: a real tool call and its effect over HTTP; a restart on the same
`root` when it keeps data; the page's files answering 200 when it has a page.
If a wheel builder is there, build the wheel and list its contents. Never
install it to check it. Report separately what passed from source, what the
wheel check showed, and what a browser showed, and name what you did not run.

## 5. Hand over

Give the person, in a few lines:

- the project's absolute path (or the wheel's), and on which machine it is
  when your workspace is remote: Settings installs paths on the machine
  `lovia web` runs on;
- what the tests covered and what was not run;
- the lovia it needs (the `host` extra) and any new dependency;
- next steps for them: Settings → Extensions → install that path or wheel,
  then restart; to try it first, `lovia web --dev-extension <path> --reload`
  (it uses their models, so they run it, not you).

The full author guide is https://cymoo.github.io/lovia/web-writing-extensions/
(it may describe a newer lovia than the installed one: the contract wins).
