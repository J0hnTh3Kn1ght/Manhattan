# manhattan/

The agent itself. The conversation, the model transport, the tool dispatch, the loop that ties them together, and the terminal that shows you all of it.

- [How a turn works](#how-a-turn-works)
- [What the agent can do](#what-the-agent-can-do)
- [Context, and what happens when it fills](#context-and-what-happens-when-it-fills)
- [Slash commands](#slash-commands)
- [Key bindings](#key-bindings)
- [Security model](#security-model)
- [Inside this package](#inside-this-package)

---

## How a turn works

```
your input -> model -> any tool calls? -> run them, append, ask again -> answer
```

That is the entire shape of it. The model gets your message, and if it wants a tool it says so. The loop runs the tool, appends the result to the conversation and asks again. When the model answers without asking for a tool, the turn is over.

A turn is transactional. If it fails partway, or you interrupt it, the conversation is left in a state the server will still accept on the next message. You do not end up with a dangling tool call that poisons everything after it.

Rounds are capped at `agent.max_tool_rounds`, 25 by default. Hit the ceiling and the model is asked once more with no tools available, so it has to answer with what it found rather than loop forever. A single round can hold several calls at once when the model supports that.

The loop is a generator of structured events, and the terminal is a pure consumer of them. That split is deliberate. `manhattan/agent/` never imports anything from `manhattan/cli/`, so the same loop runs behind an editor bridge or a daemon without being rewritten.

Reasoning is never printed. Models like GLM think before they answer, and that text is withheld on purpose. The UI only tells you that reasoning is happening, not what it says.

## What the agent can do

Seven tools, fixed in code, listed in [`security.py`](security.py).

| Tool | Does |
| --- | --- |
| `knowledge_search` | Search Grimoire and your notes |
| `knowledge_read` | Read one document it found |
| `workspace_list` | List files in a project |
| `workspace_search` | Search file contents in a project |
| `workspace_read` | Read a file |
| `workspace_write` | Write a whole file, after you approve the diff |
| `workspace_edit` | Replace exact strings in a file, after you approve the diff |

The five workspace tools are only offered when `agent.workspace_enabled` is on. The two knowledge tools are always offered, because reading documents is harmless and a session with no knowledge server still needs to be told that clearly rather than silently losing the tool.

There is no eighth tool and no configuration that produces one. Names like `bash`, `shell`, `exec`, `git`, `fetch` and `write_file` are listed as explicitly forbidden, so if anyone ever registers one by accident it fails loudly at import instead of quietly working.

What the agent does with a tool it imagines: nothing. The name is checked before dispatch, the model is told the tool is unavailable, and the turn carries on. A hallucinated tool is a non-event rather than a crash.

For how the write path behaves, see [`workspace/`](../workspace/). For what search actually does to your query, see [`knowledge/`](../knowledge/).

## Context, and what happens when it fills

The context window comes from the server, not from config. `llama-server` reports it and the agent believes it, so `CTX_SIZE` in [`config/profiles.conf`](../config/) is the one place it is set.

Token counts before the server reports real usage are estimated from `model.chars_per_token`, which is why that setting is tokenizer-dependent and worth getting right when you switch model families.

Past `agent.context_warn_ratio` of the window, 85% by default, the agent starts trimming tool results from earlier turns out of what the model sees, oldest first. Your messages and the model's answers are never trimmed. Neither is anything in `/history`, which keeps the full text regardless. The idea is that a search result from eight turns ago is usually dead weight, while the conversation is not.

`/context` shows where you are. `/clear` is the blunt instrument and it is fine to use it often.

## Slash commands

These are yours, not the model's. The agent cannot invoke any of them.

| Command | Does |
| --- | --- |
| `/help [command]` | Commands and key bindings |
| `/clear` | Start a fresh conversation |
| `/reset` | Clear and reload the configuration from disk |
| `/retry` | Regenerate the answer to your last message |
| `/undo` | Drop the last message and its answer |
| `/history [n\|save\|load]` | Inspect the session, save a transcript, load a saved one |
| `/model` | Model and sampling parameters |
| `/context` | Context window usage |
| `/tools` | What this session is offering |
| `/knowledge search <query>` | Search the knowledge base yourself |
| `/knowledge read <source> <path>` | Read one document yourself |
| `/config [set\|get\|save]` | Show or change settings |
| `/status` | Backend, knowledge and session status |
| `/hardware` | GPU, VRAM, RAM and CPU readings |
| `/debug [on\|off]` | Tool arguments, timings and token counts |
| `/cmd <command>` | Run a shell command on the host |
| `/exit` | Leave |

`/cmd` is the one that deserves a sentence of its own. It runs on your shell, with your permissions, and it is not a tool. The agent has no route to it and no way to ask for it. The project's "no shell" rule is about what the model can reach, and it was never about limiting you on your own machine.

## Key bindings

| Key | Action |
| --- | --- |
| `Enter` | Send |
| `Alt+Enter`, `Ctrl+J` | New line |
| `Tab` | Complete a command |
| `Up`, `Down` | Previous prompts |
| `Ctrl+C` | Interrupt the turn. Twice at an empty prompt to exit |
| `Ctrl+D` | Exit |

A trailing backslash continues the line, and an open code fence keeps the prompt open, so pasting a snippet does not fire off half of it.

`Ctrl+C` lands immediately rather than at the next token. The transport registers a closer that breaks a blocked socket read, so cancellation does not have to wait for the model to produce something.

## Security model

| | Allowed | Refused |
| --- | --- | --- |
| Model endpoint | loopback only | any other address, checked at startup |
| Knowledge | reading documents | writing, re-indexing, anything that is not a document |
| Workspace | reading and writing text in `projects/`, with approval | anything outside `projects/`, symlinks, secrets, binaries |
| Execution | nothing | shell, subprocess, network, git, any tool not on the list |

Four things hold it up:

- **The endpoint check.** `require_local_endpoint` refuses any scheme but `http` and any host but `127.0.0.1`, `::1` or `localhost`, and it refuses a URL carrying a query or a fragment. It runs before the first request, so a misconfigured endpoint is a startup failure and not a leak.

- **The tool allowlist.** `require_authorized_tool` checks every name against a frozenset before dispatch. Forbidden names get their own distinct error, so an attempt to reach outside the boundary is auditable rather than indistinguishable from a typo.

- **One path resolver.** Every filesystem boundary in the project goes through [`pathguard.py`](../pathguard.py), which refuses traversal, symlinks and control characters. Symlinks are refused outright rather than followed, which is what makes an extension check meaningful. The name you checked is the file that opens.

- **Nothing configurable can widen any of it.** `manhattan/config.py` cannot grant a capability. The strongest thing a setting does is turn writing off, and `agent.workspace_enabled` is deliberately the one value `/config save` will never write to your user file. Handing over a capability should be an edit you made on purpose, not a leftover from a session.

Nothing in `manhattan/`, `knowledge/gateway/` or `workspace/` runs anything either. No `eval`, no `exec`, no `compile`, no `subprocess`, no `pty`, no `ctypes`. The absence is the boundary. There is no sandbox to escape from, because there is nothing to escape into.

## Inside this package

| File | Holds |
| --- | --- |
| [`config.py`](config.py) | Settings, and their precedence from defaults up to `/config set` |
| [`security.py`](security.py) | The boundary. Tool allowlist, forbidden names, loopback check |
| [`__main__.py`](__main__.py) | `python -m manhattan` |

**`agent/`**, the front-end independent core:

| File | Holds |
| --- | --- |
| [`loop.py`](agent/loop.py) | The turn. Model, tools, repeat, answer |
| [`conversation.py`](agent/conversation.py) | Message history, wire format, context accounting and trimming |
| [`model.py`](agent/model.py) | Transport to llama-server's `/v1/chat/completions`, as a stream of deltas |
| [`tools.py`](agent/tools.py) | Authorized dispatch, plus renderer-ready descriptions of each call and result |
| [`prompts.py`](agent/prompts.py) | The system prompts. The security paragraphs here are load-bearing |
| [`events.py`](agent/events.py) | The structured events the loop yields |
| [`cancellation.py`](agent/cancellation.py) | Cooperative cancellation, and the closers that break a blocked read |
| [`errors.py`](agent/errors.py) | Agent errors. `message` is shown, `detail` only in debug |

**`cli/`**, the terminal front-end:

| File | Holds |
| --- | --- |
| [`app.py`](cli/app.py) | The read-eval loop, SIGINT policy and terminal lifetime |
| [`render.py`](cli/render.py) | Rendering, as a pure consumer of agent events |
| [`markdown.py`](cli/markdown.py) | Incremental Markdown splitting, so finished blocks print once and scroll away |
| [`commands.py`](cli/commands.py) | The slash command registry, which is also the source for help and completion |
| [`approval.py`](cli/approval.py) | The write approval prompt |
| [`input.py`](cli/input.py) | Prompt policy. Enter sends, fences and backslashes keep it open |
| [`hardware.py`](cli/hardware.py) | GPU, VRAM, RAM and CPU readings, from `/proc` and `/sys` only |
| [`history.py`](cli/history.py) | Prompt recall and session transcripts, both off by default |
| [`terminal.py`](cli/terminal.py) | Terminal state recovery, including after an exception |

Worth knowing about `hardware.py`: it never shells out. It reads sysfs directly, which is why amdgpu gives you load, VRAM, power and temperature while NVIDIA's proprietary driver gives you nothing and you are left with RAM and CPU. Every reader returns `None` for a missing value and none of them raise.
