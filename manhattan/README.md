# manhattan/

The agent itself. The conversation, the model transport, the tool dispatch, the loop that ties them together, and the terminal that shows you all of it.

- [How a turn works](#how-a-turn-works)
- [What the agent can do](#what-the-agent-can-do)
- [Context, and what happens when it fills](#context-and-what-happens-when-it-fills)
- [Slash commands](#slash-commands)
- [Key bindings](#key-bindings)
- [Security model](#security-model)
- [Where the code is](#where-the-code-is)

---

## How a turn works

```
your input -> model -> any tool calls? -> run them, append, ask again -> answer
```

That is the entire shape of it. If the model wants a tool, the loop runs it, appends the result and asks again. When it answers without asking for one, the turn is over.

A turn is transactional. If it fails partway, or you interrupt it, the conversation is left in a state the server will still accept on your next message.

Two things keep a turn from running forever:

- **A ceiling on rounds.** `agent.max_tool_rounds`, 25 by default. Hit it and the model is asked once more with no tools, so it has to answer with what it found.

- **A check for repeats.** A call the model already made in this turn is not run again. It quietly gets the same result back. After two rounds in a row with nothing new, the tools are taken away and the model has to answer. Changing any argument makes it a new call, and a new write attempt, saved or not, lets it read the files again.

Reasoning is never printed. Models like GLM think before they answer, and the UI only tells you that it is happening.

## What the agent can do

Seven tools, fixed in code, listed in [`security.py`](security.py).

| Tool | Does |
| --- | --- |
| `knowledge_search` | Search Grimoire and your notes |
| `knowledge_read` | Read one document it found |
| `workspace_list` | List files in a project, or in one of its folders |
| `workspace_search` | Search file contents in a project |
| `workspace_read` | Read a file, or a range of its lines |
| `workspace_write` | Write a whole file, after you approve the diff |
| `workspace_edit` | Replace exact strings in a file, after you approve the diff |

The workspace tools are only offered when `agent.workspace_enabled` is on. The knowledge tools are always there, so without a knowledge server the model gets a clear error instead of silently losing the tool.

There is no eighth tool and no setting that adds one. If the model makes one up, it is told the tool is unavailable and the turn carries on.

For how writing works, see [`workspace/`](../workspace/). For what search does to your query, see [`knowledge/`](../knowledge/).

## Context, and what happens when it fills

The context window comes from the server, not from the agent's config. By default the launcher picks it from your hardware. `CTX_SIZE` in [`config/profiles.conf`](../config/) is the one place to set it yourself. One tool result can take up to an eighth of the window, so a bigger window also means longer reads and searches.

Until the server reports real usage, tokens are estimated from `model.chars_per_token`. That number depends on the tokenizer, so check it when you switch model families.

Past 85% of the window (`agent.context_warn_ratio`), the agent starts hiding tool results from earlier turns from the model, oldest first. Your messages and the model's answers always stay, and `/history` keeps the full text. A search result from eight turns ago is usually dead weight. The conversation is not.

After that the server has to read the whole conversation again, which can take minutes when the model does not fit in VRAM. The status line shows how much it has read and for how long.

If a single turn fills the window by itself, the agent stops calling tools and answers with what it has.

`/context` shows where you are. `/clear` is the blunt instrument, and it is fine to use it often.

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

`/cmd` runs on your shell, with your permissions. It is not a tool, and the agent has no way to reach it or ask for it.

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

## Security model

| | Allowed | Refused |
| --- | --- | --- |
| Model endpoint | loopback only | any other address, checked at startup |
| Knowledge | reading documents | writing, re-indexing, anything that is not a document |
| Workspace | reading and writing text in `projects/`, with approval | anything outside `projects/`, symlinks, secrets, binaries |
| Execution | nothing | shell, subprocess, network, git, any tool not on the list |

What holds it up:

- **The endpoint check.** Anything but plain `http` to `127.0.0.1`, `::1` or `localhost` is refused before the first request. A wrong endpoint is a startup failure and not a leak. Requests also ignore any proxy set in your environment, so the conversation does not leave the machine that way either.

- **The tool allowlist.** Every name is checked before dispatch. Names like `bash`, `exec` and `git` are explicitly forbidden, so registering one by accident fails at import.

- **One path resolver.** Every path the agent asks for goes through [`pathguard.py`](../pathguard.py), which refuses traversal and symlinks. The name that was checked is the file that opens.

- **No setting goes past this list.** The most one can do is turn the workspace tools on or off, and only by editing the file. `/config set` cannot touch `agent.workspace_enabled` and `/config save` never saves it as on.

- **Nothing the agent can reach runs anything.** The only code here that starts a process is `/cmd`, and only you can type that. There is no sandbox to escape from, because there is nothing to escape into.

## Where the code is

`agent/` is the core and `cli/` is the terminal. The core yields structured events and the terminal only draws them. `agent/` never imports from `cli/`, so the same loop could run behind an editor or a daemon.

If you are reading for the first time, start with [`loop.py`](agent/loop.py) for the turn and [`security.py`](security.py) for the boundary. The file by file list is in [`docs/project-layout.md`](../docs/project-layout.md#manhattan).
