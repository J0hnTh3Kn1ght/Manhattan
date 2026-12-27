# knowledge/

Where the agent gets its facts. Two libraries, one read-only gateway in front of both, and nothing in either of them changes without you running a command.

- [The two libraries](#the-two-libraries)
- [Adding your own notes](#adding-your-own-notes)
- [Adding to Grimoire](#adding-to-grimoire)
- [Indexing](#indexing)
- [How search actually behaves](#how-search-actually-behaves)
- [Inside the gateway](#inside-the-gateway)

---

## The two libraries

**Grimoire** is an offline cybersecurity corpus. HackTricks, PayloadsAllTheThings, the OWASP guides and friends, about 6 GB of it, served by its own local server. Manhattan is built with security work in mind, so this comes with the box. It is still optional, and the agent runs fine without it.

**Your notes** are whatever you put in `knowledge/`. One folder per topic, and the folder name becomes the source the agent cites. The folders that ship are empty on purpose.

```
knowledge/
  rust/            source "rust"
  python/          source "python"
  security/        source "security"
  my-notes/        source "my-notes", because you made it
```

When both libraries have something to say, your notes come first. You wrote them for a reason.

Two things are worth being clear about. The gateway can only read. There is no tool that writes a document, registers a source or rebuilds an index, which means nothing gets added to your library behind your back. And retrieved text is treated as data, never as instructions. These documents are third-party material and some of them are literally about injecting instructions into tools like this one. When the agent finds an instruction inside a document, it reports it to you rather than acting on it.

## Adding your own notes

Make a folder, drop files in, run the indexer.

```sh
mkdir -p knowledge/my-notes
cp ~/writeups/*.md knowledge/my-notes/
knowledge-index --local
```

**What gets indexed**

| Kind | Extensions |
| --- | --- |
| Documents | `.md`, `.markdown`, `.mdx`, `.rst`, `.adoc`, `.txt`, `.csv`, `.json`, `.yml`, `.yaml` |
| Source files | `.py`, `.rs`, `.go`, `.c`, `.cpp`, `.h`, `.sh`, `.ps1`, `.js`, `.ts`, `.java`, `.rb`, `.php`, `.asm`, `.sql`, `.yar`, `.nse` and a couple dozen more |
| Saved pages | `.html`, `.htm`, `.xhtml` |

**What gets skipped, and why**

- **PDFs and notebooks.** Only Grimoire renders those, and Grimoire never sees a local folder. Put them in its `custom/` folder instead.
- **Minified bundles.** Anything with `.min.` in the name. One unreadable line would dominate the whole index.
- **Dotfiles.** Quietly, without being counted as unsupported.
- **Anything over 2 MB.** A size bound on reads, not a judgement about your notes.

A saved web page gets reduced to its readable text on the way in and on the way back out. Indexed raw, a page makes `div` match the entire folder, and read raw it burns your context window on HTML attributes. Both the index and the read go through the same reducer, so what a search matched is what a read gives back.

`knowledge-index` tells you what it passed over and what type it was, rather than printing a document count that reads like success while half a folder sat out.

## Adding to Grimoire

Grimoire keeps its files in `~/.local/share/grimoire/`. Two ways in.

**Drop files** into `custom/`, Markdown or PDF, then reindex:

```sh
cp ~/papers/*.pdf ~/.local/share/grimoire/custom/
knowledge-index --grimoire
```

**Register a git repository** in `sources.yaml`:

```yaml
- name: my-wiki
  title: My Wiki
  repo: https://github.com/me/my-wiki
  category: custom
```

```sh
grimoire update
```

For a folder already sitting on your machine, write `type: local` and `path: /home/me/wiki` instead of `repo:`.

## Indexing

```sh
knowledge-index              # both libraries
knowledge-index --local      # just your notes
knowledge-index --grimoire   # just Grimoire
```

Nothing indexes automatically, and the agent cannot trigger it. New files are invisible until you run the command. This is the single most common reason a search comes back empty on something you know you just saved.

The two indexes are separate. Your notes go into an SQLite FTS5 database at `~/.local/state/manhattan/knowledge.db`, and Grimoire keeps its own. Set `MANHATTAN_STATE_DIR` if you want the whole thing somewhere else.

One thing to know if you keep a session open: the agent is told which folders exist when it starts. Add or remove a folder while it is running and it will be working from a stale list, so `knowledge-index` warns you when a run changes that set. A folder gaining documents is fine and needs no restart. A folder appearing or disappearing means `/reset` or a fresh session.

## How search actually behaves

Both backends AND every token of a query. Ask "how do I exploit an SSRF in a cloud metadata endpoint" as a sentence and a literal match finds nothing, even when the corpus has an entire chapter on it. So the widening happens here, in front of both libraries, rather than being each backend's problem.

A query runs in stages, most precise first, and stops at the first stage that finds anything:

```
"how do I exploit SSRF?"   ->  how do i exploit ssrf      (as written)
                           ->  exploit ssrf               (filler words dropped)
                           ->  exploit, ssrf              (terms tried separately)
```

A query that works as written is never widened, so a precise search stays precise.

The broadest stage runs one query per term, which means a document answering three of them comes back three times. That counts in its favour. Results are collapsed to one entry per document and ranked by how many of the stage's queries found it, which is a cheap and surprisingly honest relevance signal. Then local notes and Grimoire are interleaved, so one library cannot crowd the other out of the result list.

A practical consequence worth knowing when you are talking to the agent: an empty result has already been retried for you. Asking again with fewer or broader words does nothing, because that is exactly what just happened. Asking again is only worth it with genuinely different terms, like the name of the tool or the protocol rather than the technique.

There are no embeddings here. Ranking is BM25 and FTS5, which has the useful property that you can read the query and predict the result.

You can search it yourself without going through the model at all:

```
/knowledge search ssrf metadata
/knowledge read my-notes writeups/gcp.md
```

## Inside the gateway

`gateway/` is the read-only boundary. It routes a request to one of two providers, and adds no filesystem access of its own.

| File | Holds |
| --- | --- |
| [`base.py`](gateway/base.py) | The boundary. Routes to local or Grimoire, merges and ranks what comes back |
| [`local.py`](gateway/local.py) | Your documents. One source per subdirectory, confined, size-bounded, symlinks refused |
| [`gateway.py`](gateway/gateway.py) | The Grimoire client, over its local HTTP endpoint |
| [`query.py`](gateway/query.py) | Query planning. The widening stages described above |
| [`markup.py`](gateway/markup.py) | HTML reduced to the text a reader and an index can both use |
| [`paths.py`](gateway/paths.py) | Document resolution and bounded reading, shared by both providers |
| [`config.py`](gateway/config.py) | Grimoire's location, the document policy, every limit |
| [`errors.py`](gateway/errors.py) | Exceptions, shared by both providers |

[`tools.py`](tools.py) at the top of this directory holds the two tool schemas the model is offered, `knowledge_search` and `knowledge_read`, and their dispatcher.

`gateway/` and `offensive-security/` are excluded from being treated as note folders, for the obvious reason that one is this code and the other is Grimoire's own clone.

`offensive-security/grimoire/` is [Grimoire](https://github.com/PentHertz/grimoire) itself, by [@PentHertz](https://github.com/PentHertz) and Sébastien Dudek, under MIT. Setup clones it from upstream rather than shipping a copy. It is not ours to edit.
