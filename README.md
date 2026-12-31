<p align="center">
  <img src="docs/manhattan-logo.png" alt="Manhattan" width="208">
</p>

<p align="center">
  <sub><i>A local-first agent for the terminal, driven by your own local LLM.<br>
  Your model, your knowledge, your machine.</i></sub>
</p>

<p align="center">
  <img src="docs/doctor-Manhattan.jpg" alt="Dr. Manhattan" width="320"><br>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Category-AI agent-00afff?labelColor=161616" alt="AI agent">
  <img src="https://img.shields.io/badge/python-3.11%2B-00afff?labelColor=161616" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/platform-Linux-00afff?labelColor=161616" alt="Linux">
  <img src="https://img.shields.io/badge/inference-llama.cpp-00afff?labelColor=161616" alt="llama.cpp">
  <img src="https://img.shields.io/badge/Third party-Grimoire Red Team-4a0000?labelColor=161616" alt="Third-party tools">
</p>

---

## Contents

- [About](#about)
- [Quick start](#quick-start)
- [Philosophy](#philosophy)
- [Requirements](#requirements)
- [Documentation](#documentation)
- [Credits](#credits)
- [Disclaimer](#disclaimer)

---

## About

**Manhattan is a terminal AI agent that runs entirely on your own machine.** No API key, no account, no request leaving the box. A local `llama-server` does the thinking, an offline library of security references and your own notes supply the facts, and the agent edits your code through a write path that stops and asks you first.

It was built for legitimate cybersecurity work, and built so that work does not get stonewalled halfway through a question. Security research, reverse engineering, a private codebase, exploit development, a lab with no route out. The model is yours and it runs on your hardware, so there is no remote policy layer sitting between you and it, deciding which half of your job it is comfortable with.

> [!WARNING]
> Nothing here is permission to do anything. Manhattan does not filter what you ask it, which is the point and also the catch. You are responsible for every command you run and every target you touch, and "the model suggested it" has never been a defence. Test what you own or what you have written authorization to test, keep that authorization somewhere you can find it again, and if you are unsure whether something is in scope, treat it as out of scope. Use this to learn, to defend, and to break things that belong to you.

### What it does

- **Runs a local model.** llama.cpp underneath, accelerated with Vulkan on AMD, Intel and NVIDIA, or plain CPU if you have no GPU. Any GGUF on Hugging Face will do, and five presets are one command away.

- **Searches an offline knowledge base.** A curated cybersecurity corpus (HackTricks, PayloadsAllTheThings, the OWASP guides) sitting next to whatever notes you drop into `knowledge/`. Read-only, and every answer says which document it came from.

- **Writes code, once you say yes.** It reads, searches and edits inside `projects/`, shows you the exact diff, and waits for a keystroke. The previous version is kept either way.

### What it is not

- **Not a wrapper around a hosted API.** There is no remote endpoint to point it at. The code refuses anything that is not loopback, at startup.

- **Not a shell.** The agent cannot run a command, open a socket or touch git. That is not a setting you could flip. There is no code path for it.

- **Not a fire and forget coding bot.** You see every diff before it lands, one at a time, and reflexively hammering a key will not approve anything.

## Quick start

```sh
cd Manhattan
scripts/manhattan-setup     # install everything, then start the model server
manhattan-agent             # open the agent
```

That really is the whole path from nothing to a working agent. One command installs the system packages, the Python environment, llama.cpp, a 17 GB model, the knowledge server and a systemd user service, then waits for the model to come up. Give it a while on the first run, since most of that time is a download.

Already installed and just want it running again? [`scripts/`](scripts/) has the short version.

## Philosophy

Most of this comes from one stubborn idea. A tool that reads your private code and your unpublished research should not need anyone's permission to run, and should not be reporting back to anyone either. The rest is downstream of that.

- **You should be responsible for what you write, and always in control:**

    The agent reads documents, and a fair amount of that material is about getting instructions into a tool exactly like this one. A model cannot reliably tell a document that *describes* an attack from one that is *performing* it. So the chain from "a document said so" to "a file changed on disk" breaks in exactly one place, and that place is you, reading the diff. Two seconds. It is also why there is no shell, since a shell is the same road with nothing to read on the way.

- **Local, because then nobody can take it away:**:

    Privacy is the obvious half. The other half is that there is no account to suspend and no model quietly swapped for a cheaper one overnight. It works on a plane. In five years it will still do what it does today.

- **Readable, because a boundary you can see is one you can check:**:

    The rules that matter are short and live in one file. If they needed a diagram, I would not trust them either.

## Requirements

| | |
| --- | --- |
| System | Linux with systemd. Debian and Ubuntu, Fedora and RHEL, or the Arch family |
| Python | 3.11 or newer |
| Memory | RAM plus VRAM larger than the model. The default model is 17 GB, and setup picks an 8 GB one when you have less than 20 GB in total |
| Disk | About 20 GB for the default model and the build, plus 6 GB if you want the full Grimoire corpus |
| GPU | Optional. Any Vulkan-capable GPU speeds up inference, and the CPU build works without one |

A GPU smaller than the model is fine and normal. Whatever does not fit in VRAM runs from RAM, which costs speed rather than correctness.

## Documentation

The technical detail lives next to the code it describes, so you read it in the directory you are already looking at.

| Read this | For |
| --- | --- |
| [`scripts/`](scripts/) | Installing, running, server profiles, swapping models, updates, backups and troubleshooting |
| [`manhattan/`](manhattan/) | The agent itself. How a turn runs, the slash commands, key bindings and the security model |
| [`knowledge/`](knowledge/) | The knowledge base. What gets indexed, how search behaves and how to add your own notes |
| [`workspace/`](workspace/) | Writing files. The approval gate, and the policy file you are meant to edit |
| [`config/`](config/) | Every setting, what it actually changes, and the terminal theme |
| [`docs/project-layout.md`](docs/project-layout.md) | The whole tree, file by file, and what each one is responsible for |

## Credits

Big thanks to [@PentHertz](https://github.com/PentHertz) and Sébastien Dudek for [Grimoire](https://github.com/PentHertz/grimoire), the offline security corpus and server that Manhattan's whole knowledge side is built on. Setup installs it from upstream under MIT, unmodified, and it is the reason this project had a real library on day one instead of six months in. Go give it a star.

Thanks also to [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp), which does every bit of the actual inference.

---

## Disclaimer

A few honest words, since you made it this far. :)

This is a side project. I build it in my free time, and it started a little while back as an experiment that quietly got bigger than I planned.

It is not bug-free, and I am not going to pretend otherwise. Poke at it long enough and you will find rough edges. I already know about some of them.

Updates land from time to time, not on a schedule. It is a big project and I would rather take my time and ship one solid release than a trickle of half-finished ones. So if things look quiet for a while, that is usually when something larger is being put together.

Another point worth making: this was built with AI assistance. Under strict supervision and testing? Yes. Most of the code is mine and nothing landed that I hadn't read. Still, it wouldn't be right to hide it. If that bothers you, consider yourself warned.

And honestly? Do whatever you want with it. Fork it, strip it for parts, build your own thing on top of it. I don't mind. Keep the licence notice with whatever you take and we are square.
