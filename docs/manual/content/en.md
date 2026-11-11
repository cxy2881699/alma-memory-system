<h2 id="how-to-read">Before you start</h2>

Alma (Alma Memory System) is a memory hub that runs on your own computer. Claude Code, Codex, Cursor, OpenClaw, DeepSeek Harness and agents you write yourself can all receive the same relevant memories before each turn, and write back what is worth keeping when the turn ends.

This manual is written for someone meeting Alma for the first time. You do not need to read code or memorize every command. You only need to know three things: **whether it is working right now, where the memories live, and what to check first when something goes wrong**.

<div class="callout tip" markdown="1">
<div class="callout-title">This manual assumes you have an agent that can operate a computer</div>
Many steps can be handed directly to Claude Code, Codex or another agent that can run commands. When you see a block marked <span class="chip chip-agent">AGENT TASK</span>, copy the whole prompt to your agent. For irreversible actions — deleting data, rewriting history, pushing to a remote, handling a leaked key — the manual always says "confirm first".
</div>

**Three ways to read this book**

| Your situation | Start here |
|---|---|
| Not installed yet | Chapter 2. Work through it in order, then run the acceptance checklist |
| The console opens, but you do not know what each page is for | Chapter 3. Walk through the 13 screenshots page by page |
| Something feels wrong | The troubleshooting matrix in Chapter 11. Locate first, repair second |
| You want your agent to fix it | Chapter 13. Copy a prompt, and respect the approval boundaries |

**Conventions used in this book**

- All commands run in a terminal. Run `export PATH="$HOME/.agent-memory/.venv/bin:$PATH"` once, then you can call `mem` directly.
- Angle brackets such as `<MEMORY_ID>` and `<SESSION_ID>` are placeholders. Replace them with your own values; never type them literally.
- Screenshots come from an isolated demo environment. All data is fictional and carries a `DEMO` badge in the bottom-right corner. The console UI is currently in Chinese; the English edition reuses the same screenshots and says so in every caption.
- Names such as `studio-mac` and `claude-code@studio-mac` are demo devices, not your real machine.

**Version note**: This manual corresponds to Alma 0.3 alpha (November 2026). The product is evolving quickly; interface text and command flags may change slightly. When in doubt, trust `mem --help` and the running console.

<h2 id="ch-1">1 Meet Alma: what it actually does for you</h2>

### 1.1 A concrete annoyance

On Monday you decide in Claude Code that "payments go through Northpay, because its webhooks support signature verification". On Tuesday you open Codex to write the refund endpoint; it knows nothing about the decision and asks you again. On Wednesday Cursor edits the frontend and reconnects the deprecated Stripe integration.

The problem is not that agents are unintelligent. It is that **each agent's memory is isolated, and most of the time it never thinks to look**. Alma's approach is to leave the way you use agents unchanged, and automate "retrieve" and "archive" around every turn.

### 1.2 What happens during one turn

1. You type a sentence into an agent.
2. Before sending, the agent's hook calls the local Memory Hub with that sentence, the current folder and the session ID.
3. The Hub runs three searches in the local Neo4j: full text, vectors and entity relations. Matching memories are compressed into a `<memory_context>` block and placed back into the agent's context.
4. The agent answers with those memories in view.
5. When the turn ends, the hook submits the raw turn to the Hub. The Hub writes it to the Git repository first, then asks the model in the background: is there anything here worth keeping long-term? Should it add, confirm, update, supersede or dispute?
6. Every memory the model proposes must carry a **verbatim quote from the source** as evidence. The Hub validates the evidence, resolves entities, and writes to both Git and Neo4j.
7. Every night the Hub runs a "sleep" pass: merge duplicates, distill cross-session insights, expire stale todos, and flag contradictory memories.

<div class="callout tip" markdown="1">
<div class="callout-title">Why "automatic" matters</div>
If memory depends on the agent choosing to call a tool, it will forget as soon as it gets busy. Alma puts recall in `UserPromptSubmit` and capture in `Stop`. Neither competes for the agent's attention, and neither relies on it "remembering to look".
</div>

### 1.3 Two stores, two jobs

Alma uses two local stores at the same time. Understanding this makes the rest of the troubleshooting much easier.

| Store | What it holds | Job | What happens if it is lost |
|---|---|---|---|
| **Git repository** `~/.agent-memory/repository` | Raw turns, current memories, every revision, entities, episodes, deprecation records | The complete archive: readable, diffable, pushable to GitHub | Real data loss; restore from a backup |
| **Neo4j** local graph database | Memories, conversations, entities and their relations; vector index; full-text index | The working store, responsible for fast recall and association | Can be rebuilt from Git; no data loss |

Writes always go to Git first, then Neo4j, with a record of which Git commit Neo4j has caught up to. If Neo4j crashes or misses a write, the Hub catches up from Git on start. If Neo4j is completely unavailable, the Hub falls back to a built-in SQLite index and keeps working — but with full-text search only, no graph relations and no vector recall.

### 1.4 What a memory contains

A memory is more than "a sentence". It contains at least:

- **Type**: decision, convention, preference, fact, experience, todo, event or insight.
- **Space**: `user/shared` (personal space, visible to every project), `project/<PROJECT_ID>` (visible only inside that project), or an agent's private space.
- **Status**: active, disputed, needs review, superseded or deprecated.
- **Evidence**: a verbatim quote from a raw conversation, plus which event and which turn it came from.
- **Entities**: the people, projects, modules and tools the memory is about.
- **Revision**: every correction creates a new revision; older revisions are kept and can be restored.
- **Conditions**: an inferred lesson must state the circumstances in which it holds.

<div class="callout warn" markdown="1">
<div class="callout-title">A common misunderstanding</div>
Alma is not "stuff every chat log into the context". It injects only a small number of memories that are relevant to the current question and inside the current project space (8 items and 2,400 characters by default). Raw conversations stay in Git so you can trace the evidence; they are not sent to the model on every turn.
</div>

### 1.5 When you need to intervene

Most of the time you do not. Open the console only when:

- A memory is wrong, stale, or recorded an agent's action as your preference.
- Two projects bleed into each other, or a private folder is still being captured.
- You changed models, computers or GitHub repositories.
- `mem doctor` reports a warning.
- You want to know what it actually remembers.

<h2 id="ch-2">2 Installation and first setup</h2>

### 2.1 Before you begin

| Item | Requirement | How to check |
|---|---|---|
| Operating system | macOS or Linux (this manual focuses on macOS) | `uname -s` |
| Python | 3.12 or newer | `python3.12 --version` |
| Git | Installed | `git --version` |
| Disk | At least 2 GB free (Neo4j uses about 300 MB at runtime) | `df -h ~` |
| Network | GitHub reachable; a model service too if you use a cloud model | `curl -I https://github.com` |
| An agent | Claude Code / Codex / Cursor / OpenClaw / DSH, any one | See Chapter 5 |

If Python 3.12 is missing, macOS users can run `brew install python@3.12 git`; Ubuntu/Debian users can run `sudo apt install python3.12 python3.12-venv git`. If any prerequisite is unmet, give the prompt in 2.2 to your agent; it will check first and install second.

### 2.2 Let an agent do the installation

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Install and verify Alma</div>
Install and verify the Alma memory system on this computer. Work in this order, explain each command before running it, do not use sudo to install Python packages, and do not modify my existing agent configuration without a backup.

1. Check `python3.12 --version`, `git --version`, free disk space and network access. If Python 3.12 is missing, install it with Homebrew or the system package manager.
2. Clone `https://github.com/cxy2881699/alma-memory-system.git` into a temporary directory, for example `~/src/alma-memory-system`.
3. Run `python3.12 install/bootstrap.py ~/.agent-memory`. Create only the virtual environment and data directory under `~/.agent-memory`; do not connect to any remote.
4. Do not run the interactive `mem setup` yet. Send me the output of `~/.agent-memory/.venv/bin/mem --help` and `mem setup --help`, and wait for my model and repository details.
5. When installation finishes, run `~/.agent-memory/.venv/bin/mem doctor` and send me the complete JSON result.

Constraints: do not delete anything already under `~/.agent-memory`; do not `git push`; do not put any API key into command history or chat.
</div>

### 2.3 Manual installation (four commands)

```bash
git clone https://github.com/cxy2881699/alma-memory-system.git
cd alma-memory-system
python3.12 install/bootstrap.py ~/.agent-memory
~/.agent-memory/.venv/bin/mem setup
```

`bootstrap.py` does three things: creates the `~/.agent-memory/.venv` virtual environment, installs the project in editable mode, and initializes `~/.agent-memory/repository` (a Git repository) plus `runtime.db`. It is idempotent; running it again does not wipe existing data.

After installation, put `mem` on your PATH. You will use it throughout this manual:

```bash
export PATH="$HOME/.agent-memory/.venv/bin:$PATH"
# To make it permanent, add this line to ~/.zshrc or ~/.bashrc
```

### 2.4 The six steps of `mem setup`

You can rerun `mem setup` at any time; values you already entered become the defaults.

**Step 1: Device name.** It appears in the origin of every memory, for example `claude-code@studio-mac`. Use short letters, digits, dots and hyphens. Non-ASCII characters are normalized to `agent`. Never give two computers the same name.

**Step 2: The model that understands memory.** This is the only decision you must make now. The options are:

| Option | Best for | Notes |
|---|---|---|
| Volcengine Ark | Users with an Ark API key | One key configures both the extraction model `deepseek-v4-1-flash` and the multimodal embedding model `doubao-embedding-vision`; strong Chinese performance |
| DeepSeek | Cheap Chinese extraction only | No embedding model; configure embeddings separately later |
| Qwen / OpenAI | You already have a key | The preset includes an embedding model |
| Ollama | Fully local, no cost | Install and run Ollama first; extraction quality depends on the local model |
| Borrow Claude Code / Codex subscription | You do not want another key | No key needed, but it consumes subscription quota and extraction speed is limited by the CLI |
| Configure later | You only want to save conversations for now | Raw turns are still stored; once a model is configured, the backlog is processed automatically |

<div class="callout tip" markdown="1">
<div class="callout-title">"Configure later" is a valid choice</div>
Alma still stores raw conversations safely in Git; it simply does not "understand" them yet. When you later run `mem model use ark --key ...`, the backlog is processed. Do not enter a key you know does not work just to get past this step.
</div>

**Step 3: Connect agents.** The installer detects agents installed on this machine, writes hooks into their configuration files, and backs each file up to `~/.agent-memory/config-backups/<TIMESTAMP>/` before writing. You can connect all of them, or connect them individually later with `mem connect`.

**Step 4: GitHub memory repository.** Create a new **empty private repository**. An SSH URL (`git@github.com:<YOUR_NAME>/alma-memory.git`) is easiest if your SSH key is already added to GitHub; an HTTPS URL requires Git credentials on this machine. Alma only stores the address; the Hub pulls and pushes in the background. You can leave it blank, but then you cannot recover on another computer.

**Step 5: Local Neo4j.** If Docker is available, use a container; otherwise Alma downloads Neo4j Community and Java 21 into `~/.agent-memory/runtime` (about 300 MB, one time, no administrator rights). Neo4j listens only on `127.0.0.1`, with a randomly generated password. A failed installation does not block use; the Hub starts on the built-in index.

**Step 6: Start the service.** We recommend starting at login (launchd on macOS, systemd on Linux). The service listens only on `127.0.0.1:8787`.

### 2.5 First acceptance test: in order

Do not judge success by "the command did not print an error". Work through this order, and stop at the first failure.

```bash
# 1. Health check; should return agent-memory-hub
curl -s http://127.0.0.1:8787/health

# 2. Overall status; ready should be "ready"
mem status

# 3. Actionable diagnostics; status should be ok, or at least contain no error
mem doctor

# 4. Database status: store should be neo4j, in_sync should be true
mem db status

# 5. Isolated self-test: does not touch the real repository; checks shared/private scoping, deprecation, undo and rebuild
mem selftest
```

Then run a real end-to-end check:

```bash
mem remember "My project code name is ORBIT-7; payments use Northpay" --scope user
mem recall "What is my project code name?"
```

`mem recall` should return memory context containing `ORBIT-7`. Now open <http://127.0.0.1:8787/admin>, search for `ORBIT-7` on the Memories page, and confirm the memory and its origin are visible.

Finally verify the agent itself:

1. Restart Claude Code (or the agent you connected).
2. Start a new session and say: "Please remember: this project uses pnpm, never npm."
3. Open another brand-new session and ask: "Which package manager does this project use?"
4. Open the console's Activity page: both turns should have been captured, and the second turn should show a recall record.

<div class="callout check" markdown="1">
<div class="callout-title">Installation acceptance checklist</div>
- [ ] `curl /health` returns `agent-memory-hub`
- [ ] `mem status` reports `ready` as `ready`
- [ ] `mem doctor` reports no `error`
- [ ] `mem db status` reports `store` as `neo4j` and `in_sync` as `true`
- [ ] All five checks in `mem selftest` are `true`
- [ ] The console opens and the Overview page has data
- [ ] A memory written with `mem remember` can be recalled with `mem recall`
- [ ] At least one agent completes the "say it once → a new session answers it" loop
</div>

### 2.6 Common installation problems

| Symptom | Cause | Fix |
|---|---|---|
| `python3.12: command not found` | Python 3.12 is not installed, or only the system 3.9 exists | Install Python 3.12 and run bootstrap with its absolute path |
| `error: externally-managed-environment` | `pip install` was run against the system Python | Do not bypass it; bootstrap creates its own venv, use that |
| `Permission denied` when writing `~/.agent-memory` | The directory belongs to root, or disk permissions are broken | `ls -ld ~/.agent-memory`; fix ownership; never run mem with sudo |
| bootstrap hangs while downloading packages | Network or package mirror problem | Configure a pip mirror, or have the agent retry and keep the log |
| `Port 8787 is already used` | Another program owns the port | `lsof -nP -iTCP:8787 -sTCP:LISTEN`; stop it, or change the port (see 11.2) |
| Neo4j installation fails | Download timeout, incompatible Java, Docker not running | Continue for now; Alma uses the built-in index. Retry later with `mem db install` |
| The console will not open | The service is not running, or is not on port 8787 | `mem start`; `mem service status`; read `~/.agent-memory/logs/hub.log` |

### 2.7 Upgrade and uninstall

Upgrading never touches your memory data:

```bash
cd ~/src/alma-memory-system
git pull
~/.agent-memory/.venv/bin/pip install -e .
mem stop && mem start
mem doctor
```

Remove only the agent hooks and keep all memories:

```bash
mem uninstall --yes
```

To delete everything, back up first, then remove the entire `~/.agent-memory`. This is irreversible; confirm the backup is usable before you proceed.

<h2 id="ch-3">3 Console tour: every page in 13 screenshots</h2>

The console lives at <http://127.0.0.1:8787/admin>, or run `mem ui`. It accepts requests from this machine only. The gold numbered circles in each screenshot correspond to the notes below it.

### 3.1 Overview: first confirm "is it healthy?"

<figure class="shot" id="fig-3-1">
<img src="docs/images/manual/screenshots/01-overview.jpg" alt="Console overview page">
<figcaption><b>Figure 3-1</b> Overview: statistic cards, storage and sync, model and jobs. (Console UI is in Chinese.)</figcaption>
</figure>

1. **The "this device only" badge**: the page is served by the local Hub; no data passes through a cloud console.
2. **Four statistic cards**: total memories, connected agents, pending jobs, model status. If a number looks wrong, click "Refresh status" in the top-right corner first.
3. **Storage and sync**: entity and vector counts in Neo4j, whether it has caught up with Git, the current Git HEAD, repository location, device identity and last consolidation time. The two words that matter are "caught up" and "behind".
4. **Model and jobs**: whether the model is ready, how many extraction jobs are queued/running/failed, model calls and tokens, and memory deliveries.

<div class="callout tip" markdown="1">
<div class="callout-title">The Overview answers one question</div>
"Can it work right now?" If "Storage and sync" says "behind", or "Model and jobs" shows failures, go to Chapter 11. Otherwise there is no need to watch this page every day.
</div>

### 3.2 Memory list: search and results

<figure class="shot" id="fig-3-2">
<img src="docs/images/manual/screenshots/02-memories-list.jpg" alt="Memory search results">
<figcaption><b>Figure 3-2</b> Memories: search box, space filter and result cards. (Console UI is in Chinese.)</figcaption>
</figure>

1. **Search area**: enter keywords. "Space" restricts results to `user/shared` or a `project/...` space. "Include deprecated and superseded" is checked by default, which is useful when investigating old memories.
2. **Result count**: how many memories this search matched.
3. **Result card**: content, type, revision, space, update time and current status.
4. **"View evidence and revisions"**: expands the detail; this is where you decide whether a memory is trustworthy.

### 3.3 Memory detail: evidence, revisions and correction

<figure class="shot tall" id="fig-3-3">
<img src="docs/images/manual/screenshots/03-memory-detail.jpg" alt="Memory detail page">
<figcaption><b>Figure 3-3</b> Memory detail: content, status, metadata, supporting evidence, source conversation, revision history, correction and deprecation. (Console UI is in Chinese.)</figcaption>
</figure>

1. **Memory content**: the text currently in effect.
2. **Status and confidence**: active, disputed, needs review and so on. Confidence is the model's judgment, not a legal fact.
3. **Metadata table**: space, source agent, source type (explicit / observed / inferred), attribution (user fact / user instruction / agent action), layer, revision, conditions, keywords, entities, creation and update time.
4. **Supporting evidence**: the verbatim quote. Open it to see the raw conversation it came from. Below that are revision history, a correction box, and "Deprecate this memory".

<div class="callout warn" markdown="1">
<div class="callout-title">Correction does not overwrite</div>
Saving "Correct this memory" creates a new revision; the old one stays in history. A mistake can be undone with `mem undo <MEMORY_ID>`. Deprecation works the same way: nothing is physically deleted.
</div>

### 3.4 Activity: conversations, extractions, recalls

The Activity page answers three different questions: **who uploaded what, what was extracted from it, and what was recalled into whom**.

<figure class="shot" id="fig-3-4">
<img src="docs/images/manual/screenshots/04-activity-conversations.jpg" alt="Activity page, conversations view">
<figcaption><b>Figure 3-4</b> Conversations: filter by agent and see each agent's last upload and last recall. (Console UI is in Chinese.)</figcaption>
</figure>

1. **Three views**: Conversations, Extractions and Recalls.
2. **Agent filter**: show only one agent's conversations.
3. **Recent activity bar**: each agent's "last upload / last recall". If you see recall but no upload, the capture hook may be broken.
4. **Conversation card**: a summary of the turn, which agent and project it came from, and whether it has been understood. Expand it to see the full text and the memories extracted from it.

<figure class="shot" id="fig-3-5">
<img src="docs/images/manual/screenshots/05-activity-extractions.jpg" alt="Activity page, extractions view">
<figcaption><b>Figure 3-5</b> Extractions: what each cognitive commit added, confirmed, updated, superseded or deprecated. (Console UI is in Chinese.)</figcaption>
</figure>

1. **The Extractions tab**: every "cognitive commit".
2. **One cognitive commit**: for example a "revision", meaning a memory was corrected. "Deprecated 1" on the right means this operation cascaded to 1 derived memory.
3. **The actual changes**: each memory shows status, type, content and source conversation. Here you can see whether the model added, confirmed or updated something.

<figure class="shot" id="fig-3-6">
<img src="docs/images/manual/screenshots/06-activity-recalls.jpg" alt="Activity page, recalls view">
<figcaption><b>Figure 3-6</b> Recalls: what each turn asked, how many memories matched, and which retrieval paths ran. (Console UI is in Chinese.)</figcaption>
</figure>

1. **The Recalls tab**: every injection.
2. **Question and hit count**: what the user asked in that turn, and how many memories were injected.
3. **Retrieval paths and hits**: `fulltext+vector+graph` means all three paths participated; the memories actually injected are listed below. If this is empty, the agent received no memory for that turn.

### 3.5 Graph: three views of the same memory

<figure class="shot graph" id="fig-3-7">
<img src="docs/images/manual/screenshots/07-graph-layered.jpg" alt="Memory graph, layered view">
<figcaption><b>Figure 3-7</b> Layered view: agent → raw conversation → episode → memories and entities, with light flowing along the extraction direction. (Console UI is in Chinese.)</figcaption>
</figure>

1. **Graph summary and "include deprecated"**: how many agents, conversations, episodes, memories, entities and relations the current graph contains. Include deprecated items when investigating historical questions.
2. **Control bar**: glow strength, the three views (layered / timeline / entities), "Replay by time" and "Reset view". Click any node to highlight its full provenance.

<figure class="shot graph" id="fig-3-8">
<img src="docs/images/manual/screenshots/08-graph-entities.jpg" alt="Memory graph, entity-relation view">
<figcaption><b>Figure 3-8</b> Entity-relation view: the network of people, projects, modules and tools, with relations written on the edges. (Console UI is in Chinese.)</figcaption>
</figure>

The entity view is good at answering "what is this thing connected to?". In a payments project, for example, `Aurora Shop` connects to `Northpay`, `Stripe`, `pnpm` and Li Na; edges read "owns", "uses", "decided" and so on. It shows **relations and their validity**, not mere co-occurrence.

<div class="callout tip" markdown="1">
<div class="callout-title">If the graph will not render</div>
The graph depends on WebGL. Remote desktops, virtual machines or browsers with hardware acceleration disabled may show a blank area. Open it in local Chrome or Safari first. If it is still blank, confirm the data with `mem doctor`, then look at browser settings. A blank graph does not mean the memories are gone.
</div>

### 3.6 Jobs and sync

<figure class="shot tall" id="fig-3-9">
<img src="docs/images/manual/screenshots/09-jobs-sync.jpg" alt="Jobs and sync page">
<figcaption><b>Figure 3-9</b> Jobs and sync: process the backlog, sync now, rebuild the index from Git, and inspect job errors. (Console UI is in Chinese.)</figcaption>
</figure>

1. **"Process up to 20 pending jobs"**: run a batch of extraction jobs immediately; useful right after configuring a model with a large backlog.
2. **"Sync now"**: pull from and push to the remote. A conflict stops the sync; it never force-pushes.
3. **"Rebuild index"**: rebuild Neo4j from Git without rewriting memory files. Use it after index corruption or an upgrade.
4. **Sync state**: synced / ahead / behind, plus the current index watermark and repository location.
5. **Recent jobs**: each extraction job's ID, status, attempt count, update time and error detail. For a failed job, read "error and details" first, then decide whether to retry or fix the configuration.

### 3.7 Access: credentials for your own agent

<figure class="shot" id="fig-3-10">
<img src="docs/images/manual/screenshots/10-access.jpg" alt="Access page">
<figcaption><b>Figure 3-10</b> Access: register a custom agent and view the connected list. (Console UI is in Chinese.)</figcaption>
</figure>

1. **Registration form**: only for agents you develop yourself. Claude Code, Codex, Cursor, OpenClaw and DSH should be connected from the terminal with `mem connect`.
2. **Name**: becomes `name@device`, for example `pixel-bot@studio-mac`.
3. **Type**: leave a custom agent as `generic`.
4. **Connected list**: shows type, device, connection time and validity; **it never shows the token**. The token lives in the local `agents/<name>.json` credential file; rerun `mem connect` to rebuild the configuration.

### 3.8 Settings: four kinds of external connection

<figure class="shot tall" id="fig-3-11">
<img src="docs/images/manual/screenshots/11-settings-models.jpg" alt="Settings page, model configuration">
<figcaption><b>Figure 3-11</b> Model and embedding configuration: presets, credentials and per-purpose assignment. (Console UI is in Chinese.)</figcaption>
</figure>

1. **Quick setup**: choose a provider, enter an API key, save and test. Presets marked "with embeddings" configure the embedding model too.
2. **Provider dropdown**: Volcengine Ark, DeepSeek, Qwen, OpenAI, Ollama and others.
3. **API key field**: when it says "already saved, leave blank", leaving it blank keeps the existing key. The key is never echoed back to the page.
4. **Status strip**: explains how to read the current model state.
5. **Purpose rows**: extraction, consolidation and embeddings can each point at a different provider and model. Without a special need, keep them on the same stack.

<figure class="shot tall" id="fig-3-12">
<img src="docs/images/manual/screenshots/12-settings-connections.jpg" alt="Settings page, Git and Neo4j">
<figcaption><b>Figure 3-12</b> GitHub repository and Neo4j connections. (Console UI is in Chinese.)</figcaption>
</figure>

1. **GitHub memory repository card**: current repository, sync state, last pull/push time. An empty private repository is recommended.
2. **Repository URL**: SSH or HTTPS. "Save and test" only checks connectivity and does not touch the remote; "Sync now" is what actually pulls and pushes.
3. **Neo4j card**: running state, address, entity/vector counts, whether it has caught up with Git. You can switch between "existing instance" and "managed locally".
4. **Connect an existing Neo4j**: enter an address such as `bolt://127.0.0.1:7687`, username, password and database name. After switching, it rebuilds automatically from Git; the archive is unaffected.

### 3.9 Maintenance: backup and diagnostics

<figure class="shot tall" id="fig-3-13">
<img src="docs/images/manual/screenshots/13-maintenance-doctor.jpg" alt="Maintenance page">
<figcaption><b>Figure 3-13</b> Maintenance: create a backup, run Doctor, and inspect the results. (Console UI is in Chinese.)</figcaption>
</figure>

1. **Create backup card**: a backup contains the full Git history, unpushed commits and pending jobs; it does not contain model keys or agent tokens.
2. **Destination directory**: must be a path on this machine, must not exist or must be empty, and must not be inside the memory repository.
3. **"Run Doctor"**: a read-only check. It does not modify files or contact a remote.
4. **Results**: repository, worktree, unpushed commits and runtime jobs each receive a status and a recommendation. Doctor's check descriptions are currently in English; that is the product's current state.

<h2 id="ch-4">4 Daily use: inspect, correct, deprecate, undo</h2>

### 4.1 You do not need to "maintain memory"

Alma is designed so that when things are working, you do nothing. The only habit worth building is this: **when an agent gets wrong something you are sure it had learned, look at the console instead of explaining it again**.

### 4.2 See what it remembers

Three ways:

```bash
mem recall "payment approach"          # the same recall result an agent receives
mem recall "payment approach" --json   # structured result with sources and scores
mem show <MEMORY_ID>                   # every detail of one memory
```

You can also search on the console's Memories page. Search combines full text, vectors and entities, so a different wording still finds it. If it does not, remove the space filter first, then check "include deprecated and superseded".

### 4.3 Tell it to remember something explicitly

Some things should be written immediately instead of waiting for the model to infer them from a conversation:

```bash
mem remember "Always reply in Simplified Chinese" --scope user
mem remember "This project uses pnpm; npm is forbidden" --scope project
mem remember "Do not touch the production database before Wednesday" --scope project --type todo
```

- `--scope user`: personal space, visible to all projects. Good for communication style and general preferences.
- `--scope project`: visible only inside the project mapped to the current folder. Good for technical choices and project conventions.
- `--type`: `fact`, `decision`, `convention`, `preference`, `experience`, `todo` and so on. If unsure, use the default, `fact`.

`mem remember` writes as the local user identity `user@device`; it never impersonates an agent.

### 4.4 Correct a memory

Console: Memories → search → "View evidence and revisions" → edit "Corrected content" → "Confirm correction".

Command line:

```bash
mem correct <MEMORY_ID> "Payment reconciliation is owned by Wang Lei, not Li Na"
```

A correction creates a new revision and keeps the old one. The next recall uses the new revision; history remains traceable.

<div class="callout tip" markdown="1">
<div class="callout-title">Write the complete new fact</div>
Do not write "not Li Na", a sentence that only expresses a difference. Both the model and a person need a memory that stands on its own. Write "Payment reconciliation is owned by Wang Lei", and keep any necessary conditions.
</div>

### 4.5 Deprecate and undo

```bash
mem forget <MEMORY_ID> --reason "This is out of date"
mem undo <MEMORY_ID>
```

Deprecation propagates along the provenance chain: a memory that depends entirely on a deprecated source is deprecated; one that loses only part of its support is marked for review. Nothing is deleted from disk, and it remains visible in Git history.

If the thing you need to deprecate is an entire raw conversation — for example, sensitive content captured by mistake — use the event ID:

```bash
mem forget-event <EVENT_ID> --reason "Captured by mistake"
```

Event IDs appear in the console's memory detail or Activity page, in the form `evt_...`. This deprecates that conversation and any memories derived **only** from it.

### 4.6 Handle duplicates and contradictions

- **Duplicates**: usually no manual merge is needed. The nightly pass merges semantically duplicate memories. If you need it done now, keep the more accurate one and deprecate the other.
- **Contradictions**: first decide which one has time or conditions on its side; correct the right one and deprecate the wrong one. Do not leave both for the model to guess.
- **An agent recorded its own action as your preference**: check "attribution" in the detail. If an `agent_action` is being treated as a `user_fact`, correct or deprecate it directly.

### 4.7 Projects are bleeding into each other

First check each memory's space:

- `user/shared` is supposed to be visible across projects. If you do not want that, change it to a project memory.
- Two projects may share one Git remote, or sit under the same parent directory without a `.agent-memory.json`, and therefore be recognized as the same project.
- To force them apart, put `.agent-memory.json` at the project root:

```json
{"project": "my-shop", "project_id": "proj_my_shop"}
```

New conversations take effect immediately. Existing memories do not move automatically; correct their space or write them again when needed.

### 4.8 When to ask an agent for help

| What you want | Do it yourself | Hand to an agent |
|---|---|---|
| Change the text of one memory | Console or `mem correct` | Yes, but give it the memory ID |
| Work out why recall missed | Read the Recalls view | Good fit: ask the agent to inspect logs and doctor |
| Clean up dozens of stale memories | Not by hand | Good fit, but every item must be confirmed; no bulk delete |
| Fix Neo4j / model / sync | Follow Chapter 11 | Good fit: diagnose first, then act |
| Move to a new computer | Follow Chapter 8 | Good fit: let the agent execute and verify |

<h2 id="ch-5">5 Several agents sharing one memory</h2>

### 5.1 Support matrix

| Agent | Recall every turn | Capture every turn | How to connect | Notes |
|---|---|---|---|---|
| Claude Code | Yes | Yes | `mem connect claude` | Edits `~/.claude/settings.json`; restart required |
| Codex | Yes | Yes | `mem connect codex` | First run `/hooks` inside Codex to trust the hooks |
| Cursor | Yes (delivered at the first tool call) | Yes | `mem connect cursor` | Cursor does not allow injection before sending |
| OpenClaw | Yes | Yes | `mem connect openclaw` | Plugin-based; restart the gateway |
| DeepSeek Harness | Yes | Yes (experimental) | `mem connect dsh` | Add two lines to the profile when prompted |
| Custom agent | Implement it yourself | Implement it yourself | `mem connect generic --name ...` | See Chapter 10; submit text directly when there is no transcript file |

### 5.2 Connect an agent

```bash
mem connect claude
mem connect codex
mem connect cursor
mem connect openclaw
mem connect dsh
```

Add `--name` to distinguish multiple instances of the same agent, for example `mem connect claude --name claude-work`. The defaults are `claude-code`, `codex`, `cursor` and so on.

When connecting, Alma:

1. Creates an identity and token under `~/.agent-memory/agents/` (never inside the memory repository).
2. Modifies the agent's configuration file and leaves a backup in `~/.agent-memory/config-backups/<TIMESTAMP>/`.
3. Registers four events: session start, recall before each turn, late delivery after a tool call, and capture after each turn.

### 5.3 How to verify each agent

**Claude Code**

1. Quit Claude Code completely and reopen it.
2. In a new session, state something specific: "Remember: the deploy script is `scripts/deploy.sh`; do not run `make deploy` directly."
3. Open another new session and ask: "Where is the deploy script?"
4. Activity → Conversations in the console should show two turns for `claude-code@<DEVICE>`; the second turn's Recalls entry should contain that memory.

**Codex**

1. Reopen Codex.
2. Run `/hooks` in a session and trust the hooks Alma wrote. Without trust they do nothing.
3. Repeat the "say it once → ask in a new session" test.
4. If there is no record at all, check whether `~/.codex/hooks.json` exists, and whether `mem doctor` reports no activity for that agent.

**Cursor**

1. Restart Cursor.
2. Ask a question that requires reading a file or running a command, so the agent makes at least one tool call — that is when memory is delivered.
3. The console should show recall and capture for `cursor@<DEVICE>`.

**OpenClaw**

1. `mem connect openclaw` copies the plugin to `~/.agent-memory/plugins/openclaw` and attempts `openclaw plugins install --link ...`.
2. If it reports that the `openclaw` command was not found, install and enable the plugin manually as instructed.
3. Restart the OpenClaw gateway.

**DeepSeek Harness**

`mem connect dsh` prints two configuration lines that must go into the dsh profile's `cordis.patch.yml`. This integration is experimental; reconfirm it after upgrading dsh.

### 5.4 Rules for several agents working at once

- **Memory is shared; conversations are not.** Claude Code's raw conversation does not appear directly in Codex's context unless it was extracted into a memory.
- **Project space comes first.** Two agents share project memories only when they work in the same project folder; preferences in `user/shared` are visible to every project.
- **No repeated injection within a session.** By default the same memory is not pushed into the same session again for 24 hours.
- **Writes affect each other.** If Codex corrects a memory, Claude Code receives the new revision on its next turn. That is a feature, not a conflict.
- **Different devices, different origins.** The same memory edited on two computers syncs through Git; conflict handling is in Chapter 8.

### 5.5 A typical split: design, implementation, review

1. In Claude Code, settle the interface: "Payment callbacks always go through `/v1/payments/callback` and must be signature-verified."
2. That decision becomes a project memory.
3. Codex implements the refund endpoint and receives the decision before it starts; you do not explain it again.
4. Codex finds that the signature library version is incompatible and records an experience: "Use `northpay-signature@2`; 1.x does not support SHA-256."
5. When Cursor edits the frontend it receives both, and does not reconnect the old signature library.

<div class="callout tip" markdown="1">
<div class="callout-title">Make sharing actually happen</div>
Make sure the agents open the **same project folder** (or the same Git repository), and that they run on the same device or sync through the same GitHub memory repository. Installing several agents on one computer does not automatically share project memories from different folders.
</div>

<h2 id="ch-6">6 Project detection and privacy</h2>

### 6.1 How Alma recognizes a project

Alma uses the folder the agent is working in and matches in this order; the first match wins:

1. A `.agent-memory.json` in the current or a parent directory.
2. Otherwise, the Git repository: with a remote, **the same remote** means the same project across computers; without a remote, the local path is used.
3. Otherwise, the folder itself; subfolders are folded into a known parent project.

The user home directory and the filesystem root are never treated as projects. Project memories are recalled only inside that project space and do not leak across projects.

### 6.2 Pin a project with a marker file

Create `.agent-memory.json` at the project root:

```json
{
  "project": "aurora-shop",
  "project_id": "proj_aurora_shop"
}
```

- `project` is the display name; `project_id` is optional. When omitted, a stable ID is generated from the name.
- To merge ordinary folders on two computers, use `mem projects attach <PROJECT_ID> <FOLDER>`.
- To see the currently recognized projects, run `mem projects`.

<div class="callout warn" markdown="1">
<div class="callout-title">The marker file also affects privacy</div>
The `privacy` field in the same file has high priority, and **a mistake is treated as the strictest setting**. See 6.3.
</div>

### 6.3 Privacy: off and local

Put `.agent-memory.json` in any folder and add `privacy`:

```json
{"privacy": "off"}
```

| Value | Capture | Recall | Remote model | When to use |
|---|---|---|---|---|
| Absent / `normal` | Normal | Normal | Allowed | Default |
| `"off"` | Not captured at all | Still works, local embeddings by default | Not involved | Customer data, corporate intranet, temporary sensitive folders |
| `"local"` | Captured, but stays on this machine | Normal, local embeddings by default | Forbidden; local model only | Personal journals, unreleased projects |

Private folders default to `"embedding": "local"`. Without a local embedding provider, vector recall is skipped and recall falls back to full-text, entities, time and episodes; neither the question nor private memory text is sent to a remote embedding service. To accept that risk and keep full semantic recall, opt in explicitly:

```json
{"privacy": "local", "embedding": "remote"}
```

`"embedding": "skip"` disables the vector route entirely.

Explicit `mem remember` is never refused: in a `local` / `off` folder it writes to the local `private_memories/` area by default and is not pushed. Add `--share` to write it to the synced memory repository. Private memories remain searchable on this device; they just do not sync to other devices.

A `privacy` marker in the user home applies to every folder below it; one at a project root affects only that project. **The first matching marker wins**; Alma does not keep looking upward.

<div class="callout danger" markdown="1">
<div class="callout-title">Privacy markers fail closed</div>
If `.agent-memory.json` is not valid JSON, or `privacy` has an unknown value (for example `"false"`, `"no"` or `"private"`), Alma treats it as `off`: nothing is captured. This is deliberate safety design. If a folder "remembers nothing", check the marker file for a mistake first.
</div>

### 6.4 Local mode needs a local model

`"local"` means conversations are never pushed or sent to a remote model. Extraction and consolidation must therefore run on a local model. Recall questions and memory vector backfill also use only a local embedding provider; without one, the vector route is skipped. Ollama works. If a cloud model is configured, Alma will not send the content out, but it also will not produce new memories. To give local folders memory, run:

```bash
mem model use ollama
mem model test extract
```

Or accept "store the raw text, extract nothing" and process the backlog after switching to a local model later.

`mem doctor` (or Doctor in the console) checks the project folders it knows about: if a `local`/`off` folder only has a remote embedder configured, it warns that semantic recall is degraded there and explains how to opt in or switch to a local embedding model.

### 6.5 Privacy checklist

- [ ] Customer data, contracts and identity documents live in folders marked `"off"`.
- [ ] Unreleased project folders are marked `"local"`.
- [ ] Every `.agent-memory.json` is valid JSON (check with `python3 -m json.tool`).
- [ ] API keys, tokens and passwords never appear in conversations that will be captured.
- [ ] The memory repository is private.
- [ ] The console is not showing sensitive memories while screen-sharing or recording.

<h2 id="ch-7">7 Models and embeddings: configure, test, change</h2>

### 7.1 What Alma uses models for

| Purpose | When it is called | What happens without it |
|---|---|---|
| Extract | After every turn, to decide what to remember and how to merge it with old memories | Raw text is stored, but no new memories are produced |
| Consolidate | Every night, to merge, distill and flag contradictions | Memory becomes larger and more fragmented, but remains basically usable |
| Embedding | Semantic matching during recall, and indexing memories | Only full-text and entity recall; a paraphrase may not find it |

The three can be configured separately. On a tight budget, configure extraction at minimum; embeddings noticeably improve cross-language and synonymous phrasing.

### 7.2 Presets

| Preset | Model | Embeddings | Key required | Notes |
|---|---|---|---|---|
| `ark` | `deepseek-v4-1-flash` | `doubao-embedding-vision` | Yes | One key configures everything; recommended for Chinese |
| `deepseek` | `deepseek-chat` | None | Yes | Cheap; configure embeddings separately |
| `qwen` | `qwen-plus` | `text-embedding-v4` | Yes | Stable access from China |
| `openai` | `gpt-4o-mini` | `text-embedding-3-small` | Yes | Requires access to OpenAI |
| `ollama` | `qwen2.5:7b` | None | No | Fully local; quality depends on the machine |
| `claude-cli` | Borrows Claude Code | None | No | Consumes subscription quota |
| `codex-cli` | Borrows Codex | None | No | Consumes subscription quota |

```bash
mem model presets
mem model status
mem model use ark --key <YOUR_KEY>
mem model test extract
mem model test embedding
```

`mem model use ark` configures both the extraction model and the embedding model. `mem model test embedding` makes a real embedding call and returns the model name and dimensions.

### 7.3 A custom OpenAI-compatible service

```bash
mem model set --url https://api.example.com/v1 --model my-model --key <KEY> --name my-provider
mem model embedding my-provider my-embedding-model
mem model test extract
```

The service must be compatible with `/chat/completions`; the embedding service must be compatible with `/embeddings`. Local vLLM, LM Studio and Ollama all work this way.

### 7.4 Change models safely

Changing the extraction model usually has no side effects; **changing the embedding model invalidates existing vectors**, because vector spaces from different models are not comparable.

Recommended order:

```bash
mem backup ~/Backups/alma-before-model-change
mem model use <NEW_PRESET> --key <KEY>
mem model test extract
mem model test embedding
mem rebuild --vectors
```

`mem rebuild --vectors` clears the current vectors and lets the background workers recompute them with the new model. Text that is already cached is not sent again; uncached text incurs model charges. The memories themselves are unaffected.

<div class="callout tip" markdown="1">
<div class="callout-title">Avoid paying to rebuild vectors</div>
Change only the extraction model first and keep the old embedding model. In the console under Settings → model purposes, point "extract" and "embeddings" at different providers. Switch embeddings when the budget allows.
</div>

### 7.5 Budget control

```bash
mem config set model_budget.daily_calls 200
mem config set model_budget.daily_tokens 300000
mem config set model_budget.daily_calls 0     # 0 disallows calls for the rest of the day
```

When a limit is reached, new extraction jobs fail and record the reason, then recover automatically the next day. `mem config show` displays the current budget and every setting.

### 7.6 Model failure reference

| Error / symptom | Meaning | Fix |
|---|---|---|
| `HTTP 401` | Invalid or expired key | Run `mem model use ... --key` again, then test |
| `HTTP 403` | The key lacks access to this model, or a regional restriction | Enable the model in the provider console / change region |
| `HTTP 404` | Wrong model name or base URL | Check the preset; for a custom service check the `/v1` suffix |
| `HTTP 429` | Rate limited or out of quota | Reduce concurrency/budget, or switch models |
| `request failed (TimeoutError)` | Network or service timeout | Check the network; retry `mem model test` later |
| `model returned invalid JSON` | The model did not follow the output format | Use a stronger model, or retry with `mem process` |
| `command 'claude' was not found on PATH` | Borrowing a CLI that is not available | Install the CLI, or switch to an API key |
| `daily model call budget exceeded` | Daily budget reached | Raise the budget or wait until tomorrow |
| `no model configured for 'extract'` | No extraction model configured | Run `mem setup` or `mem model use` |

Logs never contain the full prompt or the key. When diagnosing, read the error type in the job detail.

<h2 id="ch-8">8 Git repository, multiple devices and sync</h2>

### 8.1 What is inside the memory repository

```text
events/<agent@device>/<session>/   raw conversations, never rewritten
memories/                          current memories
revisions/<memory-id>/             every revision of every memory
entities/                          people, projects, modules, tools
episodes/                          episodes: goal, steps, outcome
relations/                         entity relations and validity
commits/                           cognitive commit records
deprecations/                      deprecation records
projects/  agents/                 project and agent identities (no tokens)
```

It is an ordinary Git repository, so `git log` and `git diff` work directly. Every change is a commit authored by `agent@device` or `user@device`, which is why it can answer "who learned what, and when".

### 8.2 Create and connect a private repository

1. Create an **empty** private repository on GitHub. Do not add a README, .gitignore or license.
2. Configure SSH (recommended):

```bash
ssh-keygen -t ed25519 -C "alma@<YOUR_DEVICE>"   # if you do not have a key yet
cat ~/.ssh/id_ed25519.pub                        # add it at GitHub → Settings → SSH keys
ssh -T git@github.com                            # expect "successfully authenticated"
```

3. Set the remote in Alma and push:

```bash
mem setup            # enter the repository URL at step 4
# or
mem config set ...   # not applicable; use the console: Settings → GitHub memory repository
mem push
```

"Save and test" in the console only checks that the address is reachable; "Sync now" performs the real pull/push. After the first push, refreshing GitHub should show `events/`, `memories/` and the other directories.

### 8.3 A second computer

1. Complete Chapter 2 on the new computer (bootstrap, but do not rush into setup).
2. Run `mem setup`, choose a different device name (for example `laptop`), and configure models as needed.
3. At step 4, enter the **same** GitHub repository URL.
4. After startup the Hub pulls the remote history and rebuilds the local Neo4j.
5. Use `mem status` and `mem db status` to confirm `in_sync` is `true`.

<div class="callout tip" markdown="1">
<div class="callout-title">The same repository is not the same project</div>
A project's cross-device identity comes from the project's own Git remote or `.agent-memory.json`. The memory repository's remote only syncs memories; it does not decide project membership. If the project path differs on the new computer, use `mem projects attach <PROJECT_ID> <FOLDER>` to attach it to the existing project.
</div>

### 8.4 Sync rhythm

- Pull once at startup.
- Pull every 4 hours (`mem config set sync.pull_hours`).
- Push after the nightly consolidation (`mem config set consolidate.hour`).
- Manually: `mem sync`, `mem pull`, `mem push`.

What the sync states mean:

| State | Meaning | What to do |
|---|---|---|
| `not_configured` | No remote configured | Use locally, or set an address in Settings |
| `synced` | Local and remote agree | Nothing |
| `pending` | Local commits are unpushed, or the remote has new commits | `mem sync` |
| `offline` | Cannot reach the remote | Check network, SSH key and repository permissions |
| `conflict` | The same file changed on both sides | Do not force-push; see 8.5 |

### 8.5 Sync conflicts

Alma rebases when pulling. On a conflict it aborts, preserves local changes, and reports something like:

```text
Remote changes conflict with local memory; local changes were preserved.
```

Correct order:

```bash
mem backup ~/Backups/alma-before-conflict
cd ~/.agent-memory/repository
git status
git log --oneline --left-right --graph HEAD...origin/main
```

Then ask an agent to merge file by file. The principle: **keep raw conversations from both sides; resolve memory conflicts by time and evidence; never delete any event**.

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Resolve a sync conflict</div>
`~/.agent-memory/repository` has a Git sync conflict. Back it up to `~/Backups/alma-conflict-<DATE>` first, then resolve it. Constraints:

1. Do not run `git push --force`. Do not discard either side with `git reset --hard`.
2. Every raw conversation under `events/` must be preserved. If the same event exists on both sides, keep the more complete copy and explain why in the commit message.
3. For conflicts in `memories/` and `revisions/`, decide by `updated_at` and evidence. If you cannot decide, keep both, mark the older one `review`, and do not delete it.
4. After resolving, run `mem rebuild` and `mem doctor`, and confirm Neo4j caught up with Git.
5. Send me the list of resolved files and your reasoning; wait for my confirmation before `mem push`.
</div>

### 8.6 When the repository grows

Raw conversations keep accumulating. Git can handle it, but clones get slower. Recommendations:

- Never put large files, model weights or screenshots into the memory repository.
- Run `git gc` periodically inside the repository, and never rewrite history by hand while the Hub is running.
- If you truly need to compact history, back up first and accept that old commits cannot be removed from copies that have already been cloned.

<h2 id="ch-9">9 Backup, restore and disaster scenarios</h2>

### 9.1 Backup

```bash
mem backup ~/Backups/alma-2026-11-06
```

Requirements:

- The destination must not exist, or must be empty.
- It must not be inside the memory repository.
- The backup contains the Git worktree, full history, unpushed commits, pending jobs and configuration (without keys).
- Model keys, agent tokens and completed model logs are not included.

Back up at these moments: before changing models or embeddings, before upgrading Alma, before resolving a sync conflict, before large-scale memory cleanup, and before moving computers.

### 9.2 Restore from a backup

Restore into a **new empty directory**; do not overwrite a home that is in use:

```bash
mem restore ~/Backups/alma-2026-11-06 ~/.agent-memory-restored
```

Then start against the new directory and verify:

```bash
mem --home ~/.agent-memory-restored status
mem --home ~/.agent-memory-restored doctor
```

Only after that should you decide whether to replace `~/.agent-memory` with it. A restore does not recreate remote addresses or keys; reconfigure the GitHub repository and model keys.

### 9.3 Disaster reference

| Scenario | Data lost? | Action |
|---|---|---|
| Neo4j crashes / index corrupt | No; Git has everything | `mem db stop` → `mem db install` (or `start`) → `mem rebuild` → `mem stop && mem start` |
| `~/.agent-memory` deleted by mistake | Lost locally; the remote has it | Bootstrap + setup again and enter the same GitHub repository |
| Laptop lost | The remote has it | Install on a new machine, setup with the same repository; immediately rotate the GitHub password and model keys |
| Memory repository corrupt, remote healthy | No | Rename `~/.agent-memory/repository` aside, then clone / setup again |
| Remote deleted by mistake | The local copy has it | `mem push` from this machine to a new repository, or restore a backup |
| A batch of memories deprecated by mistake | No | `mem undo <MEMORY_ID>` one by one, or restore the files from Git history |
| API key leaked | It may be abused | Revoke it in the provider console immediately, issue a new key, and check the memory repository history for the key |
| Agent token leaked | It may be abused outside this machine | Remove and reconnect the agent (see 12.4) |

### 9.4 Post-restore acceptance

- [ ] `mem doctor` reports no `error`
- [ ] `mem db status` reports `in_sync` as `true`
- [ ] The console's memory count is close to the pre-backup count
- [ ] Three randomly chosen memories still have their evidence and source conversations
- [ ] At least one agent can recall and capture normally
- [ ] The GitHub repository can pull and push normally

<h2 id="ch-10">10 Connect an agent you wrote yourself</h2>

### 10.1 Registration and credentials

```bash
mem connect generic --name my-agent
```

Credentials are written to `~/.agent-memory/agents/my-agent.json`:

```json
{"agent_id": "my-agent@studio-mac", "token": "mem_...", "hub_url": "http://127.0.0.1:8787"}
```

The token is stored in the local `agents/<name>.json` credential file; the console does not display it again. Rerun `mem connect` to rebuild the configuration. Every request carries `Authorization: Bearer <TOKEN>`. Never put the token into a code repository, a log or a chat.

### 10.2 Before each turn: recall

```http
POST /v1/hook/recall
Authorization: Bearer <TOKEN>
Content-Type: application/json

{
  "session_id": "SESSION_ID",
  "prompt": "the user's input for this turn",
  "cwd": "/current/working/directory"
}
```

Response:

```json
{"context": "<memory_context>…</memory_context>"}
```

Put `context` into this turn's context verbatim; if it is empty, add nothing. Use a 1.5-second timeout: on failure inject nothing, and never block the conversation.

If your agent can only inject at the first tool call, send `"mode": "prepare"`, then call:

```http
POST /v1/hook/mid
{"session_id": "SESSION_ID"}
```

to retrieve the prepared context.

### 10.3 After each turn: submit

```http
POST /v1/turns
Authorization: Bearer <TOKEN>
Content-Type: application/json

{
  "session_id": "SESSION_ID",
  "cwd": "/current/working/directory",
  "turns": [{
    "native_turn_id": "unique turn ID in your system",
    "user_text": "the user's exact words",
    "assistant_text": "the agent's final reply",
    "tools": [{"name": "Bash", "summary": "pnpm test (exit 0)"}],
    "occurred_at": 1767225600
  }]
}
```

- `native_turn_id` is the idempotency key. A repeated submission is recognized as a duplicate, so retries are safe.
- `tools` is optional, but valuable in troubleshooting conversations.
- `occurred_at` is Unix seconds; if omitted, server time is used.

**Agents without a transcript file (for example Trae)** do not need a new parser: their Stop hook can submit the turn text directly to `/v1/hook/capture`.

```http
POST /v1/hook/capture
Authorization: Bearer <TOKEN>
Content-Type: application/json

{
  "session_id": "SESSION_ID",
  "cwd": "/current/working/directory",
  "text_content": "The agent's final reply",
  "last_assistant_message": "The agent's final reply",
  "native_turn_id": "optional idempotency id"
}
```

You can also call `/v1/turns` directly. The only difference is the entry point: `/v1/hook/capture` parses a file when `transcript_path` is present, and otherwise treats the text as one turn. `text_content` is stored as the assistant reply; if the agent also knows the user's message, send it as `user_text`. Without `native_turn_id`, the Hub derives one from the content hash, so submitting the same turn twice does not create duplicates.

### 10.4 When the Hub is unreachable: offline spool

Write the same `turns` request to `~/.agent-memory/spool/<ANY_NAME>.json`:

```json
{"agent_id": "my-agent@studio-mac", "action": "turns", "body": {"session_id": "...", "cwd": "...", "turns": []}}
```

The Hub submits it automatically when it recovers. Do not delete spool files yourself unless you are sure they were processed.

### 10.5 Minimal integration loop (pseudocode)

```python
context = post("/v1/hook/recall", {
    "session_id": session_id, "prompt": user_text, "cwd": os.getcwd()
}, timeout=1.5).get("context", "")
messages = ([{"role": "system", "content": context}] if context else []) + history
reply = my_agent.run(messages)
post("/v1/turns", {
    "session_id": session_id, "cwd": os.getcwd(),
    "turns": [{"native_turn_id": turn_id, "user_text": user_text,
               "assistant_text": reply, "occurred_at": int(time.time())}]
})
```

### 10.6 Integration self-check

- [ ] `POST /v1/hook/recall` returns 200; `context` may be empty but does not error.
- [ ] `POST /v1/turns` returns accepted and a record appears in the console's Conversations view.
- [ ] The second turn recalls a memory written by the first.
- [ ] When the Hub is stopped the request fails, but your agent still answers normally.
- [ ] Spool files are cleared after the Hub recovers.
- [ ] The token never appears in logs.

<h2 id="ch-11">11 Troubleshooting matrix</h2>

### 11.1 The five-minute triage

Work in order; do not reinstall first:

```bash
mem status
mem doctor
curl -s http://127.0.0.1:8787/health
tail -n 80 ~/.agent-memory/logs/hub.log
tail -n 80 ~/.agent-memory/logs/hook.log
mem db status
```

- `mem status` tells you whether a model is configured, how many memories exist, and how far sync has progressed.
- `mem doctor` returns actionable checks; read `message` and `action` directly.
- `/health` confirms the service process.
- `hub.log` shows backend exceptions; `hook.log` shows agent-side call failures.
- `mem db status` shows whether Neo4j has caught up with Git.

### 11.2 Installation and startup

| Symptom | Check first | Fix |
|---|---|---|
| `mem` command not found | PATH | `export PATH="$HOME/.agent-memory/.venv/bin:$PATH"` |
| `mem setup` exits midway | Terminal output | Rerun `mem setup`; entered values are kept; do not delete the home |
| Port 8787 is in use | `lsof -nP -iTCP:8787 -sTCP:LISTEN` | Stop the process, or `mem start --port 8790` and make sure the hooks use the new port |
| Service exits immediately after start | `~/.agent-memory/logs/hub.log` | Usually broken dependencies, a busy port or home permissions; fix per the log, then `mem start` |
| No start at login | `mem service status` | `mem service install`; on macOS check `~/Library/LaunchAgents/com.agent-memory.hub.plist` |
| ImportError after upgrade | venv and code out of sync | Re-run `pip install -e .` in the repository, then restart the service |

### 11.3 Capture and recall

| Symptom | Check first | Fix |
|---|---|---|
| No records from an agent at all | Was the agent restarted? | Restart it; run `/hooks` in Codex; in Cursor trigger one tool call first |
| Recall but no capture | Does `mem doctor` warn that the capture hook may be broken? | Read `hook.log`; run `mem connect <AGENT>` again |
| Capture but empty recall | Recalls view and memory spaces | Confirm the memory is in the same project space; confirm it exists |
| Recalled content is irrelevant | Query wording, embedding configuration | `mem model test embedding`; check whether only full-text recall is working |
| Conversations marked "not understood" | Model configuration, job errors | `mem model test extract`; retry with `mem process` |
| A folder is never captured | `.agent-memory.json` | Check whether `privacy` is `off` or misspelled (a mistake becomes off) |
| The same session gets repeated injections | `recall.dedup_hours` | Default is 24 hours; raise it, but do not disable it |
| A subfolder is not recognized as a project | Project rules | Add `.agent-memory.json` at the project root; inspect with `mem projects` |

### 11.4 Models and embeddings

| Symptom | Check first | Fix |
|---|---|---|
| Every job fails with 401/403 | Key and permissions | Reconfigure the key; confirm the model is enabled |
| 404 | Base URL and model name | Check the preset; for custom services watch the `/v1` suffix |
| 429 | Quota / rate limit | Lower the budget or switch models; wait for recovery |
| Embedding test fails | Does the provider support embeddings? | Switch to a preset with embeddings, or specify an embedding model separately |
| Recall got worse after changing embedding models | Were vectors rebuilt? | `mem rebuild --vectors`, then wait for backfill |
| Budget errors | `model_budget` | `mem config show`; raise the limit or wait until tomorrow |
| Borrowed CLI fails | Is the command present and logged in? | `which claude` / `which codex`; run it manually once in a terminal |

### 11.5 Neo4j and the index

| Symptom | Check first | Fix |
|---|---|---|
| Overview says "Neo4j is not running" | `mem db status` | `mem db install` (or `mem db start` if installed), then `mem stop && mem start` |
| "Behind Git" | `graph_watermark` and `git_head` | `mem rebuild`; a restart also catches up automatically |
| Graph blank but lists work | WebGL / browser | Use a local browser; a blank graph does not mean data loss |
| Vector count is 0 | Is an embedding model configured? | Configure it, then `mem rebuild --vectors` |
| Still using the old database after `mem db connect` | Did the service reload? | The console hot-switches; after a CLI connect, run `mem stop && mem start` when prompted |
| Neo4j password forgotten | Local secret storage | Do not edit the database by hand; reinstall the locally managed instance, or reset the existing instance password and reconnect |

### 11.6 Sync and Git

| Symptom | Check first | Fix |
|---|---|---|
| `offline` | Network, SSH, permissions | `ssh -T git@github.com`; `git -C ~/.agent-memory/repository remote -v` |
| `pending` never clears | Are there local commits? | `mem sync`; inspect `git status` |
| `conflict` | Which files conflict? | Follow 8.5; never force-push |
| Push rejected (non-fast-forward) | The remote has new commits | `mem pull`, then `mem push` |
| Repository too large | Large files in history | Do not delete events; use `git gc`; if necessary migrate to a new repository |
| History looks wrong after a new device joins | Is it the same repository? | Confirm the URL; check `mem db status` for catch-up |

### 11.7 Jobs, consolidation and performance

| Symptom | Check first | Fix |
|---|---|---|
| Pending jobs keep growing | Is the model usable? Budget? | Fix the model; run a batch with `mem process` |
| Jobs fail with an empty error | Job detail / `hub.log` | Often a network timeout; retry; if it persists, switch models |
| Nightly consolidation did not run | Was the computer on? Was the service running? | It runs at local `consolidate.hour` (default 03:00); a shutdown misses it |
| Memories keep growing and duplicating | Is consolidation running? | Trigger `mem consolidate` manually; check that the model is usable |
| Console is slow | Memory / graph size | Narrow the search; the graph loads in batches; clear browser cache |
| Disk usage grows | `du -sh ~/.agent-memory/*` | Mostly Git history and Neo4j; back up, then `git gc`; never delete events |

### 11.8 Permissions and security

| Symptom | Check first | Fix |
|---|---|---|
| `Permission denied` writing the home | Directory ownership | `ls -ld ~/.agent-memory`; fix ownership; never run with sudo |
| Hook execution fails | Paths / permissions in `hook.log` | Confirm the venv path exists; run `mem connect` again |
| Console refuses access | Local origin and Host header | Open it from `127.0.0.1` on this machine; remote administration needs an admin token |
| A key appears in memory | Search the repository | Revoke the key immediately; handle history per 12.5 |
| Agent token no longer valid | Removed or reinstalled? | `mem connect <AGENT> --remove`, then reconnect |

<h2 id="ch-12">12 Privacy and security</h2>

### 12.1 Data boundaries

- The memory repository, Neo4j, model keys and agent tokens all live on this machine.
- The console and admin API listen only on `127.0.0.1` and validate the `Host` header, so a web page cannot reach them through DNS rebinding.
- Remote administration requires the token in `~/.agent-memory/admin-token`; it is not recommended by default.
- Neo4j listens only locally; its password is randomly generated and kept in local secret storage.
- Model keys and agent tokens never enter the memory repository.

### 12.2 Redaction

Before writing to the memory repository, sending to a model, or storing a recall log, Alma recognizes and replaces common secret formats: API keys, bearer tokens, private-key blocks and so on. It reduces accidental leaks, but it is **not a vault** and cannot catch every sensitive value:

- Do not type passwords, identity numbers or bank card numbers into conversations.
- Do not paste an entire `.env` file to an agent.
- Redacted content may still contain business-sensitive information.

### 12.3 Privacy modes

See Chapter 6. One reminder: a malformed `privacy` value is treated as `off`. That is deliberate fail-closed design.

### 12.4 Handling a leaked token or key

1. **Model key leaked**: revoke it in the provider console immediately, create a new key, run `mem model use ... --key <NEW_KEY>`, then `mem model test`.
2. **Agent token leaked**: `mem connect <AGENT> --remove`, then `mem connect <AGENT>` to regenerate; the old token stops working immediately.
3. **Admin token leaked**: run `mem admin-token rotate`. If the Hub is running, it generates a new token immediately and the old one stops working; if it is not running, the new token is written locally and takes effect on the next start. Do not just delete `~/.agent-memory/admin-token`: that file is a copy, and the Hub would read the old token from its secret store on restart.
4. **GitHub credentials leaked**: revoke the SSH key / PAT, reconfigure, and check the repository for suspicious commits.
5. **A key appears in the memory repository**: revoke the key first, then assess history. Ordinary Git history cannot be guaranteed removed from cloned or forked copies; the safest path is a new repository containing only clean content.

### 12.5 The limits of Git history

Alma keeps full history in Git. That is the source of traceability, and also a privacy constraint:

- Deprecating a memory does not remove it from history.
- Deleting a file and committing does not remove it from old commits.
- Copies that have already been cloned or forked are outside your control.

Therefore, **keep sensitive content out of the memory repository** rather than trying to delete it afterward. Using `off` / `local` to prevent capture at the source is more reliable than any cleanup.

### 12.6 Security checklist

- [ ] The memory repository is private.
- [ ] `mem status` and the console do not expose tokens.
- [ ] `~/.agent-memory` is readable and writable only by your user (usually 700).
- [ ] Sensitive console pages are not open while sharing your screen.
- [ ] Model keys exist only on this machine, never in scripts or a repository.
- [ ] Sensitive folders are marked `off` or `local`.
- [ ] After changing or losing a device, old keys and tokens have been revoked.

<h2 id="ch-13">13 Let an agent repair it: six copy-ready prompts</h2>

### 13.1 Principles

Agents can greatly reduce troubleshooting effort, but they need boundaries:

- **Diagnose before acting.** Require evidence first (command output, logs, `mem doctor` results), then a proposal.
- **Confirm irreversible actions first.** Deleting, `git push --force`, `git reset --hard`, rewriting remote history and revoking keys must all be approved by you.
- **Back up first.** Before changing models, resolving conflicts or bulk cleanup, run `mem backup`.
- **Never paste keys into chat.** Let the agent read them from environment variables or local configuration files.
- **Verify after every change.** Require `mem doctor`, `mem selftest` and the relevant functional check.

| Action | Who may do it | Confirmation |
|---|---|---|
| Read logs, `mem status/doctor/db status` | Agent | Not needed |
| Restart the service, `mem rebuild` | Agent | Tell me first |
| Change model configuration or embeddings | Agent | Required (may incur cost) |
| Correct or deprecate one memory | Agent | Required, with the memory ID |
| Bulk deprecation, deleting files, rewriting Git history | You only | Per-item confirmation required |
| `git push --force`, deleting the remote repository | You only | Never delegate |

### 13.2 Prompt one: install and accept

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Install and produce an acceptance report</div>
Install Alma on this computer and complete the acceptance steps in Chapter 2 of the manual. Requirements:

1. Check Python 3.12, Git, disk space and network first, and list the results.
2. Clone `https://github.com/cxy2881699/alma-memory-system.git` to `~/src/alma-memory-system`.
3. Run `python3.12 install/bootstrap.py ~/.agent-memory`.
4. Run `mem setup --yes --device-name <DEVICE_NAME> --model none --no-start`; do not configure a model or connect an agent yet.
5. Run `mem start`, `mem status`, `mem doctor`, `mem db status` and `mem selftest`, and send me the complete output.
6. Tell me which checks passed, which failed, and the next command for each failure.

Do not use sudo, do not delete an existing `~/.agent-memory`, and do not connect any remote repository.
</div>

### 13.3 Prompt two: the agent does not remember

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Diagnose "the agent does not remember"</div>
My <AGENT_NAME> does not seem to use Alma's memory. Do a read-only diagnosis; do not modify configuration:

1. Run `mem status`, `mem doctor` and `mem db status`.
2. Read the last 100 lines of `~/.agent-memory/logs/hook.log` and look for `recall`, `capture`, `spooled` and `error`.
3. Check whether the agent's configuration file exists and contains Alma's hooks: Claude Code uses `~/.claude/settings.json`, Codex uses `~/.codex/hooks.json`, Cursor uses `~/.cursor/hooks.json`.
4. Check the most recent backup time under `~/.agent-memory/config-backups/` to confirm the configuration was written when connecting.
5. Conclude whether this is "not connected", "connected but not restarted", "Codex has not trusted /hooks", "capture failing" or "recall empty", and give the minimal repair steps.

Do not rerun `mem setup`, and do not overwrite configuration files.
</div>

### 13.4 Prompt three: model, Neo4j or sync is broken

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Repair the infrastructure</div>
Alma has an infrastructure problem. Diagnose first, then repair within these boundaries:

1. Run `mem status`, `mem doctor`, `mem db status` and `mem model status` in order, and send me the output.
2. If Neo4j is not running: try `mem db start`; if that fails, `mem db install`; after success run `mem rebuild`, then `mem stop && mem start`, then `mem doctor` again.
3. If the model returns 401/403/404: do not guess the key. Tell me the exact error and wait for a new key.
4. If there is a sync conflict: run `mem backup ~/Backups/alma-$(date +%F-%H%M)` first, then only analyze with `git status` and `git log`. Do not merge and do not push. Send me the list of conflicting files.
5. Explain each command and its impact before running it. Do not `git push --force`, and do not delete `~/.agent-memory`.
</div>

### 13.5 Prompt four: move to a new computer

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Migrate Alma to a new computer</div>
I want to move Alma from this computer to a new one. Please:

1. On this computer, run `mem backup ~/Backups/alma-migrate-$(date +%F)` and confirm the backup contains `repository/`, `runtime/` and `manifest.json`.
2. On the new computer, install Python 3.12 and Git, clone the repository and run bootstrap.
3. On the new computer, run `mem setup` with device name `<NEW_DEVICE_NAME>`, the same model configuration as the old computer, and the same GitHub repository URL.
4. After startup, run `mem status`, `mem db status` and `mem doctor`, and confirm `in_sync` is `true`.
5. Verify historical memory with `mem recall "<a keyword from an old memory>"`.
6. Send me the `mem status` summaries from both computers so I can compare.

Constraints: do not perform large concurrent writes to the same repository from both computers; do not force-push during migration; re-enter keys on the new computer instead of sending them through chat.
</div>

### 13.6 Prompt five: clean up wrong memories

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Clean up a batch of wrong memories</div>
I want to clean up wrong or stale memories. Analyze and propose only; do not change anything yet:

1. Find the relevant memories with `mem recall` or the console and list them in a table: ID, content, status, space, update time and evidence summary.
2. For each one, recommend keep, correct (with complete new text), deprecate (with a reason) or merge.
3. Mark which operations will cascade to derived memories.
4. Wait for my item-by-item confirmation, then run `mem correct` / `mem forget`.
5. After every five items, run `mem doctor`, and give me a changelog at the end.

Do not bulk-delete files, do not rewrite Git history, and do not deprecate anything beyond the scope I confirmed.
</div>

### 13.7 Prompt six: privacy and secret audit

<div class="callout agent" markdown="1">
<div class="callout-title">Agent task · Privacy audit</div>
Audit Alma's privacy posture. Read only; change nothing:

1. Find every `.agent-memory.json` and list its path, `project` and `privacy` value. Flag invalid JSON and unknown privacy values (they are treated as off).
2. Check whether `~/.agent-memory/repository` has a remote configured, and whether that remote is a private repository (report what you can determine).
3. Search the repository for common secret patterns (`sk-`, `ghp_`, `AKIA`, `BEGIN PRIVATE KEY`, `Bearer `). Report only file names and line numbers, never the matched content.
4. Check the permissions of `~/.agent-memory` and whether `admin-token` exists.
5. Produce a risk list with recommendations, classified as "fix now / plan to fix / acceptable".
6. Do not modify any file, do not push, and do not revoke any key.
</div>

<h2 id="ch-14">14 Appendix: FAQ, glossary, commands and settings</h2>

### 14.1 FAQ

**Q1: Does Alma send my conversations to the cloud?**
Only when a cloud model is configured does it send "the turn that needs to be understood" to that model service. Recall, storage and the console are local. Folders marked `privacy: "local"` are never sent to a remote model.

**Q2: Can I use it without GitHub?**
Yes. Without a remote it is a purely local setup. But you cannot recover from the remote after changing computers or losing a disk; you must rely on local backups.

**Q3: Is Neo4j required?**
No. Without Neo4j, Alma uses the built-in SQLite index with full-text search only; graph relations and vector recall are unavailable. We recommend installing it because it is central to the experience.

**Q4: Why doesn't the agent say "I remember"?**
Alma puts memories into the context; it does not require the agent to announce them. You can ask "based on what you remember…", or check the Activity page to confirm recall happened.

**Q5: How long until a memory is forgotten?**
Memories are not deleted automatically. Stale todos expire, duplicates merge during the nightly pass, and contradictions are flagged. Deprecation is a soft delete; history is kept.

**Q6: Can I edit memory files by hand?**
Yes, but it is not recommended. Hand-editing JSON easily breaks revisions and the evidence chain. Prefer the console or `mem correct`; after editing, run `mem rebuild`.

**Q7: Why was one thing recorded as two memories?**
It may come from two project spaces, two agents, or the model judging them to be different entities. Check space and evidence first. If they really duplicate, keep the more accurate one and deprecate the other, or wait for the nightly merge.

**Q8: Do old memories disappear after changing models?**
No. Memory text and the Git archive are unchanged; only vectors need rebuilding with the new model (`mem rebuild --vectors`).

**Q9: Can I use two models at once?**
Yes. Extraction, consolidation and embeddings can each use a different provider and model; configure them under Settings → model purposes.

**Q10: Where are the agent's raw conversations?**
In `~/.agent-memory/repository/events/<agent@device>/<session>/`, or expand them on the console's Activity page.

**Q11: How do I permanently delete a sensitive memory?**
Deprecate it first, then assess Git history. Ordinary Git cannot guarantee removal from cloned copies; the safest path is to rebuild the repository with only clean content. Do not treat "deprecate" as "physically delete".

**Q12: Why does `mem doctor` report warnings?**
A warning is not necessarily a failure. Examples: "no model configured yet", "Neo4j is behind Git", "an agent has no activity since connecting". Follow the `action`; only `error` needs priority.

**Q13: Can I run it on a server or a headless machine?**
Yes. The Hub and console are local HTTP; without a browser you use the CLI. The graph view needs a browser.

**Q14: Is Windows supported?**
macOS is the primary tested platform; Linux works. Windows is not fully validated. We recommend using it under WSL as Linux.

**Q15: Will upgrading lose data?**
No. Upgrading replaces code and dependencies; data under `~/.agent-memory` is preserved. Still, back up before upgrading.

### 14.2 Glossary

| Term | Meaning |
|---|---|
| Hub | The local memory service, default `127.0.0.1:8787` |
| Agent | An AI assistant connected to the Hub, such as Claude Code or Codex |
| Event | One raw conversation turn; never rewritten |
| Memory | A long-term fact, decision or preference understood from conversations |
| Cognitive commit | The change record produced by one extraction |
| Evidence | The verbatim quote a memory is based on |
| Entity | A person, project, module, tool, organization or concept |
| Episode | A goal, ordered steps and an outcome spanning several turns |
| Insight | A higher-level understanding distilled from several memories |
| Space | `user/shared`, `project/...` or an agent-private space |
| Deprecate | Soft delete; history is kept and the action can be undone |
| Watermark | The Git commit Neo4j has caught up to |
| Recall | Retrieving relevant memories before a turn |
| Capture | Saving the raw conversation after a turn |
| Hook | The mechanism by which an agent calls Alma on specific events |
| Spool | The local queue used while the Hub is unreachable |

### 14.3 Command reference

```bash
# Service
mem start | stop | status | ui | doctor | selftest
mem service install | uninstall | status

# Memory
mem remember "content" --scope user|project --type fact
mem recall "query"
mem show <MEMORY_ID>
mem correct <MEMORY_ID> "complete new content"
mem forget <MEMORY_ID> [--reason "..."]
mem undo <MEMORY_ID>
mem forget-event <EVENT_ID>

# Projects
mem projects
mem projects attach <PROJECT_ID> <FOLDER>

# Models
mem model status | presets
mem model use <PRESET> --key <KEY>
mem model set --url <URL> --model <MODEL> --key <KEY> --name <NAME>
mem model embedding <PROVIDER> <MODEL>
mem model test extract|consolidate|embedding

# Data and index
mem db status | install | start | stop
mem db connect --uri bolt://127.0.0.1:7687 --user neo4j --password <PASSWORD>
mem rebuild [--vectors]
mem sync | pull | push
mem process
mem consolidate

# Backup and restore
mem backup <EMPTY_DIRECTORY>
mem restore <BACKUP_DIRECTORY> <NEW_HOME_DIRECTORY>

# Configuration and agents
mem config show
mem config set recall.max_items 6
mem config set model_budget.daily_calls 200
mem connect claude|codex|cursor|openclaw|dsh|generic --name <NAME>
mem connect <AGENT> --remove
mem uninstall --yes
```

### 14.4 Common configuration keys

| Key | Default | Purpose |
|---|---|---|
| `recall.max_items` | 8 | Maximum memories injected per turn |
| `recall.max_chars` | 2400 | Character budget per turn |
| `recall.min_relevance` | 0.18 | Do not inject below this relevance |
| `recall.dedup_hours` | 24 | Window in which the same memory is not repeated in one session |
| `recall.raw_items` | 2 | Maximum raw excerpts in deep recall |
| `embedding.wait_seconds` | 1.2 | Maximum wait for embeddings per turn |
| `embedding.min_similarity` | 0.40 | Minimum vector similarity for recall |
| `embedding.backfill_batch` | 16 | Vectors recomputed per background batch |
| `extract.top_k` | 12 | Number of old memories consulted during extraction |
| `extract.max_turn_chars` | 12000 | Maximum characters sent to the model per turn |
| `consolidate.hour` | 3 | Local hour of the nightly consolidation |
| `sync.pull_hours` | 4 | Automatic pull interval |
| `sync.push_daily` | true | Push after the nightly consolidation |
| `capture.backfill_days` | 0 | Days of history to backfill when connecting |
| `capture.scan_days` | 7 | Days to scan for missed conversations |
| `model_budget.daily_calls` | none | Daily model call limit |
| `model_budget.daily_tokens` | none | Daily token limit |

Change a value with `mem config set <KEY> <VALUE>`; restore defaults with `mem config reset`.

### 14.5 Data directory map

```text
~/.agent-memory/
├── .venv/                   Python virtual environment
├── repository/              Git memory archive (the most important directory)
│   ├── events/              raw conversations
│   ├── memories/            current memories
│   ├── revisions/           revision history
│   ├── entities/            entities
│   ├── episodes/            episodes
│   ├── relations/           entity relations
│   ├── commits/             cognitive commits
│   ├── deprecations/        deprecation records
│   ├── projects/            project identities
│   └── agents/              agent identities (no tokens)
├── runtime.db               runtime state, jobs, configuration, secrets
├── embeddings.db            embedding cache
├── agents/                  agent credentials (including tokens)
├── prompts/                 custom prompts (if exported)
├── plugins/                 OpenClaw / DSH plugins
├── integrations/            DSH hook configuration
├── spool/                   queue used while the Hub is unreachable
├── logs/
│   ├── hub.log              Hub backend log
│   └── hook.log             hook client log
├── config-backups/          agent configuration backups
├── admin-token              remote administration token (if enabled)
└── memhub.pid               process ID when started manually
```

### 14.6 Final acceptance checklist

- [ ] The service is healthy and the console opens.
- [ ] `mem doctor` has no `error`; every warning is understood and explainable.
- [ ] `mem db status` reports `store` as `neo4j` and `in_sync` as `true`.
- [ ] At least one agent completes the "say it once → a new session answers it" loop.
- [ ] The Activity page shows capture, extraction and recall records.
- [ ] Evidence in a memory detail leads back to the raw conversation.
- [ ] Corrections create a new revision, and deprecation can be undone.
- [ ] Privacy folders behave: `off` captures nothing, `local` sends nothing to a remote model.
- [ ] The private GitHub repository syncs; a second device sees the same memories.
- [ ] A backup can be restored, and the restored home passes acceptance.
- [ ] Model keys, agent tokens and the admin token are absent from the repository and logs.

<div class="callout tip" markdown="1">
<div class="callout-title">If you remember only three things</div>
1. When something is wrong, run `mem doctor` first and follow the `action` it gives you.
2. When a memory is wrong, correct it; do not delete it. Deprecation can be undone, and Git history is always there.
3. Block sensitive folders at the source with `off` / `local`; that is more reliable than cleaning up afterward.
</div>

<div class="manual-end">
<p><b>Alma Memory System · An Illustrated Guide</b> · English edition · For Alma 0.3 alpha · November 2026</p>
<p>Screenshots come from an isolated demo environment with fictional data. The console UI is currently in Chinese.</p>
<p>This manual and the project code are licensed under CC BY-NC 4.0; commercial use is not permitted. Vendored third-party components keep their own licenses.</p>
</div>
