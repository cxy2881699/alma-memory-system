<div align="center">

# Alma Memory System

[![License: CC BY-NC 4.0](https://img.shields.io/badge/License-CC%20BY--NC%204.0-lightgrey.svg)](https://creativecommons.org/licenses/by-nc/4.0/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Version](https://img.shields.io/badge/version-0.3.0-green.svg)](https://github.com/cxy2881699/alma-memory-system/releases)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

**Memory is the soul of an agent.**

One memory, shared by every AI agent you use — local-first, graph-powered, and stored in your own GitHub.

English | [简体中文](README.zh-CN.md)

</div>

---

You decide something in Claude Code on Monday. On Tuesday Codex asks you again. On Wednesday Cursor repeats a mistake you already fixed. Every agent starts from zero, and every agent keeps its memory to itself.

Alma gives all of them one shared memory. Before each turn, the memories that matter for *this* question are placed in the agent's context automatically; after each turn, what is worth keeping is understood, linked to what was known before, and saved. You do not change how you work, and the agent does not have to "remember to look things up".

## The problems it solves

| You have probably felt this | What Alma does |
|---|---|
| Every new session, you explain the project, the stack and your conventions again | Decisions, conventions and preferences are recalled at the start of every turn, in every agent |
| Switching between Claude Code, Codex and Cursor means three separate, inconsistent memories | One hub per machine; every connected agent reads and writes the same memory |
| Agents repeat a bug you fixed last week | Lessons ("in situation X, Y failed, Z fixed it") are kept as experience and come back in similar situations |
| Built-in memories pile up duplicates and stale facts | Before writing, related memories are checked: confirm, update, supersede or dispute instead of appending; a nightly pass merges and expires |
| Memory tools are black boxes you cannot inspect or correct | A local console shows every captured turn, what was extracted from it, and what was recalled into which agent; any memory can be corrected or rolled back |
| Your memory is locked in one vendor's cloud | Everything lives in your own Git repository as readable files; a new machine (or another system) rebuilds from it |
| Two projects bleed into each other | Projects are detected from the working folder; project memories stay in their project |

## Who it is for

Individual developers and hobbyists who use more than one AI coding agent, or use one agent across many sessions and projects. For example:

- **Side projects you return to after weeks.** "Which payment provider did we pick and why?" is answered before you finish asking.
- **Several agents on one codebase.** Claude Code designs the API, Codex writes the migration, Cursor fixes the UI — and each knows what the others decided.
- **Long debugging stories.** The workaround for that flaky test or that Docker networking issue is remembered with the conditions under which it applies.
- **Personal conventions.** "Reply in Chinese", "use pnpm, never npm", "commit messages in English" — said once, followed everywhere.
- **Two machines.** Work on the laptop, continue on the Mac mini; memory follows through your private GitHub repository.
- **Building your own agent.** Two HTTP calls give it the same memory as the others.

## Capabilities

**Memory on every turn, without tools**
- Hooks and plugins recall before each turn and capture after it, for Claude Code, Codex, Cursor, OpenClaw and DeepSeek Harness. Nothing depends on the agent deciding to call a tool.
- Recall is project-aware, deduplicated within a session and fits a character budget. Memory that arrives late (a slow embedding call) is delivered at the agent's next tool call.
- Deep recall ("what exactly did we say about…") follows the evidence back to the original conversation.

**Remembers correctly, not just more**
- Write-time understanding: each turn is compared with the related memories found by graph, vector and full-text search, and the model chooses *add / confirm / update / supersede / dispute*. Every memory carries a verbatim quote as evidence; inferences must state their conditions.
- Entities and relations: memories are linked to the people, projects, modules and tools they are about, and entities to each other ("Zhang owns the homepage", "payments depend on Polar") with validity dates; a changed relation is ended, not deleted. Asking about "Polar" brings back the decisions and incidents around it even when the words differ.
- Episodes (process memory): debugging a bug, shipping a release, a storyline — things that span many turns and even several agents are kept as an episode with a goal, ordered steps (each backed by a verbatim quote) and an outcome, so the next agent gets the whole story, not loose conclusions.
- Time: turns of a session are chained in order, and questions like "what did we do last week" recall that period.
- Nightly "sleep": merge duplicates, distill cross-session insights (also from finished episodes, and higher-level insights from insights), expire finished plans, flag contradictions, review memories whose sources were deprecated.
- Deprecate, never delete: deprecating a source deprecates or flags everything derived from it along the provenance chain; any change can be undone.

**Local, fast, inspectable**
- A local Neo4j (installed and managed for you) holds the graph, the vector index and the full-text index, so recall is one local query — no cloud round-trip.
- Chinese and English: mixed tokenization for exact names and error codes; multimodal embeddings (for example Volcengine's `doubao-embedding-vision`) for paraphrases and other languages.
- A local console at `http://127.0.0.1:8787/admin` (see below).

**Yours**
- Your own Git repository is the complete archive: raw turns, memories, every revision, entities. Every change is a commit authored by an `agent@device` such as `claude-code@macmini`, so `git log` answers "who learned what, when".
- Per-folder privacy: don't capture at all, or keep on this device and never send to a remote model.
- Works with an API key (Volcengine Ark, DeepSeek, Qwen, OpenAI, Ollama, any OpenAI-compatible service) or by borrowing your Claude Code / Codex subscription.

## Local console

Open <http://127.0.0.1:8787/admin> (or `mem ui`). It only accepts requests from this machine.

| Tab | What you see and do |
|---|---|
| Overview | Memories, connected agents, pending jobs, model usage and tokens; Neo4j state (entities, vectors, caught up with Git or not); sync state |
| Memories | Search; open a memory to see its evidence, the original turns, the entities it is about, every version; correct, deprecate or undo |
| Activity | **Conversations** each agent uploaded (filter by agent; when each agent last captured and recalled), **Extractions** — what every cognitive commit added, confirmed, updated or superseded, **Recalls** — which memories were injected into which agent for which question |
| Graph | A 3D memory map (three.js with bloom) with three views that morph into each other: **layered** (agents → raw turns → episodes → memories and entities → insights per level, light flowing along extraction), **timeline** (one lane per agent, turns as beads, episodes as bands over their steps) and **entities** (the network of people, projects and modules with labelled relations). Click any node to light up its provenance, explained in plain sentences; "Replay" shows your memory growing. For a game it shows characters and storylines, for a companion how its understanding of you formed, for project work decisions, owners and progress |
| Tasks & sync | Extraction queue and errors; sync now; rebuild Neo4j from Git |
| Agents | Connected agents; credentials for your own agent |
| Settings | Every external connection in one place, each with a test: LLM and embeddings (one-click presets or any OpenAI-compatible service, per purpose), the GitHub memory repository (address, connectivity test, sync now), and Neo4j (status, start, connect an existing instance and switch without restarting) |
| Maintenance | Backup and actionable diagnostics |

## Architecture

```mermaid
flowchart LR
    subgraph Agents["Your agents"]
        CC["Claude Code"]
        CX["Codex"]
        CU["Cursor"]
        OC["OpenClaw"]
        DS["DeepSeek Harness"]
        GA["Your own agent"]
    end

    subgraph Hub["Memory Hub · one per device · 127.0.0.1:8787"]
        direction TB
        AD["Adapters<br/>hooks · plugins · HTTP"]
        RC["Per-turn recall<br/>full text + vectors + graph<br/>project-aware · budgeted"]
        CP["Capture<br/>raw turns · secret redaction · offline spool"]
        CG["Write-time understanding<br/>entities · evidence ·<br/>add / confirm / update / supersede / dispute"]
        SL["Nightly sleep<br/>merge · distill · expire · review"]
        MG["Model gateway<br/>API key or borrowed agent CLI"]
        UI["Local console"]
    end

    N4[("Neo4j working store<br/>graph · vector index · full text")]
    GR[("Git repository<br/>complete archive")]
    GH[("GitHub<br/>private repo")]
    D2["Your other devices"]

    Agents -- "before each turn" --> AD
    AD -- "memory context" --> Agents
    Agents -- "after each turn" --> AD
    AD --> RC
    AD --> CP
    RC --> N4
    CP --> GR
    CP --> CG
    CG --> MG
    SL --> MG
    CG --> GR
    CG --> N4
    SL --> GR
    GR -- "rebuild / catch up" --> N4
    UI --> N4
    GR <-- "pull every 4h · push daily" --> GH
    GH <--> D2
```

### Two stores, two jobs

| Store | Holds | Job |
|---|---|---|
| **Neo4j** (local) | Memories, raw-turn nodes, entities and their relations; vector index; full-text index | The working store. Old-memory lookup during extraction and every per-turn recall run here, in one local query |
| **Git repository** | Raw turns, memories, every revision, entities, cognitive commits, deprecations | The archive. Readable, diffable, synced through GitHub; everything in Neo4j can be rebuilt from it. Recall never reads it |

Writes go to Git first, then Neo4j, and a watermark records which Git commit Neo4j has caught up to. If Neo4j missed a write (crash, restart), the hub catches up from Git on start. If Neo4j is down, the hub keeps working on a built-in SQLite index (full text only) and the console and `mem doctor` say so.

### What happens in one turn

```mermaid
sequenceDiagram
    autonumber
    participant U as You
    participant A as Agent (e.g. Claude Code)
    participant H as Memory Hub
    participant N as Neo4j
    participant G as Git repository
    participant M as Model

    U->>A: Ask something
    A->>H: Hook: recall(prompt, session, folder)
    H->>N: Full text + vector + entities in the prompt → related memories
    H-->>A: <memory_context> … </memory_context>
    A->>U: Answer, informed by memory
    A->>H: Hook: capture(transcript)
    H->>G: Commit raw turn (author: agent@device)
    Note over H,M: In the background
    H->>N: Related memories and known entities for this turn
    H->>M: Turn + related memories + known entities
    M-->>H: Actions, entities, verbatim evidence
    H->>H: Verify evidence and entities, resolve entities
    H->>G: Cognitive commit (memories, revisions, entities)
    H->>N: Apply the same changes, advance the watermark
```

### The memory graph

```mermaid
flowchart LR
    E1["Event<br/>one raw turn"]
    M1["Memory<br/>decision · convention · preference ·<br/>fact · experience · todo"]
    C1["Core memory<br/>consolidated insight"]
    N1["Entity<br/>person · project · component ·<br/>tool · organization · concept"]
    M2["Memory"]
    M1 -- "SUPPORTED_BY<br/>(verbatim quote)" --> E1
    M1 -- "ABOUT" --> N1
    M2 -- "ABOUT" --> N1
    C1 -- "derived_from" --> M1
    C1 -- "derived_from" --> M2
    M2 -- "supersedes / contradicts" --> M1
```

- **Recall:** entities named in the question lead to the memories about them (one hop); memories about co-occurring entities (two hops) only strengthen what other routes found. Hits from several routes rank higher.
- **Entity resolution:** a name must appear in the turn itself; an entity of the same type sharing a name or alias is reused, otherwise a new one is created. Other spellings become aliases.
- **Deprecation** walks `SUPPORTED_BY` and `derived_from`: memories that lose all sources are deprecated, those that lose some are sent to review.

### Code structure

```text
memhub/
├── app.py            HTTP API (agent routes with Bearer tokens, local-only admin routes), background worker
├── hub.py            Facade: identities, projects, per-turn recall/capture, sync, models, status, console data
├── cognitive.py      Write-time understanding, entity resolution, revisions, deprecation cascade, undo, sleep
├── recall.py         Three-route recall, scoring, <memory_context> formatting, deep recall
├── graph.py          Neo4j working store: nodes, relations, vector and full-text indexes, rebuild from Git
├── neo4jd.py         Installs and runs a local Neo4j (Docker, or downloaded Neo4j + Java 21), or connects to yours
├── index.py          Built-in SQLite index with the same interface; fallback when Neo4j is down, and for tests
├── entities.py       Entity names: normalisation, ids, alias linking
├── repository.py     Git archive: files, cross-process write lock, authored commits, pull/push
├── embeddings.py     Embedding client (OpenAI-compatible or Ark multimodal) and vector cache
├── model_gateway.py  Model presets, API and borrowed-CLI providers, budget, redaction
├── projects.py       Project detection from folders, privacy markers
├── transcripts.py    Claude Code / Codex / Cursor transcript parsers
├── hook.py           The hook client agents run (standard library only, fails open)
├── integrations.py   Writes and removes each agent's hook/plugin configuration (with backups)
├── cli.py            The `mem` command and the setup wizard
├── prompts/          Default extraction and consolidation prompts (overridable)
├── plugins/          OpenClaw and DeepSeek Harness plugins
└── static/           Local console
```

More detail for contributors: [docs/PROJECT_SUMMARY.md](docs/PROJECT_SUMMARY.md) (Chinese) · scope: [docs/MVP_SCOPE.md](docs/MVP_SCOPE.md) · hook protocol: [docs/HOOK_PROTOCOL.md](docs/HOOK_PROTOCOL.md).

## Supported agents

| Agent | Recall on every turn | Capture on every turn | Notes |
|---|---|---|---|
| Claude Code | ✓ | ✓ | |
| Codex | ✓ | ✓ | Run `/hooks` once inside Codex to trust the hooks |
| Cursor | ✓ (delivered at the agent's first tool call) | ✓ | Cursor does not allow injection before sending |
| OpenClaw | ✓ | ✓ | Plugin |
| DeepSeek Harness | ✓ | ✓ (experimental) | Needs two lines in your profile; `mem connect dsh` prints them |
| Anything else | build it yourself | build it yourself | See the [hook protocol](docs/HOOK_PROTOCOL.md) |

## Quick start

You need Python 3.12+ and Git. Neo4j is installed for you.

```bash
git clone https://github.com/cxy2881699/alma-memory-system.git
cd alma-memory-system
python3.12 install/bootstrap.py ~/.agent-memory
~/.agent-memory/.venv/bin/mem setup
```

`mem setup` walks you through six steps:

1. **Device name.** It appears in the source of every memory, for example `macmini`.
2. **Model for understanding memories.**
   - Volcengine Ark: one key sets up both extraction (`deepseek-v4-1-flash`) and multimodal embeddings (`doubao-embedding-vision`).
   - DeepSeek, Qwen or OpenAI: paste an API key. Qwen and OpenAI presets include an embedding model.
   - Ollama: a free local model.
   - Borrow your Claude Code or Codex subscription: no key needed, but it uses your quota.
   - Skip for now: conversations are still saved and processed once a model is configured.
3. **Connect agents.** Installed agents are detected and their hook files are written. Every file is backed up first.
4. **GitHub repository.** Use a new, empty, private repository. You can add it later.
5. **Local Neo4j.** With Docker it runs as a container; otherwise Neo4j Community and a Java 21 runtime are downloaded into `~/.agent-memory/runtime` (about 300 MB, once, no admin rights) and the hub starts and stops it. It listens on `127.0.0.1` only. Already run Neo4j? Use `mem db connect --uri bolt://…`.
6. **Start the service.** By default the hub starts at login (launchd on macOS, systemd on Linux).

Restart your agents and you are done. Ask something about an earlier project to check, then open the console to watch the turn being captured, understood and recalled.

## Everyday use

Most of the time you do nothing. When you want to:

```bash
mem ui                            # open the local console
mem recall "payment provider"     # see what is remembered
mem remember "Always reply in English"
mem show <memory-id>              # evidence, original turns, entities, every version
mem correct <memory-id> "new text"
mem forget <memory-id>            # deprecate; history is kept and it can be undone
mem undo <memory-id>              # revert the last change
mem forget-event <event-id>       # deprecate a raw turn and what came only from it
mem cleanup meta                  # list records about the memory system itself ("search found nothing") into a review file
mem cleanup meta --apply <file>   # deprecate what is left in the reviewed file
mem projects                      # list projects
mem status
mem doctor                        # actionable checks, e.g. "capture seems broken for codex@macmini"
mem db status                     # Neo4j state, vectors, entities, caught up with Git or not
mem db install|start|stop         # (re)install or control the local Neo4j
mem rebuild [--vectors]           # rebuild Neo4j from Git (vectors reload from cache, no model calls)
mem service install|uninstall     # start at login, or stop doing so
```

## Projects and privacy

Projects are detected from the folder the agent is working in. Agents opened on the same folder share that project's memory; different projects never see each other's. The first rule that matches wins:

1. A `.agent-memory.json` in the folder or a parent, for example `{"project": "my-shop"}`.
2. Otherwise the Git repository. With a remote, the same repository on different machines is one project.
3. Otherwise the folder itself. Subfolders join a known parent project.

Personal preferences that apply everywhere go to your personal space and are available in every project. A plain folder on a second machine can be joined to an existing project with `mem projects attach <project-id> <folder>`.

Add a `privacy` field to `.agent-memory.json` in any folder (a marker in your home folder applies to everything below it):

| Value | Effect |
|---|---|
| `"off"` | Conversations in this folder are not captured at all. Recall still works, using local embeddings by default. |
| `"local"` | Conversations stay on this device: never pushed, never sent to a remote model. Capture and semantic recall use a local model/embedding only. |

Private folders default to `"embedding": "local"`. Without a local embedding provider, vector recall is skipped and recall falls back to full-text, entities, time and episodes; neither the question nor private memory text is sent to a remote embedding service. If you accept that risk and want full semantic recall, set `"embedding": "remote"` explicitly; `"skip"` disables the vector route entirely.

Explicit `mem remember` is never refused: in a `local`/`off` folder it writes to the local `private_memories/` area by default and is not pushed. Add `--share` to write it to the synced memory repository. Private memories remain searchable on this device; they just do not sync to other devices.

## What lives in the repository

```text
events/<agent@device>/<session>/   raw turns (never rewritten)
memories/                          current memories
revisions/<memory-id>/             every version of every memory
entities/                          people, projects, modules, tools (graph nodes)
episodes/                          processes: goal, ordered steps, outcome
relations/                         relations between entities, with validity dates
commits/                           cognitive commit records
deprecations/                      deprecated sources
projects/  agents/                 project and agent identities (never tokens)
```

- **New device.** Run `mem setup` with the same repository URL. Everything is pulled and the local Neo4j is rebuilt from it.
- **Sync.** The hub pulls at start and every 4 hours, and pushes after the nightly consolidation. `mem sync` runs it now.
- **Portable.** The format is plain JSON with a version file, so other tools can read or import it.

## Configuration

Everything works out of the box; every default can be changed:

```bash
mem config show                       # all settings
mem config set recall.max_items 6     # memories injected per turn
mem config set consolidate.hour 2     # local hour of the nightly pass
mem prompts export                    # copy the extraction and consolidation prompts to ~/.agent-memory/prompts/
mem model presets                     # ark, deepseek, qwen, openai, ollama, claude-cli, codex-cli
mem model use ark --key <key>         # extraction + embeddings in one step
mem model embedding <provider> <model>
mem model test embedding
# Optional: rewrite references and look-backs ("that error last time") before searching; without it recall is unchanged
mem model route rewrite_expand   ark qwen3-8b-20250429
mem model route rewrite_classify ark qwen3-0-6b-20250429   # optional pre-filter that skips needless rewrites
```

## Connect your own agent

```bash
mem connect generic --name my-agent
```

Call `POST /v1/hook/recall` before each turn and `POST /v1/turns` after it. See [docs/HOOK_PROTOCOL.md](docs/HOOK_PROTOCOL.md). If your agent has no transcript file to parse, submit the turn text directly to `POST /v1/hook/capture` with `text_content`; no parser is needed.

## Security

- The admin API and console listen on `127.0.0.1` only and check the `Host` header, so a web page cannot reach them through DNS rebinding. Remote administration requires the token in `~/.agent-memory/admin-token`; if it leaks, run `mem admin-token rotate` and the old token stops working immediately.
- Neo4j listens on `127.0.0.1` only, with a random password kept in the hub's local secret store.
- Model keys and agent tokens stay on this machine and never enter the memory repository.
- Common secret formats (API keys, bearer tokens, private keys) are redacted before entering the memory repository, model requests and recall logs. Redaction is pattern-based and cannot catch every secret.
- The hub service and `mem` commands share a cross-process write lock.
- When the hub borrows an agent CLI as its model, that process runs with `MEMHUB_DISABLE=1`, so its own hooks do not capture the extraction prompt.
- Plain Git history cannot guarantee deletion from copies that were already cloned or forked.

## Status and roadmap

Personal source-available alpha (0.3). Tested end to end with Claude Code and Codex on macOS.

Next: finer entity disambiguation (activation and co-occurrence), image memories, lessons learned automatically from corrections, and paged loading of very large graphs.

Neo4j Community is GPLv3 and is not bundled; the installer downloads it on your machine.

## License

[Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](LICENSE)

You may use, modify and share this project for non-commercial purposes with attribution. Commercial use is not permitted. Vendored third-party components keep their own licenses; see `memhub/static/vendor/THREE_LICENSE`.
