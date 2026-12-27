# workspace/

The agent's only route to disk. Scoped to `projects/`, one approval per write, and a copy of the previous version kept whether you were right or not.

This is the part you are most likely to want shaped to your own taste, so it comes in two layers. One switch decides *whether* the agent writes. A plain Python file decides *what* it may write, and you are meant to edit it.

- [How a write happens](#how-a-write-happens)
- [The approval gate](#the-approval-gate)
- [What it never touches](#what-it-never-touches)
- [Turning it off, or down](#turning-it-off-or-down)
- [Changing what may be written](#changing-what-may-be-written)
- [Inside this package](#inside-this-package)

---

## How a write happens

The agent works inside `projects/<name>/`. One folder per project, nothing above it, no second root.

```
projects/
  my-tool/        the agent can work here
  that-ctf/       and here
```

A write goes through the same four steps every time. The path is resolved and checked, the policy says yes or no, you see the diff and answer, and only then does anything land. The previous version is copied to `~/.local/state/manhattan/workspace-backups` before the new one is written, so an approved mistake is still recoverable.

Writing is not executing. The agent cannot run what it just wrote, cannot run anything else either, and widening the extension list does not change that. Worth saying plainly because it is the usual worry: `.sh`, `.py` and `Makefile` are all writable. The allowlist is not an execution boundary, because there is no execution to bound. The diff you read is what separates code you wanted from code you did not.

## The approval gate

```
  ▌ y   apply this write
  ▌ n   discard it
  ▌ d   show the full diff
  ▌
  ▌ ›
```

One key per line, deliberately. `y` applies it, `n` discards it, `d` prints the whole diff and then asks again with only `y` and `n` left. Anything else declines, including Enter on an empty line, because no answer is not a yes.

The three keys are separate theme entries (`manhattan.approve`, `manhattan.decline`, `manhattan.inspect`), green, red and yellow out of the box, and you can recolour them under `[ui.theme]` in [`config/agent.toml`](../config/).

The reason this gate exists at all is narrower than "safety" in general. The agent reads untrusted documents, from a corpus that includes material about injecting instructions into tools like this one. A human reading the exact diff before it lands is the thing that breaks the chain from injected text to a file on your disk. Everything else in this directory is defence in depth. This is the actual mechanism.

`ui.diff_preview_lines` controls how much of the diff you see before the question, 40 lines by default. `d` always shows all of it.

## What it never touches

Some things are refused before you are asked, so you never have to answer a question about them.

| Refused | Which |
| --- | --- |
| Symlinks | All of them, rather than followed. An extension check only means something if the name you checked is the file that opens |
| Directories | `.git`, `.hg`, `.svn`, `.ssh`, `.gnupg`, `.venv`, `venv`, `node_modules`, `__pycache__` |
| Names | `.env`, `id_rsa`, `.bashrc` and the rest of the usual secrets |
| Suffixes | `.pem`, `.key`, `.p12`, `.crt`, `.so`, `.dll`, `.exe`, `.bin`, `.pyc` |
| Anything outside `projects/` | Traversal, absolute paths, control characters in a name |

`.git` is excluded for a reason that is easy to miss. Its hooks run later, on unrelated commands, long after anyone was looking at a diff. Other code the agent writes gets reviewed by you at the moment it lands. A hook does not, so the directory is simply off the map.

There is also no delete. Not restricted, not gated. The tool does not exist.

## Turning it off, or down

| Setting | Does |
| --- | --- |
| `agent.workspace_enabled` | The master switch. `false` makes the agent read-only and the five workspace tools disappear from the session |
| `ui.diff_preview_lines` | How much diff you see before the question, 40 by default |
| `agent.read_chars` | How much of a file the agent may pull into context at once |

All three live in [`config/agent.toml`](../config/).

```
/config set agent.workspace_enabled false
```

That turns writing off for the current session. It is also deliberately the one setting `/config save` refuses to write to your user file. Handing a capability over should be an edit you made on purpose, not something a session left behind for you to discover later.

## Changing what may be written

The policy is a handful of frozensets in [`config.py`](config.py). Edit them and the boundary moves. No restart ceremony, no schema, no plugin system.

| Constant | Controls |
| --- | --- |
| `WRITABLE_EXTENSIONS` | Extensions a write may use (`.py`, `.rs`, `.md`, and so on) |
| `WRITABLE_NAMES` | Files allowed by exact name (`Makefile`, `Dockerfile`, `.gitignore`) |
| `FORBIDDEN_DIRS` | Directories never entered |
| `FORBIDDEN_NAMES` | Files never touched |
| `FORBIDDEN_SUFFIXES` | Key material and binaries |
| `MAX_WRITE_BYTES` | Largest single write, 256 KB |
| `MAX_READ_BYTES` | Largest file the agent will open, 512 KB |
| `MAX_WRITES_PER_TURN` | Approval prompts one turn may ask you for, 20 |
| `MAX_EDITS_PER_CALL` | Edits a single `workspace_edit` may apply, 32 |
| `MAX_LIST_ENTRIES` | Entries one listing returns, 400 |
| `MAX_SEARCH_FILES` | Files one search will open, 600 |
| `MAX_SEARCH_RESULTS` | Matches one search returns, 60 |
| `MAX_SEARCH_PAYLOAD_CHARS` | Size of a search result, so it fits the model's tool-result budget |
| `BACKUP_DIR` | Where previous versions are kept |

The search caps are there for a boring but real reason. A search across a large project can produce a result bigger than the model is allowed to receive, and an oversized result is a hard failure rather than a truncated one. So the search stops on whichever ceiling it reaches first, the match count or the payload size, and says it stopped early.

## Inside this package

| File | Holds |
| --- | --- |
| [`workspace.py`](workspace.py) | The workspace. Listing, searching, reading, writing, backups |
| [`approval.py`](approval.py) | Write requests and the approval policy they pass through |
| [`config.py`](config.py) | The policy itself. Everything here narrows what a write can touch |
| [`tools.py`](tools.py) | The five tool schemas. List, search, read, write, edit. No delete, no execute |
| [`errors.py`](errors.py) | Workspace exceptions |

Every path in here goes through [`pathguard.py`](../pathguard.py), the one resolver shared by every filesystem boundary in the project. For how that fits the wider picture, see the security model in [`manhattan/`](../manhattan/).
