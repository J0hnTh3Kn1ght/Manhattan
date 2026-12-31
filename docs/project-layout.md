# Project layout

Every directory and every file, and what each one is responsible for. If you are trying to work out where a change belongs, this is the page.

- [The tree](#the-tree)
- [Root files](#root-files)
- [manhattan/](#manhattan)
- [knowledge/](#knowledge)
- [workspace/](#workspace)
- [config/](#config)
- [scripts/](#scripts)
- [projects/ and docs/](#projects-and-docs)
- [Tests](#tests)
- [What setup creates](#what-setup-creates)
- [How the layers depend on each other](#how-the-layers-depend-on-each-other)
- [Conventions](#conventions)

---

## The tree

```
manhattan/              the agent and the terminal
  agent/                front-end independent core
  cli/                  the terminal front-end
  config.py             settings and their precedence
  security.py           the boundary
knowledge/              the knowledge base
  gateway/              read-only access to Grimoire and your notes
  <source>/             your own documents, one folder per topic
  tools.py              the two knowledge tool schemas
workspace/              the approved write path into projects/
pathguard.py            shared path validation
config/                 agent and server settings, pinned commits
scripts/                setup, servers and tool launchers
  lib/                  shared shell presentation
projects/               folders the agent may work on
docs/                   this page, and the images the README uses
```

## Root files

| File | Is |
| --- | --- |
| `pathguard.py` | The single path resolver every filesystem boundary goes through. Refuses traversal, control characters and symlinks. Also owns the state directory everything writes under |
| `pyproject.toml` | Dependencies and packaging |
| `LICENSE` | MIT |
| `README.md` | What the project is, and where to read the rest |

`pathguard.py` sitting at the root rather than inside a package is on purpose. Three independent boundaries use it, `knowledge/gateway/`, `workspace/` and the CLI, and none of them should have to import another to get a safe path.

Symlinks are refused outright rather than resolved and then checked. That is what makes an extension check meaningful anywhere else in the codebase, because the name that was checked is guaranteed to be the file that opens.

## manhattan/

The agent, and the terminal that shows it to you. Read [`manhattan/README.md`](../manhattan/) for how a turn behaves.

| File | Holds |
| --- | --- |
| `config.py` | Settings. Dataclass defaults, then TOML, then environment, then `/config set` |
| `security.py` | The boundary. Tool allowlist, forbidden names, the loopback endpoint check |
| `__main__.py` | `python -m manhattan` |

**`agent/`**, which never imports terminal code:

| File | Holds |
| --- | --- |
| `loop.py` | The turn. Input, model, tool calls, repeat, answer. A generator of events, and transactional on failure or cancellation |
| `conversation.py` | Message history, the OpenAI-compatible wire format, context accounting and the trimming of old tool results |
| `model.py` | Transport to llama-server's `/v1/chat/completions`, turning a request into a stream of deltas |
| `tools.py` | Authorized dispatch. Also builds the renderer-ready description of each call and result, and the uniform failures a model can recover from |
| `prompts.py` | The system prompts. The security paragraphs are always sent, and the per-tool sections appear only when the session offers that family |
| `events.py` | The structured events the loop yields and a front-end consumes |
| `cancellation.py` | A flag checked at every safe point, plus closers the transport registers so a blocked socket read breaks immediately |
| `errors.py` | Agent errors. `message` is shown to you, `detail` only in debug mode |

**`cli/`**, the terminal front-end:

| File | Holds |
| --- | --- |
| `app.py` | The read-eval loop, SIGINT policy and terminal lifetime |
| `render.py` | Rendering. A pure consumer of agent events, with finished Markdown printed once and only the unfinished tail live |
| `markdown.py` | Incremental block splitting. Text accumulates until a safe boundary, which is a blank line outside a fence or a fence closing |
| `commands.py` | The slash command registry, which is the single source for help, completion and parsing |
| `approval.py` | The write approval prompt |
| `input.py` | Prompt policy on top of prompt_toolkit. Enter sends, a trailing backslash continues, an open fence keeps the prompt open |
| `hardware.py` | GPU, VRAM, RAM and CPU readings from `/proc` and `/sys`, never a subprocess |
| `history.py` | Prompt recall and session transcripts, both off by default |
| `terminal.py` | Terminal state recovery, including after an exception thrown mid escape sequence |

## knowledge/

The read-only knowledge boundary, and your own notes. Read [`knowledge/README.md`](../knowledge/) for what gets indexed and how search behaves.

| File | Holds |
| --- | --- |
| `tools.py` | The `knowledge_search` and `knowledge_read` schemas, and their dispatcher |

**`gateway/`**:

| File | Holds |
| --- | --- |
| `base.py` | The boundary. Routes to a provider, merges and ranks results, and adds no filesystem access of its own |
| `local.py` | Your documents. One source per subdirectory, confined to the tree, symlinks refused, size-bounded, allowed types only |
| `gateway.py` | The Grimoire client, over its local HTTP endpoint |
| `query.py` | Query planning. Both backends AND every token, so the widening happens here in front of both |
| `markup.py` | HTML reduced to the text a reader and an index can both use, so a search matches what a read returns |
| `paths.py` | Document resolution and bounded reading, shared by both providers |
| `config.py` | Grimoire's location, the document policy and every limit |
| `errors.py` | Exceptions, shared by both providers |

**The note folders.** Every other subdirectory of `knowledge/` is one of yours, and its name is the source the agent cites. The ten that ship (`c`, `go`, `python`, `rust`, `shell`, `powershell`, `typescript`, `programming`, `security`, `repos`) are empty placeholders. Delete the ones you do not want.

`gateway/` and `offensive-security/` are excluded from being read as note folders, since one is this code and the other is Grimoire's clone.

## workspace/

The agent's only route to disk. Read [`workspace/README.md`](../workspace/) for the approval gate and the policy you can edit.

| File | Holds |
| --- | --- |
| `workspace.py` | Listing, searching, reading, writing, and keeping the previous version |
| `approval.py` | Write requests, and the policy they have to pass |
| `config.py` | The policy. Allowlists, denylists and every ceiling |
| `tools.py` | The five tool schemas. List, search, read, write, edit |
| `errors.py` | Workspace exceptions |

## config/

| File | Holds |
| --- | --- |
| `agent.toml` | Agent settings, in TOML |
| `profiles.conf` | Server settings, in shell syntax, because the scripts source it |
| `llama-cpp-commit.txt` | The pinned llama.cpp commit |
| `grimoire-commit.txt` | The pinned Grimoire commit |

Read [`config/README.md`](../config/) for what each setting changes.

## scripts/

POSIX `sh`, English-only output. Read [`scripts/README.md`](../scripts/) for installing, running and troubleshooting.

| File | Is |
| --- | --- |
| `manhattan-setup` | The installer. Also update, doctor, model management, backup and restore |
| `manhattan-agent` | The agent launcher. Resolves symlinks, since it is usually linked into `~/.local/bin`, and uses the project `.venv` when there is one |
| `manhattan-server` | What the systemd unit executes. Not meant to be called by hand |
| `ai-start` | Start llama-server as a systemd user service, with a live stage line while the model loads |
| `ai-stop` | Stop one profile |
| `ai-restart` | Stop the running profile and start the chosen one, aborting if the stop genuinely failed |
| `ai-logs` | Follow the journal for a profile |
| `grimoire-start` | Start the knowledge server, detached, reading its address from the gateway's own config |
| `grimoire-stop` | Stop the one it started. An instance started by hand is reported, not killed |
| `knowledge-index` | Rebuild either index, or both |
| `lib/manhattan-ui.sh` | Shared presentation. Titles, fields, steps, notes and warnings. Sourced, never executed |

Two details that explain some of the code in here. `grimoire-start` and `knowledge-index` run Python with `-P`, which keeps the working directory off `sys.path`, so a stray `knowledge/` package sitting in whatever folder you happened to be in cannot change the server address. And `grimoire-stop` only signals a positive pid whose command line still looks like Grimoire, because a stale pid file can name a recycled process, or `-1`, which `kill` reads as "every process you own".

## projects/ and docs/

`projects/` is where the agent works. One folder per project, and the agent cannot see above it. It ships empty.

`docs/` holds this page and the two images the README uses.

## Tests

There is a suite behind all of this and it is not in the repository yet. It will be, once it is ready. Right now it is a local thing that grew alongside the code, and I would rather publish it when it is worth reading than drop it in as a pile of files that happen to pass.

## What setup creates

None of these are in the repository. `manhattan-setup` makes them, and deleting any of them is recoverable by running it again.

| Path | Is |
| --- | --- |
| `.venv/` | The Python environment |
| `llama.cpp/` | Cloned at the pinned commit and built |
| `models/` | GGUF files |
| `logs/` | `setup.log` and the Grimoire server log |
| `backups/` | Where `manhattan-setup backup` writes by default |
| `knowledge/offensive-security/grimoire/` | Grimoire's own clone |
| `~/.local/state/manhattan/` | The knowledge index, workspace backups, transcripts |
| `~/.config/manhattan/agent.toml` | Your overrides, once `/config save` writes it |
| `~/.local/share/grimoire/` | Grimoire's corpus, `custom/` and `sources.yaml` |

`knowledge/offensive-security/grimoire/` is [Grimoire](https://github.com/PentHertz/grimoire), by [@PentHertz](https://github.com/PentHertz) and Sébastien Dudek, under MIT. Setup clones it from upstream, so it is never redistributed here. It is not ours to modify, and every script in this project skips it.

## How the layers depend on each other

```
manhattan/cli  ->  manhattan/agent  ->  knowledge/gateway
                                    ->  workspace
                        every boundary  ->  pathguard
```

One direction, no cycles. The agent core knows nothing about terminals, which is the property that lets the same loop sit behind an editor bridge or a daemon. If you ever find yourself wanting an import that points the other way, something is in the wrong package.

## Conventions

A few things that are consistent on purpose, so new code matches.

- **Shell is POSIX `sh`.** Not bash. Output is English only, and colour switches off when stdout is not a terminal.
- **Comments explain why, not what.** Mostly single line. A long one that separates a theme sits between `#----` rules.
- **Constants live where the policy lives,** and only become constants when they are reused across the project rather than in one function.
- **Blank lines run 3, 5 and 1.** Three between top-level functions, five around a class, one between methods.
- **Nothing the agent can reach in `manhattan/`, `knowledge/gateway/` or `workspace/` runs anything.** No `eval`, no `exec`, no `compile`, no `subprocess`, no `pty`, no `ctypes`. The one exception is `/cmd` in `cli/app.py`, which starts a shell and only you can type. If you add code to any of those three, that constraint comes with it.
