# Alma Memory System - Examples

This directory contains examples of using Alma Memory System with different agents and use cases.

## Basic Usage Examples

### 1. Setting Up Multi-Agent Memory

```bash
# Install Alma
git clone https://github.com/cxy2881699/alma-memory-system.git
cd alma-memory-system
python3.12 install/bootstrap.py ~/.agent-memory
~/.agent-memory/.venv/bin/mem setup

# Connect all your agents
mem connect claude-code
mem connect codex
mem connect cursor
```

### 2. Remembering Project Conventions

```bash
# Explicitly remember a convention
mem remember "Always use pnpm, never npm"
mem remember "Commit messages in English, comments in Chinese"
mem remember "Use Tailwind for styling, avoid inline styles"

# These will be recalled in any project
```

### 3. Project-Specific Memory

Create `.agent-memory.json` in your project root:

```json
{
  "project": "my-ecommerce-app",
  "privacy": "local"
}
```

Now all agents working in this folder share project-specific memory.

### 4. Privacy Controls

For sensitive projects:

```json
{
  "project": "confidential-client",
  "privacy": "off"
}
```

For private but captured:

```json
{
  "project": "personal-project",
  "privacy": "local",
  "embedding": "local"
}
```

## Use Case Examples

### Cross-Agent Development

**Monday - Claude Code (API design):**
```
User: Design a REST API for user authentication
Claude: [designs API with JWT tokens, /auth/login and /auth/refresh endpoints]
```

**Tuesday - Codex (database):**
```
User: Set up the user database
Codex: [recalls the JWT decision, creates users table with matching fields]
```

**Wednesday - Cursor (frontend):**
```
User: Add login form
Cursor: [recalls the /auth/login endpoint, implements the form correctly]
```

### Debugging Memory

```bash
# When you fix a tricky bug
# (During the conversation, the memory is automatically captured)

# Later, check what was remembered:
mem recall "Docker networking"
# Returns: "In Docker Desktop on macOS, use host.docker.internal 
#           instead of localhost when container needs to reach host"

# See the full context:
mem show <memory-id>
```

### Long-Running Projects

```bash
# After weeks away from a project
cd ~/projects/old-side-project

# Start any agent, ask a catch-up question:
# "What payment provider did we choose?"

# Memory recalls: "Stripe, because it has the best developer 
#                 experience and supports recurring subscriptions"
```

### Multi-Machine Workflow

**Laptop:**
```bash
# Work during commute
cd ~/projects/mobile-app
# Claude Code helps implement feature X
# Changes are captured and pushed to GitHub (nightly)
```

**Desktop:**
```bash
# Continue at home
cd ~/projects/mobile-app
mem sync  # Pull latest memories
# Codex recalls what Claude Code did on the laptop
```

## Advanced Examples

### Custom Integration

Create your own agent integration:

```python
import httpx

MEMHUB_URL = "http://127.0.0.1:8787"
AGENT_TOKEN = "your-agent-token"  # from `mem connect generic`

async def ask_with_memory(prompt: str, session_id: str, project_folder: str):
    # 1. Recall relevant memories
    async with httpx.AsyncClient() as client:
        recall_response = await client.post(
            f"{MEMHUB_URL}/v1/hook/recall",
            json={
                "prompt": prompt,
                "session_id": session_id,
                "working_directory": project_folder,
            },
            headers={"Authorization": f"Bearer {AGENT_TOKEN}"},
        )
        memory_context = recall_response.json()["memory_context"]
    
    # 2. Add memory context to your LLM prompt
    full_prompt = f"{memory_context}\n\nUser: {prompt}"
    
    # 3. Get response from your LLM
    llm_response = await your_llm_call(full_prompt)
    
    # 4. Capture the turn
    async with httpx.AsyncClient() as client:
        await client.post(
            f"{MEMHUB_URL}/v1/turns",
            json={
                "session_id": session_id,
                "working_directory": project_folder,
                "text_content": f"User: {prompt}\n\nAssistant: {llm_response}",
            },
            headers={"Authorization": f"Bearer {AGENT_TOKEN}"},
        )
    
    return llm_response
```

### Query Memory from Scripts

```python
import httpx

async def search_memories(query: str):
    async with httpx.AsyncClient() as client:
        response = await client.post(
            "http://127.0.0.1:8787/v1/hook/recall",
            json={
                "prompt": query,
                "session_id": "script",
                "working_directory": "/tmp",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        return response.json()["memory_context"]

# Usage
memories = await search_memories("What did we decide about caching?")
print(memories)
```

### Programmatic Memory Management

```bash
# Bulk operations
mem recall "authentication" --format json | jq '.[] | .id' | \
  xargs -I {} mem show {}

# Export memories for a project
mem recall "project:my-app" --format json > my-app-memories.json

# Clean up old TODOs
mem recall "type:todo" --format json | \
  jq -r '.[] | select(.created_at < "2024-01-01") | .id' | \
  xargs -I {} mem forget {}
```

## Configuration Examples

### Using Different Models

```bash
# Ark (best for Chinese + English)
mem model use ark --key sk-xxxxx

# DeepSeek (cost-effective)
mem model use deepseek --key sk-xxxxx

# Local Ollama (completely private)
mem model use ollama
mem model embedding ollama nomic-embed-text

# Borrow Claude Code subscription
mem model use claude-cli
```

### Tuning Recall

```bash
# More memories per turn
mem config set recall.max_items 10

# Adjust consolidation time
mem config set consolidate.hour 3  # 3 AM local time

# Change recall scoring weights
mem config set recall.vector_weight 0.4
mem config set recall.graph_weight 0.4
mem config set recall.fulltext_weight 0.2
```

## Troubleshooting Examples

### Check System Health

```bash
# Full diagnostic
mem doctor

# Specific subsystems
mem db status
mem status
mem projects
```

### Debug Capture Issues

```bash
# Check if agent is capturing
mem ui  # Open console → Activity tab → Conversations

# Check recent captures
ls -lt ~/.agent-memory/repo/events/

# Manual test
mem remember "test memory"
mem recall "test"
```

### Rebuild After Issues

```bash
# Rebuild Neo4j from Git (safe, no data loss)
mem rebuild

# Rebuild with fresh vectors
mem rebuild --vectors

# Full reset (destructive!)
mem db stop
rm -rf ~/.agent-memory/data/neo4j/
mem db start
mem rebuild --vectors
```

## More Information

- [Quick Start Guide](../README.md#quick-start)
- [Architecture Details](../README.md#architecture)
- [Hook Protocol for Custom Integrations](../docs/HOOK_PROTOCOL.md)
- [Contributing Guide](../CONTRIBUTING.md)
